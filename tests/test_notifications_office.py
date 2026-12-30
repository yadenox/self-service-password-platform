import json
from contextlib import nullcontext
from io import StringIO
from unittest.mock import Mock, call, patch

from django.core import mail
from django.core.cache import cache
from django.core.cache.backends.locmem import LocMemCache
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings

from apps.password_manager.notifications import Recipient, deliver_expiry_reminder, directory_recipients, notify_operation
from apps.password_manager.office_notifications import OfficeChannel, validate_office_notifications
from tests.test_notifications import (
    COMMAND_MODULE, EXPIRY, EXPIRY_MODULE, NOTIFICATION_MODULE, NOW, REMINDER_DN, USER_DN, directory_adapter,
)
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.realms import use_realm


OFFICE_MODULE = 'apps.password_manager.office_notifications'
HTTPS_CONNECTION = f'{OFFICE_MODULE}.http.client.HTTPSConnection'
PROVIDER_FIXTURES = {
    'wework': (
        'staff-1', {'corp_id': 'corp', 'agent_secret': 'secret', 'agent_id': 12},
        {'errcode': 0, 'access_token': 'demo-token', 'expires_in': 7200},
    ),
    'ding': (
        'staff-2', {'app_key': 'key', 'app_secret': 'secret', 'app_id': 34},
        {'errcode': 0, 'access_token': 'demo-token', 'expires_in': 7200},
    ),
    'feishu': (
        'ou_staff3', {'app_id': 'cli_app', 'app_secret': 'secret'},
        {'code': 0, 'tenant_access_token': 'demo-token', 'expire': 7200},
    ),
}


class ExpiryOfficeLinkTests(SimpleTestCase):
    def test_preview_uses_candidate_lookup_and_never_fetches_a_live_member(self):
        config = get_config()
        data = config.to_dict()
        data['office_links'] = {'enabled': True}
        adapter = directory_adapter()
        identity = adapter.resolve_identity.return_value
        channel = OfficeChannel('wework', 'officeWeWorkId', {'corp_id': 'fixture', 'agent_id': 1})
        with (patch.object(config, '_config', data),
              patch('apps.control.office_links.has_trusted_office_recipient', return_value=True) as candidate,
              patch('apps.control.office_links.resolve_trusted_office_recipient', return_value='member-fixture') as live):
            recipients = directory_recipients(adapter, 'staff1', False, [channel], identity=identity, preview=True)
            self.assertEqual([item.channel for item in recipients], ['wework'])
            self.assertIsNone(recipients[0].address)
            candidate.assert_called_once_with('default', 'entry-1', channel, directory_mail='employee@example.invalid')
            live.assert_not_called()

            recipients = directory_recipients(adapter, 'staff1', False, [channel], identity=identity)
            self.assertEqual([item.address for item in recipients], ['member-fixture'])
            live.assert_called_once_with('default', 'entry-1', channel, directory_mail='employee@example.invalid')

            adapter.search_user.return_value[1]['officeWeWorkId'] = ['bad value', 'other value']
            self.assertEqual(directory_recipients(adapter, 'staff1', False, [channel], identity=identity), [])
            self.assertEqual(live.call_count, 1)

    @override_settings(PUBLIC_ORIGIN='https://password.example.invalid')
    def test_expiry_link_uses_the_office_app_entry_at_the_public_origin(self):
        for name, (address, credentials, _) in PROVIDER_FIXTURES.items():
            recipient = Recipient(address, OfficeChannel(name, 'officeId', credentials))
            with (self.subTest(channel=name), patch(f'{EXPIRY_MODULE}.timezone.now', return_value=NOW),
                  patch.object(get_config(), 'enabled_providers', return_value=[name]),
                  patch.object(OfficeChannel, 'deliver', autospec=True, return_value=('accepted', '')) as send):
                outcome, _ = deliver_expiry_reminder(recipient, EXPIRY)
                self.assertEqual(outcome, 'accepted')
                self.assertIn(f'https://password.example.invalid/auth/{name}?realm=default&next=serviceCenter',
                              send.call_args.args[2])

    @override_settings(PUBLIC_ORIGIN='https://password.example.invalid')
    def test_office_delivery_uses_web_link_when_the_provider_cannot_sign_in(self):
        address, credentials, _ = PROVIDER_FIXTURES['wework']
        recipient = Recipient(address, OfficeChannel('wework', 'officeId', credentials))
        with (patch(f'{EXPIRY_MODULE}.timezone.now', return_value=NOW),
              patch.object(get_config(), 'enabled_providers', return_value=[]),
              patch.object(OfficeChannel, 'deliver', autospec=True, return_value=('accepted', '')) as send):
            self.assertEqual(deliver_expiry_reminder(recipient, EXPIRY)[0], 'accepted')
        self.assertIn('https://password.example.invalid/changePassword?realm=default', send.call_args.args[2])


def _response_connection(body, status=200):
    response = Mock(status=status)
    response.read.return_value = body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
    connection = Mock()
    connection.getresponse.return_value = response
    return connection


def _realm_config(platform, attribute, credentials):
    return {
        'oauth_providers': {platform: credentials},
        'notifications': {
            'office': {platform: {'recipient_attribute': attribute}},
            'expiry': {'base_dn': REMINDER_DN},
        },
    }


def _office_config():
    return {
        'notifications': {'office': {'operations': {'enabled': True}, 'expiry': {'enabled': True}}},
        'realms': {
            'east': _realm_config('wework', 'officeWeWorkId', {
                'corp_id': 'east-company', 'agent_secret': 'east-secret', 'agent_id': 123,
            }),
            'west': _realm_config('wework', 'officeWeWorkId', {
                'corp_id': 'west-company', 'agent_secret': 'west-secret', 'agent_id': 456,
            }),
        },
    }


class OfficePlatformContractTests(SimpleTestCase):
    def test_provider_specific_token_and_message_contracts(self):
        message = '密码重置通知'
        cases = [
            (
                'wework', 'qyapi.weixin.qq.com', '/cgi-bin/gettoken?corpid=corp&corpsecret=secret',
                '/cgi-bin/message/send?access_token=demo-token', {'errcode': 0, 'msgid': 'test-message'},
                {'touser': 'staff-1', 'agentid': 12, 'msgtype': 'text', 'text': {'content': message}},
            ),
            (
                'ding', 'oapi.dingtalk.com', '/gettoken?appkey=key&appsecret=secret',
                '/topapi/message/corpconversation/asyncsend_v2?access_token=demo-token', {'errcode': 0, 'task_id': 42},
                {'userid_list': 'staff-2', 'agent_id': 34, 'to_all_user': False,
                 'msg': {'msgtype': 'text', 'text': {'content': message}}},
            ),
            (
                'feishu', 'open.feishu.cn', '/open-apis/auth/v3/tenant_access_token/internal',
                '/open-apis/im/v1/messages?receive_id_type=open_id', {'code': 0, 'data': {'message_id': 'om_test'}},
                {'receive_id': 'ou_staff3', 'msg_type': 'text', 'content': '{"text": "密码重置通知"}'},
            ),
        ]
        for platform, host, token_path, message_path, sent, payload in cases:
            with self.subTest(platform=platform):
                user, credentials, token = PROVIDER_FIXTURES[platform]
                channel = OfficeChannel(platform, 'dsOfficeId', credentials)
                token_connection = _response_connection(token)
                first_send, second_send = _response_connection(sent), _response_connection(sent)
                exchanges = [token_connection, first_send, second_send]
                with patch(HTTPS_CONNECTION, side_effect=exchanges) as connect:
                    self.assertTrue(channel.send(user, message))
                    self.assertTrue(channel.send(user, message))
                self.assertEqual(connect.call_args_list, [call(host, timeout=5)] * 3)
                token_request = token_connection.request.call_args
                send_request = first_send.request.call_args
                self.assertEqual(send_request.args, ('POST', message_path))
                self.assertEqual(json.loads(send_request.kwargs['body']), payload)
                self.assertEqual(send_request.kwargs['headers']['Content-Type'], 'application/json; charset=utf-8')
                if platform == 'feishu':
                    self.assertEqual(token_request.args, ('POST', token_path))
                    self.assertEqual(json.loads(token_request.kwargs['body']), credentials)
                    self.assertEqual(send_request.kwargs['headers']['Authorization'], 'Bearer demo-token')
                else:
                    self.assertEqual(token_request.args, ('GET', token_path))
                    self.assertIsNone(token_request.kwargs['body'])
                    self.assertNotIn('Authorization', send_request.kwargs['headers'])
                for connection in exchanges:
                    connection.getresponse.return_value.close.assert_called_once()
                    connection.close.assert_called_once()

    def test_rejects_multiple_recipients_and_broadcast(self):
        for provider in ('wework', 'ding', 'feishu'):
            channel = OfficeChannel(provider, 'employeeOfficeId', {})
            for value in ('', None, '@all', 'staff1|staff2', 'staff1,staff2', 'staff1\n', ['staff1', 'staff2']):
                with self.subTest(provider=provider, value=value):
                    self.assertIsNone(channel.recipient({'employeeOfficeId': value}))
                    with patch(HTTPS_CONNECTION) as connect:
                        self.assertFalse(channel.send(value, '密码修改通知'))
                    connect.assert_not_called()

    def test_platform_errors_and_incomplete_acknowledgements_fail(self):
        cases = {
            'wework': (
                {'errcode': 81013}, {'errcode': 0, 'invaliduser': 'staff-1'},
                {'errcode': 0, 'unlicenseduser': 'staff-1'}, {'errcode': False},
            ),
            'ding': (
                {'errcode': 88}, {'errcode': 0}, {'errcode': 0, 'task_id': True},
                {'errcode': 0, 'task_id': -1}, {'errcode': False, 'task_id': 42},
            ),
            'feishu': (
                {'code': 230034}, {'code': 0}, {'code': 0, 'data': {'message_id': ''}},
                {'code': False, 'data': {'message_id': 'om_test'}},
            ),
        }
        for provider, failures in cases.items():
            user, credentials, token = PROVIDER_FIXTURES[provider]
            for failure in failures:
                with self.subTest(provider=provider, failure=failure):
                    channel = OfficeChannel(provider, 'employeeOfficeId', credentials)
                    exchanges = [_response_connection(token), _response_connection(failure)]
                    with patch(HTTPS_CONNECTION, side_effect=exchanges) as connect:
                        self.assertFalse(channel.send(user, '密码修改通知'))
                    self.assertEqual(connect.call_count, 2)

    def test_token_rejection_or_unusable_value_prevents_sending(self):
        for provider, (user, credentials, token) in PROVIDER_FIXTURES.items():
            code_key, token_key = ('code', 'tenant_access_token') if provider == 'feishu' else ('errcode', 'access_token')
            for failed in (dict(token, **{code_key: 1}), dict(token, **{token_key: 'token\r\n'})):
                channel = OfficeChannel(provider, 'employeeOfficeId', credentials)
                with self.subTest(provider=provider):
                    with patch(HTTPS_CONNECTION, return_value=_response_connection(failed)) as connect:
                        with self.assertRaisesMessage(OSError, 'Office notification token unavailable'):
                            channel.send(user, '密码修改通知')
                    connect.assert_called_once()

    def test_http_errors_and_timeouts_do_not_retry_a_message(self):
        for provider, (user, credentials, token) in PROVIDER_FIXTURES.items():
            for status in (307, 400, 503, None):
                with self.subTest(provider=provider, status=status):
                    channel = OfficeChannel(provider, 'employeeOfficeId', credentials)
                    token_connection = _response_connection(token)
                    rejection = _response_connection({'error': 'ignored response details'}, status=status)
                    if status is None:
                        rejection.getresponse.side_effect = TimeoutError('request timed out')
                    with patch(HTTPS_CONNECTION, side_effect=[token_connection, rejection]) as connect:
                        with self.assertRaises(OSError):
                            channel.send(user, '密码修改通知')
                    self.assertEqual(connect.call_count, 2)
                    rejection.close.assert_called_once()
                    rejection.getresponse.return_value.read.assert_not_called()

    def test_oversized_or_malformed_response_is_rejected(self):
        user, credentials, _ = PROVIDER_FIXTURES['wework']
        for body in (b'<html>not JSON</html>', b'[]', b'{"errcode": 0}' + b' ' * 65536):
            channel = OfficeChannel('wework', 'employeeOfficeId', credentials)
            with patch(HTTPS_CONNECTION, return_value=_response_connection(body)) as connect:
                with self.assertRaises(ValueError):
                    channel.send(user, '密码修改通知')
            connect.assert_called_once()

    def test_configuration_uses_only_the_requested_realm(self):
        config = ConfigManager()
        config._config = _office_config()
        _, east = validate_office_notifications(config, 'east')
        _, west = validate_office_notifications(config, 'west')
        self.assertEqual(east[0].credentials['agent_id'], 123)
        self.assertEqual(west[0].credentials['agent_id'], 456)
        config._config['realms']['west']['oauth_providers'].clear()
        with self.assertRaisesMessage(ConfigurationError, '办公平台应用凭据缺失'):
            validate_office_notifications(config, 'west')


@override_settings(PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=False, PASSWORD_EXPIRY_REMINDERS_ENABLED=False)
class OfficeDirectoryIntegrationTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch.object(get_config(), '_config', _office_config()))
        self.adapter = directory_adapter()
        self.adapter.search_user.return_value = True, {'officeWeWorkId': 'directory-managed-id'}
        cache.clear()
        self.addCleanup(cache.clear)

    def test_operation_requires_verified_stable_id_and_uses_the_selected_realm_application(self):
        with use_realm('west'):
            with patch(f'{NOTIFICATION_MODULE}.LDAPFactory.create_adapter', return_value=self.adapter) as factory:
                with patch.object(OfficeChannel, 'send', autospec=True, return_value=True) as send:
                    self.assertFalse(notify_operation('staff1', 'reset', stable_id='replaced-entry'))
                    self.adapter.search_user.assert_not_called()
                    self.assertTrue(notify_operation('staff1', 'reset', stable_id='entry-1'))
        factory.assert_called_with()
        self.adapter.search_user.assert_called_once_with('staff1', attributes=['officeWeWorkId'])
        send.assert_called_once()
        channel, recipient, message = send.call_args.args
        self.assertEqual(channel.credentials['agent_id'], 456)
        self.assertEqual(recipient, 'directory-managed-id')
        self.assertNotIn('staff1', message)
        self.assertEqual(mail.outbox, [])

    @override_settings(PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=True)
    def test_office_timeout_is_redacted_and_does_not_block_email(self):
        self.adapter.search_user.return_value = True, {
            'mail': 'employee@example.invalid', 'officeWeWorkId': 'directory-managed-id',
        }
        token_connection = _response_connection(PROVIDER_FIXTURES['wework'][2])
        message_connection = Mock()
        message_connection.getresponse.side_effect = TimeoutError('sensitive-provider-details')
        with (
            use_realm('east'),
            patch(f'{NOTIFICATION_MODULE}.LDAPFactory.create_adapter', return_value=self.adapter),
            patch(f'{NOTIFICATION_MODULE}.record_notification_delivery') as metrics,
            patch(HTTPS_CONNECTION, side_effect=[token_connection, message_connection]),
            self.assertLogs(NOTIFICATION_MODULE, level='WARNING') as captured,
        ):
            self.assertTrue(notify_operation('staff1', 'reset', stable_id='entry-1'))

        self.assertEqual(mail.outbox[0].to, ['employee@example.invalid'])
        self.assertNotIn('sensitive-provider-details', '\n'.join(captured.output))
        self.assertEqual(metrics.call_args_list, [
            call(kind='operation', result='sent'), call(kind='operation', result='failed'),
        ])

    @override_settings(TIME_ZONE='Asia/Shanghai', USE_TZ=True, PASSWORD_EXPIRY_REMINDER_DAYS=[2])
    def test_expiry_requires_explicit_realm_and_deduplicates_per_realm(self):
        with self.assertRaisesMessage(CommandError, '请用 --realm 指定有效的目录域'):
            call_command('remind_expiry')

        with patch(f'{EXPIRY_MODULE}.LDAPFactory.create_adapter', return_value=self.adapter) as factory:
            with patch(f'{EXPIRY_MODULE}.timezone.now', return_value=NOW):
                with patch(f'{EXPIRY_MODULE}.iter_reminder_accounts', return_value=[('staff1', USER_DN, 'entry-1')]):
                    with (patch(f'{COMMAND_MODULE}.RedisCache', LocMemCache),
                          patch(f'{EXPIRY_MODULE}.expiry_task_lock', return_value=nullcontext(Mock()))):
                        with patch.object(OfficeChannel, 'deliver', autospec=True, return_value=('accepted', '')) as send:
                            call_command('remind_expiry', '--realm', 'east', stdout=StringIO())
                            send.assert_not_called()
                            for realm in ('east', 'east', 'west'):
                                call_command('remind_expiry', '--send', '--realm', realm, stdout=StringIO())

        self.assertEqual([call.args[0].credentials['agent_id'] for call in send.call_args_list], [123, 456])
        factory.assert_called_with(read_only=False)
        self.assertEqual(mail.outbox, [])
