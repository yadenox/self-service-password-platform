import base64
import json
import os
import socket
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

import yaml
from django.test import SimpleTestCase
from django.utils.translation import override

from apps.setup.wizard import build_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.managed import managed_fields
from utils.config.sms_provider_contracts import sms_provider_extension
from utils.sms.providers.http_provider import HTTPSMSProvider, _GatewayConnection, _addresses


ENDPOINT = 'https://sms-gateway.example.test/v1/messages'
MOBILE = '+1 650-555-0101'
FIXTURE_SECRET = 'synthetic-gateway-key'


class HTTPGatewayTests(SimpleTestCase):
    def setUp(self):
        self.provider = HTTPSMSProvider()
        self.provider.config = ConfigManager()
        self.settings = {'endpoint': ENDPOINT}
        self.provider.config._config = {'sms': {'http': self.settings}}
        self.environ = self.enterContext(patch.dict(os.environ, {'SSPP_SMS_HTTP_ENDPOINT': ENDPOINT}, clear=True))
        self.gateway = self.enterContext(patch('utils.sms.providers.http_provider._GatewayConnection'))
        self.connection = self.gateway.return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = b'{"accepted": true}'
        self.enterContext(override('en'))

    def payload(self):
        args, kwargs = self.connection.request.call_args
        self.assertEqual(args, ('POST', '/v1/messages'))
        return kwargs['headers'], kwargs['body']

    def configure_auth(self, mode):
        self.settings.update(auth_mode=mode, auth_secret=FIXTURE_SECRET, auth_endpoint=ENDPOINT)
        self.environ.update(SSPP_SMS_HTTP_AUTH_MODE=mode, SSPP_SMS_HTTP_AUTH_SECRET=FIXTURE_SECRET,
                            SSPP_SMS_HTTP_AUTH_ENDPOINT=ENDPOINT)

    def test_discovered_with_all_delivery_capabilities_and_international_numbers(self):
        extension = sms_provider_extension('http')
        self.assertEqual(extension.capabilities, {'verification', 'recovery', 'expiry', 'contact_notice'})
        self.assertTrue(extension.e164_numbers)
        self.assertTrue(extension.builtin_notice_templates)
        self.assertEqual(set(extension.setup_fields) - set(extension.optional_setup_fields), {'endpoint'})

    def test_setup_can_export_international_recovery_without_materializing_credentials(self):
        fields = {field.path: field for field in managed_fields(self.provider.config)}
        self.assertTrue(fields['sms.http.endpoint'].read_only)
        self.assertTrue(fields['sms.http.auth_endpoint'].read_only)
        self.assertTrue(fields['sms.http.auth_secret'].secret)
        values = {
            'site': {'home_url': 'https://password.example.test'},
            'directory': {
                'ldap_type': 'openldap', 'host': 'directory.example.test', 'base_dn': 'dc=example,dc=test',
                'disable_policy': 'shadow_expire',
            },
            'authentication': {'directory_login': True, 'recovery_reset': ['sms']},
        }
        config_yaml = build_config(values, {
            'SSPP_SMS_PROVIDER': 'http',
            'SSPP_RECOVERY_SMS_ATTRIBUTE': 'mobile',
            'SSPP_SMS_HTTP_ENDPOINT': ENDPOINT,
            'SSPP_SMS_HTTP_AUTH_MODE': 'bearer',
            'SSPP_SMS_HTTP_AUTH_ENDPOINT': ENDPOINT,
            'SSPP_SMS_HTTP_AUTH_SECRET': FIXTURE_SECRET,
            'SSPP_SMS_HTTP_ALLOW_PRIVATE': 'true',
            'SSPP_SMS_HTTP_SUCCESS_STATUS': '202',
        })
        self.assertNotIn(FIXTURE_SECRET, config_yaml)
        self.assertNotIn(ENDPOINT, config_yaml)
        sms = yaml.safe_load(config_yaml)['sms']
        self.assertEqual(sms['provider'], 'http')
        self.assertEqual(sms['http']['endpoint'], '${SSPP_SMS_HTTP_ENDPOINT}')
        self.assertEqual(sms['http']['auth_secret'], '${SSPP_SMS_HTTP_AUTH_SECRET}')
        self.assertIs(sms['http']['allow_private'], True)
        self.assertEqual(sms['http']['success_status'], 202)

    def test_json_post_uses_explicit_success_and_stable_field_mapping(self):
        self.configure_auth('bearer')
        self.settings.update(recipient_field='destination', message_field='text', code_field='otp',
                             kind_field='event', static_fields={'source': 'sspp'})
        self.assertEqual(self.provider.send_verification_code(MOBILE, '123456'), (True, ''))
        headers, raw = self.payload()
        self.assertEqual(headers['Content-Type'], 'application/json; charset=utf-8')
        self.assertEqual(headers['Authorization'], f'Bearer {FIXTURE_SECRET}')
        data = json.loads(raw)
        self.assertEqual(data.pop('text'), 'Your verification code is 123456. Enter it before it expires.')
        self.assertEqual(data, {'destination': '+16505550101', 'otp': '123456', 'event': 'verification',
                                'source': 'sspp'})

    def test_form_post_with_basic_auth_and_status_only_response(self):
        self.configure_auth('basic')
        self.settings.update(format='form', auth_username='operator', success_field='', success_status=204,
                             static_fields={'campaign': 7, 'transactional': True})
        self.environ['SSPP_SMS_HTTP_AUTH_USERNAME'] = 'operator'
        self.response.status = 204
        self.assertTrue(self.provider.send_verification_code(MOBILE, '123456')[0])
        headers, body = self.payload()
        self.assertEqual(headers['Content-Type'], 'application/x-www-form-urlencoded')
        self.assertEqual(headers['Authorization'], 'Basic ' + base64.b64encode(f'operator:{FIXTURE_SECRET}'.encode()).decode())
        self.assertEqual(parse_qs(body.decode())['to'], ['+16505550101'])
        self.assertEqual(parse_qs(body.decode())['transactional'], ['true'])
        self.response.read.assert_not_called()

    def test_contact_and_expiry_have_typed_messages_and_no_otp_field(self):
        self.configure_auth('api_key')
        self.settings.update(kind_field='kind', code_field='code', expires_at_field='expiry',
                             operation_field='operation')
        self.assertEqual(self.provider.send_expiry_notice(
            MOBILE, template_id='upcoming', expires_at='2030-08-20 17:31+08:00',
        ), 'sent')
        headers, body = self.payload()
        self.assertEqual(headers['X-API-Key'], FIXTURE_SECRET)
        expiry = json.loads(body)
        self.assertEqual(expiry['kind'], 'upcoming')
        self.assertEqual(expiry['expiry'], '2030-08-20 17:31+08:00')
        self.assertNotIn('code', expiry)
        self.assertTrue(self.provider.send_contact_notice(MOBILE, template_id='contact_notice', operation='delete'))
        _, body = self.payload()
        contact = json.loads(body)
        self.assertEqual(contact['kind'], 'contact_notice')
        self.assertEqual(contact['operation'], 'delete')
        self.assertNotIn('code', contact)

    def test_declared_success_checks_distinguish_rejection_from_unknown(self):
        self.settings.update(success_field='result.code', success_value='0')
        for status, body, expected in (
            (200, b'{"result":{"code":0}}', 'sent'),
            (200, b'{"result":{"code":42}}', 'failed'),
            (200, b'{"result":{"code":false}}', 'unknown'),
            (200, b'[]', 'unknown'),
            (200, b'{}', 'unknown'),
            (200, b'{' * (64 * 1024 + 1), 'unknown'),
            (204, b'', 'unknown'),
            (302, b'', 'unknown'),
            (400, b'', 'failed'),
            (408, b'', 'unknown'),
            (503, b'', 'unknown'),
        ):
            with self.subTest(status=status, expected=expected):
                self.connection.request.reset_mock()
                self.response.status = status
                self.response.read.return_value = body
                self.assertEqual(self.provider.send_expiry_notice(MOBILE, template_id='test', expires_at=''), expected)
                self.connection.request.assert_called_once()

    def test_transport_errors_do_not_echo_credentials_or_try_again(self):
        self.configure_auth('bearer')
        self.connection.request.side_effect = OSError(f'{FIXTURE_SECRET} {MOBILE} 123456')
        with self.assertLogs(self.provider.logger.name, level='WARNING') as capture:
            accepted, error = self.provider.send_verification_code(MOBILE, '123456')
        self.assertFalse(accepted)
        self.assertNotIn(FIXTURE_SECRET, error + str(capture.output))
        self.assertNotIn(MOBILE, error + str(capture.output))
        self.assertNotIn('123456', error + str(capture.output))
        self.connection.request.assert_called_once()

    def test_yaml_cannot_choose_another_destination_or_reuse_authentication(self):
        new_endpoint = 'https://different.example.test/sms'
        self.configure_auth('bearer')
        self.settings.update(endpoint=new_endpoint, auth_endpoint=new_endpoint)
        self.assertFalse(self.provider.send_verification_code(MOBILE, '123456')[0])
        self.environ['SSPP_SMS_HTTP_ENDPOINT'] = new_endpoint
        self.assertFalse(self.provider.send_verification_code(MOBILE, '123456')[0])
        self.gateway.assert_not_called()

    def test_invalid_urls_and_private_opt_in_cannot_create_a_request(self):
        for endpoint in (
            'http://sms-gateway.example.test/v1/messages', 'https://user@host.example.test/',
            'https://host.example.test/?token=synthetic', 'https://localhost:8765/',
            'https://127.0.0.1:8765/', 'https://169.254.169.254/', 'https://[::1]/',
            'https://[fd00:ec2::254]/', 'https://168.63.129.16/',
        ):
            with self.subTest(endpoint=endpoint):
                self.settings.update(endpoint=endpoint, allow_private=True)
                with self.assertRaises(ConfigurationError):
                    self.provider.validate_config()
        endpoint = 'https://10.20.30.40:8443/messages'
        self.settings.update(endpoint=endpoint, allow_private=True)
        self.environ['SSPP_SMS_HTTP_ENDPOINT'] = endpoint
        self.assertFalse(self.provider.send_verification_code(MOBILE, '123456')[0])
        self.gateway.assert_not_called()
        self.environ['SSPP_SMS_HTTP_ALLOW_PRIVATE'] = 'true'
        self.assertTrue(self.provider.send_verification_code(MOBILE, '123456')[0])
        self.gateway.assert_called_once_with('10.20.30.40', 8443, allow_private=True)


def _ipv4_result(address):
    return socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', (address, 443)


class HTTPGatewayConnectionTests(SimpleTestCase):
    def test_dns_is_checked_before_any_socket_connects(self):
        for address in ('127.0.0.1', '169.254.169.254', '168.63.129.16', '100.100.100.200', '224.0.0.1'):
            with self.subTest(address=address), patch('socket.getaddrinfo', return_value=[
                _ipv4_result('93.184.216.34'), _ipv4_result(address),
            ]):
                with self.assertRaises(OSError):
                    _addresses('sms-gateway.example.test', 443, allow_private=True)

    def test_https_uses_the_checked_private_address_and_original_tls_hostname(self):
        result = _ipv4_result('10.20.30.40')
        with patch('socket.getaddrinfo', return_value=[result]) as dns:
            with self.assertRaises(OSError):
                _addresses('sms-gateway.example.test', 443, allow_private=False)
            dns.reset_mock()
            connection = _GatewayConnection('sms-gateway.example.test', 443, allow_private=True)
            self.assertTrue(connection._tls_context.check_hostname)
            fake_socket = MagicMock()
            fake_socket.__enter__.return_value = fake_socket
            with patch('socket.socket', return_value=fake_socket), patch.object(
                connection._tls_context, 'wrap_socket',
            ) as tls:
                connection.connect()
                fake_socket.connect.assert_called_once_with(('10.20.30.40', 443))
                tls.assert_called_once_with(fake_socket, server_hostname='sms-gateway.example.test')
            dns.assert_called_once()
