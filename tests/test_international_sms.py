import base64
import json
import re
from contextlib import nullcontext
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from time import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs
from uuid import UUID

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone
from requests import Response
from requests.exceptions import ReadTimeout

from apps.control.contact_models import PersonalRecoveryContact
from apps.password_manager import contacts, recovery_otp, views
from apps.password_manager.expiry_sms import get_expiry_sms_recipient, has_expiry_sms_test_template, send_expiry_sms
from apps.password_manager.response_handler import SessionManager
from apps.setup.wizard import _fill_recovery, deployment_environ
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.managed import describe_managed_fields, validate_overrides
from utils.config.realms import current_realm
from utils.config.sms_provider_contracts import sms_provider_extension
from utils.ldap.ad_adapter import ADAdapter
from utils.ldap.factory import LDAPFactory
from utils.sms import MobileResolver, SMSFactory
from utils.sms.errors import SMSException
from utils.sms.phone_numbers import normalize_e164_mobile


class InternationalSMSTests(TestCase):
    number = '+12025550123'
    code = '012345'
    message_sid = 'SM' + 'd' * 32

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = get_config()
        self.data = deepcopy(config.to_dict())
        self.config = ConfigManager()
        self.config._config = self.data
        self.vendor = {
            'account_sid': 'AC' + 'a' * 32,
            'api_key_sid': 'SK' + 'b' * 32,
            'api_key_secret': 'synthetic-twilio-secret',
            'messaging_service_sid': 'MG' + 'c' * 32,
        }
        self.data['sms'].update(provider='twilio', twilio=self.vendor)
        self.enterContext(patch.object(config, '_config', self.data))
        self.enterContext(patch.object(SMSFactory, '_current_provider', None))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected network connection')))
        self.transport = self.enterContext(patch('requests.sessions.Session.send'))
        self.reply({'status': 'accepted', 'sid': self.message_sid, 'error_code': None})

    def reply(self, body, *, status=201, headers=None):
        response = Response()
        response.status_code = status
        response.headers.update(headers or {})
        response._content = json.dumps(body).encode() if not isinstance(body, bytes) else body
        response._content_consumed = True
        self.transport.side_effect = None
        self.transport.return_value = response
        self.transport.reset_mock()

    def test_optional_provider_caps_setup_and_credential_binding(self):
        extension = sms_provider_extension('twilio')
        self.assertEqual(extension.capabilities, {'verification', 'recovery', 'expiry', 'contact_notice'})
        for capability in extension.capabilities:
            self.assertTrue(SMSFactory.validate_provider_config('twilio', capability=capability))

        rows = {item['path']: item for item in describe_managed_fields(self.config)}
        credential = rows['sms.twilio.api_key_secret']
        self.assertTrue(credential['configured'])
        self.assertIsNone(credential['value'])
        with self.assertRaisesRegex(ConfigurationError, 'sms.twilio.api_key_secret'):
            validate_overrides(self.config, {'sms.twilio.account_sid': 'AC' + 'e' * 32}, {'APP_ENV': 'dev'})

        environ = deployment_environ({'SSPP_SMS_PROVIDER': 'twilio', **{
            'SSPP_SMS_TWILIO_' + field.upper(): value for field, value in self.vendor.items()
        }})
        raw = {'sms': {}, 'recovery': {'directory': {}}}
        _fill_recovery(raw, ['sms'], [], environ)
        self.assertEqual(raw['sms']['twilio'], {
            field: '${SSPP_SMS_TWILIO_' + field.upper() + '}' for field in self.vendor
        })
        self.transport.assert_not_called()

    def test_disabled_without_credentials_and_explicit_enablement(self):
        self.data['sms'].pop('twilio')
        build_runtime_settings(self.config, {'APP_ENV': 'dev'})
        response = views.send_sms_code(RequestFactory().post('/api/sms/send'))
        self.assertEqual(json.loads(response.content)['error_code'], 'SMS_DISABLED')

        with patch.dict(self.data['sms'], {'enabled': True}):
            with self.assertRaisesRegex(ConfigurationError, 'sms.twilio.account_sid'):
                build_runtime_settings(self.config, {'APP_ENV': 'dev'})
        self.transport.assert_not_called()

    def test_message_uses_fixed_https_endpoint_and_encoded_e164_number(self):
        self.vendor['api_url'] = 'https://other.example.invalid'
        provider = SMSFactory.get_current_provider(capability='verification')
        self.assertEqual(provider.send_verification_code('+1 202-555-0123', self.code), (True, self.message_sid))
        self.transport.assert_called_once()
        request = self.transport.call_args.args[0]
        options = self.transport.call_args.kwargs
        self.assertEqual(request.method, 'POST')
        self.assertEqual(request.url, 'https://api.twilio.com/2010-04-01/Accounts/'
                         f'{self.vendor["account_sid"]}/Messages.json')
        self.assertEqual(request.headers['Content-Type'], 'application/x-www-form-urlencoded')
        credentials = base64.b64decode(request.headers['Authorization'].removeprefix('Basic ')).decode()
        self.assertEqual(credentials, f'{self.vendor["api_key_sid"]}:{self.vendor["api_key_secret"]}')
        fields = parse_qs(request.body)
        self.assertEqual(fields['To'], [self.number])
        self.assertEqual(fields['MessagingServiceSid'], [self.vendor['messaging_service_sid']])
        self.assertIn(self.code, fields['Body'][0])
        self.assertTrue(options['verify'])
        self.assertFalse(options['allow_redirects'])
        self.assertEqual(options['timeout'], (3, 10))

    def test_failed_responses_and_timeout_do_not_expose_payload_or_retry(self):
        provider = SMSFactory.get_current_provider(capability='verification')
        detail = f'{self.number} {self.code} {self.vendor["api_key_secret"]}'
        for status, body in (
            (302, {'status': 'accepted', 'sid': self.message_sid}),
            (401, {'message': detail}),
            (429, {'message': detail}),
            (201, {'status': 'undelivered', 'sid': self.message_sid, 'error_message': detail}),
            (201, {'status': 'accepted', 'sid': detail}),
            (201, b'invalid json'),
        ):
            with self.subTest(status=status):
                self.reply(body, status=status, headers={'Location': 'https://other.example.invalid'})
                with self.assertLogs('utils.sms.base_provider', level='WARNING') as logs:
                    accepted, reason = provider.send_verification_code(self.number, self.code)
                self.assertFalse(accepted)
                for string in (self.number, self.code, self.vendor['api_key_secret']):
                    self.assertNotIn(string, reason + str(logs.output))
                self.transport.assert_called_once()

        self.transport.reset_mock(side_effect=True)
        self.transport.side_effect = ReadTimeout(detail)
        self.assertFalse(provider.send_verification_code(self.number, self.code)[0])
        self.transport.assert_called_once()

    def test_expiry_uses_unique_e164_recipient_and_builtin_messages(self):
        identity = {'username': 'employee', 'dn': 'cn=employee,dc=example,dc=invalid', 'stable_id': 'object'}
        self.data['notifications']['expiry']['sms'] = {'enabled': True, 'mobile_attribute': 'employeeMobile'}
        self.data['notifications']['expiry']['expired_days'] = [0]
        build_runtime_settings(self.config, {'APP_ENV': 'dev'})
        self.assertTrue(has_expiry_sms_test_template(self.config))

        adapter = Mock()
        adapter.resolve_identity.return_value = identity
        adapter.get_unique_recovery_contact.side_effect = lambda _, attr, canonicalize, **options: canonicalize(
            '+1 202-555-0123',
        )[0]
        recipient = get_expiry_sms_recipient(adapter, identity)
        self.assertEqual(recipient.delivery_recipient, self.number)
        self.assertEqual(recipient.masked, '+****0123')
        adapter._require_primary.assert_called_once()
        self.assertEqual(adapter.get_unique_recovery_contact.call_args.kwargs, {'phone': True})

        now = datetime(2030, 8, 20, 9, 30, tzinfo=UTC)
        with (self.settings(SSPP_NOTIFICATION_LANGUAGE='en'), timezone.override('Asia/Shanghai'),
              patch('django.utils.timezone.now', return_value=now)):
            self.assertEqual(send_expiry_sms(recipient, now + timedelta(minutes=1)), 'sent')
            self.assertIn('expires at 2030-08-20 17:31+08:00', self.last_body())
            self.assertEqual(send_expiry_sms(recipient, now, expired=True), 'sent')
            self.assertIn('expired at 2030-08-20 17:30+08:00', self.last_body())
            self.assertEqual(send_expiry_sms(recipient, now, test=True), 'sent')
            self.assertIn('SMS delivery test', self.last_body())
        self.assertEqual(self.transport.call_count, 3)

    def last_body(self):
        fields = parse_qs(self.transport.call_args.args[0].body)
        return fields['Body'][0]

    def test_expiry_distinguishes_definite_failure_from_unknown_delivery(self):
        provider = SMSFactory.create_provider('twilio', capability='expiry')
        args = {'template_id': 'upcoming', 'expires_at': '2030-08-20 17:30+08:00'}
        for status, data, expected in (
            (429, {'message': 'Private diagnostic'}, 'failed'),
            (201, {'status': 'failed', 'sid': self.message_sid}, 'failed'),
            (502, {'status': 'accepted', 'sid': self.message_sid}, 'unknown'),
            (201, {}, 'unknown'),
        ):
            with self.subTest(status=status, data=data):
                self.reply(data, status=status)
                self.assertEqual(provider.send_expiry_notice(self.number, **args), expected)
                self.transport.assert_called_once()
        self.transport.reset_mock()
        self.transport.side_effect = ReadTimeout('Private diagnostic')
        self.assertEqual(provider.send_expiry_notice(self.number, **args), 'unknown')
        self.transport.assert_called_once()

    def test_contact_change_proves_both_e164_numbers_then_notifies_only_old_number(self):
        self.data['recovery'] = {
            'reset': ['sms'], 'allow_personal_contacts': True,
            'personal_contact_fernet_key': Fernet.generate_key().decode('ascii'),
        }
        contacts.validate_personal_contact_configuration(self.config, control_enabled=True)
        username = 'employee'
        stable_id = 'directory-object'
        realm = current_realm()
        old_number = '+14155550123'
        PersonalRecoveryContact.objects.create(
            realm=realm, stable_id=stable_id, channel='sms',
            encrypted_address=contacts._protect_address(realm, stable_id, 'sms', old_number),
        )
        path = reverse('personal_recovery_contacts')
        client = Client()
        request = RequestFactory().get(path)
        request.session = client.session
        SessionManager.bind_oauth_identity(request, username, stable_id, 'offline-oauth', {}, provider='wework')
        request.session.save()
        client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key

        with (self.settings(CONTROL_ENABLED=True, SSPP_NOTIFICATION_LANGUAGE='en'),
              patch.object(contacts, '_verify_directory'),
              patch.object(contacts, 'authorization_in_directory_scope', return_value=True)):
            response = client.post(path, {
                'action': 'start', 'channel': 'sms', 'operation': 'save', 'password': 'offline-fixture',
                'address': '+1 202-555-0123',
            })
            self.assertEqual(response.status_code, 200)
            challenge = response.context['challenge']['id']
            requests = [parse_qs(call.args[0].body) for call in self.transport.call_args_list]
            self.assertEqual([fields['To'][0] for fields in requests], [old_number, self.number])
            old_code, new_code = [re.search(r'[0-9]{6}', fields['Body'][0]).group() for fields in requests]
            self.assertNotEqual(old_code, new_code)

            with self.captureOnCommitCallbacks(execute=True):
                confirmed = client.post(path, {
                    'action': 'confirm', 'channel': 'sms', 'challenge': challenge,
                    'old_code': old_code, 'new_code': new_code,
                })
                self.assertEqual(confirmed.status_code, 200)
                self.assertEqual(self.transport.call_count, 2)
            self.assertEqual(contacts.personal_recovery_contact(realm, stable_id, 'sms'), self.number)

        self.assertEqual(self.transport.call_count, 3)
        fields = parse_qs(self.transport.call_args.args[0].body)
        self.assertEqual(fields['To'], [old_number])
        self.assertIn('Your backup mobile number was updated.', fields['Body'][0])
        for sensitive in (old_code, new_code, self.number):
            self.assertNotIn(sensitive, fields['Body'][0])

    def test_oauth_numbers_share_a_send_limit_and_bare_numbers_are_ambiguous(self):
        self.data['sms'].update(enabled=True, mobile_mapping={'sources': [{'type': 'oauth', 'field': 'mobile'}]})
        request = RequestFactory().post('/api/sms/send')
        with (
            patch.object(views, '_get_sms_authorization', return_value=('employee', 'id', 'auth', time() + 60)),
            patch.object(views.SessionManager, 'verify_sms_verification', return_value=False),
            patch.object(views.SessionManager, 'get_oauth_user_info', side_effect=[
                {'mobile': '12025550123'}, {'mobile': '+1 202-555-0123'}, {'mobile': self.number},
            ]),
        ):
            self.assertFalse(json.loads(views.send_sms_code(request).content)['success'])
            success = json.loads(views.send_sms_code(request).content)
            self.assertTrue(success['success'])
            self.assertEqual(success['data']['mobile'], '+****0123')
            self.assertEqual(json.loads(views.send_sms_code(request).content)['error_code'], 'SMS_RATE_LIMITED')
        self.transport.assert_called_once()

        with patch.dict(self.data['sms'], {'provider': 'aliyun'}):
            self.assertEqual(MobileResolver().resolve_mobile('employee', 'id', {'mobile': '+86 138-0013-8000'}),
                             '13800138000')
            self.assertEqual(recovery_otp.normalize_mobile('86 138-0013-8000'), '13800138000')
            with self.assertRaises(SMSException):
                MobileResolver().resolve_mobile('employee', 'id', {'mobile': self.number})
        for invalid in ('12025550123', '8613800138000', '+012025550123', '+1\n2025550123', '+１2025550123'):
            self.assertIsNone(normalize_e164_mobile(invalid))
        self.assertEqual(normalize_e164_mobile('+86 138-0013-8000'), '+8613800138000')

    def test_recovery_rechecks_unique_directory_recipient_and_blocks_national_format_duplicates(self):
        self.data['recovery'] = {'reset': ['sms'], 'directory': {'sms_attribute': 'mobile'}}
        build_runtime_settings(self.config, {'APP_ENV': 'dev'})
        base_dn = 'dc=example,dc=invalid'
        guid = UUID('00000000-0000-4000-8000-000000000001')
        identity = {
            'realm': current_realm(), 'username': 'employee', 'dn': f'cn=employee,{base_dn}', 'stable_id': str(guid),
        }
        entry = SimpleNamespace(entry_dn=identity['dn'], entry_raw_attributes={'objectGUID': [guid.bytes_le]},
                                entry_attributes_as_dict={'mobile': ['+1 202-555-0123']})
        adapter = ADAdapter.__new__(ADAdapter)
        adapter._endpoint_index = 0
        adapter._read_only = False
        adapter.ldap_type = 'ad'
        adapter.stable_id_attr = 'objectGUID'
        adapter.base_dn = base_dn
        request = RequestFactory().post('/recover')
        request.session = SessionStore()
        request.session.create()
        scope = {'method': 'sms', 'identity': identity, 'challenge_id': 'challenge',
                 'operation': 'reset', 'expires_at': time() + 60}

        with (
            patch.object(LDAPFactory, 'create_adapter', return_value=nullcontext(adapter)),
            patch.object(adapter, '_target', return_value=(entry, identity, {})),
            patch.object(adapter, '_search_entries', return_value=[entry]) as search,
        ):
            self.assertTrue(recovery_otp.begin_recovery_otp(request, **scope))
            search.assert_called_once_with(base_dn, '(mobile=*1*2*0*2*5*5*5*0*1*2*3*)', ['objectGUID'], size_limit=2)
            fields = parse_qs(self.transport.call_args.args[0].body)
            self.assertEqual(fields['To'], [self.number])
            otp = re.search(r'[0-9]{6}', fields['Body'][0]).group()
            entry.entry_attributes_as_dict['mobile'] = [self.number]
            self.assertTrue(recovery_otp.verify_recovery_otp(request, response=otp, **scope))

            cache.clear()
            self.assertTrue(recovery_otp.begin_recovery_otp(request, **scope))
            fields = parse_qs(self.transport.call_args.args[0].body)
            otp = re.search(r'[0-9]{6}', fields['Body'][0]).group()
            search.return_value = [entry, entry]
            self.assertFalse(recovery_otp.verify_recovery_otp(request, response=otp, **scope))
            self.assertFalse(recovery_otp.begin_recovery_otp(request, **scope))
            entry.entry_attributes_as_dict['mobile'] = ['+86 138-0013-8000']
            self.assertFalse(recovery_otp.begin_recovery_otp(request, **scope))
            self.assertEqual(search.call_args.args[1], '(mobile=*1*3*8*0*0*1*3*8*0*0*0*)')
        self.assertEqual(self.transport.call_count, 2)
