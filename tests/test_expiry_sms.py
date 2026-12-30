import json
import os
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from django.test import SimpleTestCase
from django.utils import timezone

from apps.password_manager.expiry_sms import (
    get_expiry_sms_recipient,
    send_expiry_sms,
    sms_expiry_enabled,
    validate_expiry_sms,
)
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.sms.factory import SMSFactory


_NUMBER = '13955550123'
_IDENTITY = {'username': 'fixture', 'dn': 'uid=fixture,ou=people,dc=test', 'stable_id': 'fixture-id'}
_WHEN = datetime(2030, 8, 20, 9, 30, tzinfo=UTC)
_VALUES = {
    'notifications': {'expiry': {'sms': {
        'enabled': True, 'mobile_attribute': 'employeeMobile', 'upcoming_template_id': 'fixture-upcoming',
        'expired_template_id': 'fixture-expired', 'test_template_id': 'fixture-test',
    }}},
    'sms': {
        'provider': 'aliyun',
        'aliyun': {'access_key_id': 'ali-id', 'access_key_secret': 'ali-key', 'sign_name': 'Fixture'},
        'tencent': {'secret_id': 'tc-id', 'secret_key': 'tc-key', 'sdk_app_id': '123456', 'sign_name': 'Fixture'},
        'huawei': {'app_key': 'hw-id', 'app_secret': 'hw-key', 'sender': '123456'},
    },
}


class ExpirySMSTests(SimpleTestCase):
    def setUp(self):
        self.config = ConfigManager()
        self.config._config = deepcopy(_VALUES)
        self.sms = self.config.get_dict('notifications.expiry.sms')
        self.enterContext(patch('apps.password_manager.expiry_sms.get_config', return_value=self.config))
        self.enterContext(patch('utils.config.realms.current_realm', return_value='default'))
        self.enterContext(patch('utils.sms.base_provider.get_config', return_value=self.config))
        self.enterContext(patch.dict(os.environ, DEBUG=''))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected TCP connection')))
        self.adapter = Mock()
        self.adapter.resolve_identity.return_value = _IDENTITY
        self.adapter.get_unique_recovery_contact.side_effect = lambda *args, **kwargs: args[2](f'+86 {_NUMBER}')[0]

    def test_configuration_requires_independent_templates_and_controlled_attribute(self):
        self.assertTrue(sms_expiry_enabled(self.config))
        validate_expiry_sms(self.config, expired_days=[0])
        self.sms['test_template_id'] = self.sms['upcoming_template_id']
        with self.assertRaisesRegex(ConfigurationError, r'\.test_template_id'):
            validate_expiry_sms(self.config, expired_days=[])
        self.sms['test_template_id'] = ''
        self.sms['expired_template_id'] = ''
        validate_expiry_sms(self.config, expired_days=[])
        with self.assertRaisesRegex(ConfigurationError, r'\.expired_template_id'):
            validate_expiry_sms(self.config, expired_days=[0])
        self.sms['mobile_attribute'] = 'employeeMobile)(objectClass=*'
        with self.assertRaisesRegex(ConfigurationError, r'\.mobile_attribute'):
            validate_expiry_sms(self.config, expired_days=[])

    def test_verification_and_contact_change_templates_are_reserved(self):
        self.config.get_dict('sms.aliyun')['template_code'] = self.sms['upcoming_template_id']
        with self.assertRaisesRegex(ConfigurationError, r'\.upcoming_template_id'):
            validate_expiry_sms(self.config, expired_days=[])
        self.config.get_dict('sms.aliyun')['template_code'] = 'otp'
        self.config._config['recovery'] = {'personal_contact_sms_notice_template': self.sms['test_template_id']}
        with self.assertRaisesRegex(ConfigurationError, r'\.test_template_id'):
            validate_expiry_sms(self.config, expired_days=[])

    def test_numbers_go_through_primary_stable_identity_and_uniqueness_checks(self):
        recipient = get_expiry_sms_recipient(self.adapter, _IDENTITY)
        self.assertEqual(recipient.delivery_recipient, _NUMBER)
        self.assertEqual(recipient.masked, '139****0123')
        self.assertNotIn(_NUMBER, repr(recipient))
        self.adapter._require_primary.assert_called_once()
        self.assertEqual(self.adapter.get_unique_recovery_contact.call_args.args[:2], ('fixture', 'employeeMobile'))
        self.assertEqual(self.adapter.get_unique_recovery_contact.call_args.kwargs, {'phone': True})

        self.adapter.get_unique_recovery_contact.reset_mock()
        self.adapter.resolve_identity.return_value = dict(_IDENTITY, stable_id='replacement')
        self.assertIsNone(get_expiry_sms_recipient(self.adapter, _IDENTITY))
        self.adapter.get_unique_recovery_contact.assert_not_called()

    def test_selects_the_correct_template_and_rejects_raw_address_or_wrong_time(self):
        recipient = get_expiry_sms_recipient(self.adapter, _IDENTITY)
        provider = Mock()
        provider.send_expiry_notice.return_value = 'sent'
        with patch('utils.sms.SMSFactory.create_provider', return_value=provider) as create, \
                timezone.override('Asia/Shanghai'), patch('django.utils.timezone.now', return_value=_WHEN):
            self.assertEqual(send_expiry_sms(_NUMBER, _WHEN, test=True), 'failed')
            self.assertEqual(send_expiry_sms(recipient, _WHEN - timedelta(seconds=1)), 'failed')
            self.assertEqual(send_expiry_sms(recipient, _WHEN + timedelta(seconds=1), expired=True), 'failed')
            create.assert_not_called()
            self.assertEqual(send_expiry_sms(recipient, _WHEN + timedelta(minutes=1)), 'sent')
            provider.send_expiry_notice.assert_called_with(_NUMBER, template_id='fixture-upcoming',
                                                          expires_at='2030-08-20 17:31+08:00')
            self.assertEqual(send_expiry_sms(recipient, _WHEN, expired=True), 'sent')
            self.assertEqual(provider.send_expiry_notice.call_args.kwargs['template_id'], 'fixture-expired')
            self.assertEqual(send_expiry_sms(recipient, _WHEN, test=True), 'sent')
            self.assertEqual(provider.send_expiry_notice.call_args.kwargs['template_id'], 'fixture-test')
            self.sms['test_template_id'] = ''
            self.assertEqual(send_expiry_sms(recipient, _WHEN, test=True), 'failed')
            self.assertEqual(provider.send_expiry_notice.call_count, 3)

    def test_scoped_mock_never_constructs_a_cloud_provider(self):
        self.config._config['mock'] = {'enabled': True, 'sms': {'failure_rate': 1}}
        with patch('utils.config.mock.mock_enabled', return_value=True), \
                patch('utils.config.mock.mock_channel', return_value=True), \
                patch('apps.password_manager.mock_scope.mock_identity_allowed', return_value=False) as allowed, \
                patch('utils.sms.SMSFactory.create_provider') as create:
            self.assertIsNone(get_expiry_sms_recipient(self.adapter, _IDENTITY))
            allowed.return_value = True
            recipient = get_expiry_sms_recipient(self.adapter, _IDENTITY)
            self.assertEqual(send_expiry_sms(recipient, _WHEN, test=True), 'failed')
            self.config.get_dict('mock.sms')['failure_rate'] = 0
            self.assertEqual(send_expiry_sms(recipient, _WHEN, test=True), 'sent')
            create.assert_not_called()

    def test_aliyun_template_parameters_are_named_and_attempted_once(self):
        provider = SMSFactory.create_provider('aliyun', for_expiry=True)
        provider.client.send_sms_with_options = send = Mock()
        send.return_value = SimpleNamespace(status_code=200, body=SimpleNamespace(code='OK'))
        args = {'template_id': 'fixture-upcoming', 'expires_at': '2030-08-20 17:30+08:00'}
        self.assertEqual(provider.send_expiry_notice(_NUMBER, **args), 'sent')
        request, options = send.call_args.args
        self.assertEqual(request.phone_numbers, _NUMBER)
        self.assertEqual(request.template_code, 'fixture-upcoming')
        self.assertEqual(json.loads(request.template_param), {'expires_at': args['expires_at']})
        self.assertIs(options.autoretry, False)
        self.assertEqual(options.max_attempts, 1)
        send.return_value = SimpleNamespace(status_code=200, body=SimpleNamespace(code='isv.SUBMIT_TIMEOUT'))
        self.assertEqual(provider.send_expiry_notice(_NUMBER, **args), 'unknown')
        send.return_value = SimpleNamespace(status_code=502, body=SimpleNamespace(code='OK'))
        self.assertEqual(provider.send_expiry_notice(_NUMBER, **args), 'unknown')
        send.reset_mock(side_effect=True)
        send.side_effect = requests.Timeout('synthetic sensitive details')
        self.assertEqual(provider.send_expiry_notice(_NUMBER, **args), 'unknown')
        send.assert_called_once()

    def test_tencent_template_parameters_are_positional_and_rejection_is_definitive(self):
        provider = SMSFactory.create_provider('tencent', for_expiry=True)
        provider.client.SendSms = send = Mock(return_value=SimpleNamespace(SendStatusSet=[SimpleNamespace(Code='Ok')]))
        args = {'template_id': '1234567', 'expires_at': '2030-08-20 17:30+08:00'}
        self.assertEqual(provider.send_expiry_notice(_NUMBER, **args), 'sent')
        request, = send.call_args.args
        self.assertEqual(request.PhoneNumberSet, [f'+86{_NUMBER}'])
        self.assertEqual(request.TemplateId, '1234567')
        self.assertEqual(request.TemplateParamSet, [args['expires_at']])
        send.return_value = SimpleNamespace(SendStatusSet=[SimpleNamespace(Code='FailedOperation.TemplateNotApproved')])
        self.assertEqual(provider.send_expiry_notice(_NUMBER, **args), 'failed')
        send.reset_mock(side_effect=True)
        send.side_effect = provider.sdk_exception('ClientNetworkError', 'synthetic sensitive details')
        self.assertEqual(provider.send_expiry_notice(_NUMBER, **args), 'unknown')
        send.assert_called_once()

    def test_huawei_template_parameters_and_ambiguous_responses(self):
        provider = SMSFactory.create_provider('huawei', for_expiry=True)
        cases = (
            (200, {'code': '000000', 'result': [{'status': '000000'}]}, 'sent'),
            (200, {'code': 'E200028'}, 'failed'),
            (200, {'code': '000000', 'result': []}, 'unknown'),
            (502, {}, 'unknown'),
        )
        for status, payload, expected in cases:
            with self.subTest(status=status, payload=payload), \
                    patch('utils.sms.providers.huawei_provider.requests.post') as send:
                response = send.return_value
                response.status_code = status
                response.json.return_value = payload
                self.assertEqual(provider.send_expiry_notice(_NUMBER, template_id='fixture', expires_at='2030'), expected)
                send.assert_called_once()
                options = send.call_args.kwargs
                self.assertEqual(options['data']['to'], f'+86{_NUMBER}')
                self.assertEqual(options['data']['templateId'], 'fixture')
                self.assertEqual(json.loads(options['data']['templateParas']), ['2030'])
                self.assertIs(options['allow_redirects'], False)

    def test_cloud_sdk_transport_timeout_does_not_resubmit(self):
        for name in ('aliyun', 'tencent', 'huawei'):
            with self.subTest(provider=name), patch(
                'requests.sessions.Session.send', side_effect=requests.ReadTimeout('synthetic-private-response'),
            ) as send:
                provider = SMSFactory.create_provider(name, for_expiry=True)
                outcome = provider.send_expiry_notice(_NUMBER, template_id='1001000', expires_at='2030')
                self.assertEqual(outcome, 'unknown')
                send.assert_called_once()

    def test_aliyun_success_has_a_valid_http_receipt(self):
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"Code":"OK","BizId":"fixture-receipt"}'
        response._content_consumed = True
        with patch('requests.sessions.Session.send', return_value=response) as send:
            provider = SMSFactory.create_provider('aliyun', for_expiry=True)
            self.assertEqual(provider.send_expiry_notice(_NUMBER, template_id='fixture', expires_at='2030'), 'sent')
            send.assert_called_once()
