import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import requests

from apps.control.integration_plugins import ProbeDiagnostic, TokenProbe
from apps.control.integration_probe import TokenProbeResult, check_application_token, probe_application_token
from utils.config.config_manager import ConfigManager
from utils.config.realms import use_realm


class IntegrationProbeTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config_path = Path(directory.name) / 'settings.yaml'
        self.options = {
            'wework': {'corp_id': 'test-corp', 'agent_secret': 'test-secret&x=42'},
            'ding': {'app_key': 'test-app-key', 'app_secret': 'test-ding-secret'},
            'feishu': {'app_id': 'test-app-id', 'app_secret': 'test-feishu-secret'},
        }
        self.config = self.load({'oauth_providers': self.options})
        self.transport = self.enterContext(patch('apps.control.integration_probe.HTTPAdapter')).return_value
        self.enterContext(patch.dict(os.environ, {'HTTPS_PROXY': 'http://ambient.invalid:8080'}, clear=True))

    def load(self, settings):
        self.config_path.write_text(json.dumps(settings), encoding='utf-8')
        config = ConfigManager()
        config.load_config(self.config_path, environ={})
        return config

    def mock_response(self, payload=b'{"errcode":0,"access_token":"synthetic-token"}', *, status=200):
        response = requests.Response()
        response.status_code = status
        response._content = payload
        response._content_consumed = True
        response.iter_content = Mock(wraps=response.iter_content)
        self.transport.send.return_value = response
        return response

    def test_only_the_fixed_application_token_endpoints_receive_credentials(self):
        cases = (
            ('wework', 200, b'{"errcode":0,"access_token":"test"}', 'GET',
             'https://qyapi.weixin.qq.com/cgi-bin/gettoken', {'corpid': 'test-corp', 'corpsecret': 'test-secret&x=42'}),
            ('ding', 200, b'{"errcode":0,"access_token":"test"}', 'GET',
             'https://oapi.dingtalk.com/gettoken', {'appkey': 'test-app-key', 'appsecret': 'test-ding-secret'}),
            ('feishu', 200, b'{"code":0,"tenant_access_token":"test"}', 'POST',
             'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
             {'app_id': 'test-app-id', 'app_secret': 'test-feishu-secret'}),
        )
        for provider, status, payload, method, endpoint, fields in cases:
            with self.subTest(provider=provider):
                self.transport.reset_mock()
                self.mock_response(payload, status=status)
                self.assertIs(check_application_token(self.config, provider), True)
                self.transport.send.assert_called_once()
                request, = self.transport.send.call_args.args
                options = self.transport.send.call_args.kwargs
                self.assertEqual(request.method, method)
                self.assertEqual(request.url.split('?', 1)[0], endpoint)
                if method == 'GET':
                    self.assertEqual(parse_qs(urlsplit(request.url).query), {key: [value] for key, value in fields.items()})
                else:
                    self.assertEqual(json.loads(request.body), fields)
                self.assertEqual(options, {'timeout': (2, 4), 'stream': True, 'verify': True, 'proxies': {}})

    def test_probe_uses_current_realm_and_explicit_transport_configuration(self):
        config = self.load({
            'realms': {
                'first': {'oauth_providers': self.options},
                'second': {'oauth_providers': {'wework': {
                    'corp_id': 'second-corp',
                    'agent_secret': 'second-secret',
                    'url': 'https://ignored.invalid/',
                }}},
            },
            'network': {'proxy': {'enabled': True, 'https_proxy': 'http://proxy.invalid:3128',
                                  'proxy_username': 'test-user', 'proxy_password': 'test-pass'}},
        })
        self.mock_response()
        with patch.dict(os.environ, {'REQUESTS_CA_BUNDLE': '/fixture/ca.pem'}):
            with use_realm('second', config=config):
                self.assertIs(check_application_token(config, 'wework'), True)
        request, = self.transport.send.call_args.args
        self.assertEqual(urlsplit(request.url).hostname, 'qyapi.weixin.qq.com')
        self.assertEqual(parse_qs(urlsplit(request.url).query), {
            'corpid': ['second-corp'], 'corpsecret': ['second-secret'],
        })
        self.assertEqual(self.transport.send.call_args.kwargs['verify'], '/fixture/ca.pem')
        self.assertEqual(self.transport.send.call_args.kwargs['proxies'], {
            'https': 'http://test-user:test-pass@proxy.invalid:3128',
        })

    def test_missing_credentials_unknown_provider_and_unloaded_input_send_nothing(self):
        for provider in ('oidc', 'https://arbitrary.invalid', ['ding']):
            with self.subTest(provider=provider):
                self.assertIs(check_application_token(self.config, provider), False)
        incomplete = self.load({'oauth_providers': {'ding': {'app_key': 'test-key', 'app_secret': ' '}}})
        self.assertIs(check_application_token(incomplete, 'ding'), False)
        self.assertIs(check_application_token({'oauth_providers': self.options}, 'ding'), False)
        self.transport.send.assert_not_called()

    def test_redirect_is_neither_followed_nor_read(self):
        response = self.mock_response(status=307)
        response.headers['Location'] = 'https://collect.invalid/'
        self.assertIs(check_application_token(self.config, 'wework'), False)
        self.transport.send.assert_called_once()
        response.iter_content.assert_not_called()

    def test_plugin_probe_requires_a_fixed_https_url_without_userinfo_or_query(self):
        for endpoint in ('http://fixture.invalid/token', 'https://name@fixture.invalid/token',
                         'https://fixture.invalid/token?redirect=elsewhere', 'https://fixture.invalid/token#section'):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                TokenProbe(method='POST', endpoint=endpoint, fields=(('fake_secret', 'app_secret'),),
                           code_field='code', token_field='access_token')
        self.transport.send.assert_not_called()

    def test_only_feishu_numeric_policy_code_yields_a_specific_diagnostic(self):
        cases = (
            ('feishu', 200, b'{"code":21001,"msg":"untrusted content"}', 21001),
            ('feishu', 200, b'{"code":"21001"}', TokenProbeResult.FAILED),
            ('feishu', 200, b'{"code":21002}', TokenProbeResult.FAILED),
            ('feishu', 403, b'{"code":21001}', TokenProbeResult.FAILED),
            ('ding', 200, b'{"errcode":21001}', TokenProbeResult.FAILED),
        )
        for provider, status, payload, expected in cases:
            with self.subTest(provider=provider, status=status, payload=payload):
                self.transport.reset_mock()
                self.mock_response(payload, status=status)
                result = probe_application_token(self.config, provider)
                if isinstance(expected, int):
                    self.assertIsInstance(result, ProbeDiagnostic)
                    self.assertEqual(result.code, expected)
                    self.assertNotIn('untrusted content', str(result.message))
                else:
                    self.assertIs(result, expected)
                self.transport.send.assert_called_once()
        self.transport.reset_mock()
        self.mock_response(b'{"code":21001}')
        self.assertIs(check_application_token(self.config, 'feishu'), False)
        self.transport.send.assert_called_once()

    def test_invalid_or_oversized_response_and_transport_error_return_false(self):
        for payload in (
            b'{"errcode":false,"access_token":"test"}',
            b'{"errcode":1,"access_token":"test"}',
            b'{"errcode":0,"access_token":" "}',
            b'{"errcode":0}',
            b'not json', b'[]', b' ' * (16 * 1024 + 1),
        ):
            with self.subTest(payload=payload[:40]):
                self.mock_response(payload)
                self.assertIs(check_application_token(self.config, 'wework'), False)
        self.transport.send.side_effect = requests.Timeout('synthetic secret in the transport error')
        self.assertIs(check_application_token(self.config, 'wework'), False)
