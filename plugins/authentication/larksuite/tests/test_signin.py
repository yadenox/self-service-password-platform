from base64 import urlsafe_b64encode
from hashlib import sha256
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from apps.password_manager.oauth_entry import office_client_providers
from apps.password_manager.response_handler import SessionManager
from apps.setup.wizard import _fill_providers, deployment_environ
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.ldap.factory import LDAPFactory
from utils.oauth import OAuthFactory
from utils.oauth.providers.feishu_provider import FeishuAPIClient
from utils.oauth.providers.larksuite_provider import LarkSuiteAPIClient
from utils.storage.memorystorage import MemoryStorage


@override_settings(CONTROL_ENABLED=False, PUBLIC_ORIGIN='https://testserver')
class LarkSuiteLoginTests(SimpleTestCase):
    client_id = 'cli_lark_offline'
    client_secret = 'lark-offline-secret'
    tenant_key = 'lark-offline-tenant'
    open_id = 'ou_offline123'
    login_name = 'Employee-123'
    token_url = 'https://accounts.larksuite.com/oauth/v3/token'
    userinfo_url = 'https://open.larksuite.com/open-apis/authen/v1/user_info'
    tenant_token_url = 'https://open.larksuite.com/open-apis/auth/v3/tenant_access_token/internal'
    member_url = f'https://open.larksuite.com/open-apis/contact/v3/users/{open_id}'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected network request')))
        self.config = get_config()
        self.oauth = self.config.get_dict('oauth')
        self.application = {
            'app_id': self.client_id, 'app_secret': self.client_secret,
            'tenant_key': self.tenant_key, 'trust_user_id_mapping': True,
        }
        self.enterContext(patch.dict(self.config.get_dict('auth'), {'providers': ['larksuite']}))
        self.enterContext(patch.dict(self.oauth, {
            'home_url': 'https://testserver', 'redirect_url_prefix': '/resetPassword',
            'user_identifier_mapping': {'larksuite': {'primary': 'email', 'fallback': ['mobile']}},
        }))
        self.enterContext(patch.dict(self.config.get_dict('oauth_providers'), {'larksuite': self.application}))
        storage = MemoryStorage()
        self.enterContext(patch('utils.oauth.providers.feishu_provider.get_token_storage', return_value=storage))
        self.enterContext(patch('utils.oauth.feishu_protocol.get_token_storage', return_value=storage))
        self.user_token = {'code': 0, 'token_type': 'Bearer', 'access_token': 'user-token-fixture'}
        self.userinfo = {'open_id': self.open_id, 'tenant_key': self.tenant_key, 'email': 'profile@example.invalid'}
        self.status = {
            'is_activated': True, 'is_frozen': False, 'is_resigned': False, 'is_exited': False, 'is_unjoin': False,
        }
        self.member = {
            'open_id': self.open_id, 'user_id': self.login_name, 'status': self.status,
            'email': 'member@example.invalid', 'mobile': '+6500000000',
        }
        self.http = self.enterContext(patch(
            'utils.oauth.providers.larksuite_provider.requests.request', side_effect=self._lark_http,
        ))
        self.directory = MagicMock()
        self.directory.__enter__.return_value = self.directory
        self.directory.resolve_identity.return_value = {'username': self.login_name, 'stable_id': 'offline-directory-id'}
        self.enterContext(patch.object(LDAPFactory, 'create_adapter', return_value=self.directory))

    def _lark_http(self, method, url, **kwargs):
        self.assertFalse(kwargs['allow_redirects'])
        self.assertEqual(kwargs['timeout'], 10)
        response = MagicMock(status_code=200)
        if (method, url) == ('POST', self.token_url):
            data = kwargs['data']
            challenge = urlsafe_b64encode(sha256(data['code_verifier'].encode('ascii')).digest()).rstrip(b'=').decode()
            self.assertEqual(self.auth_params['code_challenge'], [challenge])
            self.assertEqual(data, {
                'grant_type': 'authorization_code', 'client_id': self.client_id, 'client_secret': self.client_secret,
                'code': self.callback_code, 'redirect_uri': self.auth_params['redirect_uri'][0],
                'code_verifier': data['code_verifier'],
            })
            response.json.return_value = self.user_token
        elif (method, url) == ('GET', self.userinfo_url):
            self.assertEqual(kwargs['headers']['Authorization'], 'Bearer user-token-fixture')
            response.json.return_value = {'code': 0, 'data': self.userinfo}
        elif (method, url) == ('POST', self.tenant_token_url):
            self.assertEqual(kwargs['json'], {'app_id': self.client_id, 'app_secret': self.client_secret})
            response.json.return_value = {'code': 0, 'tenant_access_token': 'tenant-token-fixture', 'expire': 7200}
        elif (method, url) == ('GET', self.member_url):
            self.assertEqual(kwargs['headers']['Authorization'], 'Bearer tenant-token-fixture')
            self.assertEqual(kwargs['params'], {'user_id_type': 'open_id'})
            response.json.return_value = {'code': 0, 'data': {'user': self.member}}
        else:
            self.fail(f'Unexpected Lark request {method} {url}')
        return response

    def _start(self):
        response = self.client.get(reverse('auth'), {'provider': 'larksuite', 'next': 'serviceCenter'}, secure=True)
        self.assertEqual(response.status_code, 200, response.headers.get('Location'))
        browser = response.context['oauth_config']
        authorization_url = urlsplit(browser['authorization_url'])
        self.assertEqual(authorization_url._replace(query='').geturl(),
                         'https://accounts.larksuite.com/open-apis/authen/v1/authorize')
        self.auth_params = parse_qs(authorization_url.query)
        self.assertEqual(self.auth_params['client_id'], [self.client_id])
        self.assertEqual(self.auth_params['state'], [browser['state']])
        self.assertEqual(self.auth_params['code_challenge_method'], ['S256'])
        self.assertEqual(self.auth_params['redirect_uri'], ['https://testserver/resetPassword?entry=default.larksuite'])
        self.assertNotIn('code_verifier', self.auth_params)
        self.assertNotIn('scope', self.auth_params)
        self.assertNotContains(response, self.client_secret)
        self.callback_params = {'state': browser['state'], 'entry': 'default.larksuite'}

    def _callback(self, code='offline-code', *, secure=True, **changes):
        self.callback_code = code
        params = {**self.callback_params, 'code': code, **changes}
        return self.client.get(reverse('resetPassword'), {k: v for k, v in params.items() if v is not None},
                               secure=secure)

    def _assert_failure(self, response, reason):
        self.assertRedirects(response, f'/messages?result={reason}', fetch_redirect_response=False)
        self.assertIsNone(SessionManager.get_authorization(response.wsgi_request))

    def test_registered_provider_binds_full_administered_user_id(self):
        self._start()
        response = self._callback()
        self.assertRedirects(response, reverse('serviceCenter'), fetch_redirect_response=False)
        self.directory.resolve_identity.assert_called_once_with(self.login_name)
        grant = SessionManager.get_authorization(response.wsgi_request)
        self.assertEqual((grant['realm'], grant['provider'], grant['stable_id']),
                         ('default', 'larksuite', 'offline-directory-id'))
        self.assertEqual(self.http.call_count, 4)
        for private_value in ('offline-code', 'user-token-fixture', 'member@example.invalid', '+6500000000'):
            self.assertNotIn(private_value, repr(self.client.session.items()))
        self.assertRedirects(self._callback(), '/messages?result=INVALID_STATE', fetch_redirect_response=False)
        self.assertEqual(self.http.call_count, 4)

    def test_callback_requires_state_entry_https_and_original_application(self):
        for changes in ({'entry': None}, {'entry': 'default.feishu'}, {'state': 'wrong'}, {'secure': False}):
            with self.subTest(changes=changes):
                self._start()
                self._assert_failure(self._callback(**changes), 'INVALID_STATE')
        self._start()
        with patch.dict(self.application, tenant_key='changed-tenant'):
            self._assert_failure(self._callback(), 'INVALID_STATE')
        self._start()
        self._assert_failure(self._callback(iss='https://accounts.feishu.cn'), 'OAUTH_FAILED')
        self.http.assert_not_called()
        self.directory.resolve_identity.assert_not_called()

    def test_accepts_the_alternate_open_id_format_documented_by_userinfo(self):
        open_id = 'ou-offline123'
        self.userinfo['open_id'] = self.member['open_id'] = open_id
        self.member_url = f'https://open.larksuite.com/open-apis/contact/v3/users/{open_id}'
        self._start()
        self.assertRedirects(self._callback(), reverse('serviceCenter'), fetch_redirect_response=False)
        self.directory.resolve_identity.assert_called_once_with(self.login_name)

    def test_rejects_wrong_or_absent_tenant_before_contacts(self):
        for tenant_key in ('different-tenant', None):
            with self.subTest(tenant_key=tenant_key), patch.dict(self.userinfo, tenant_key=tenant_key):
                if tenant_key is None:
                    del self.userinfo['tenant_key']
                self.http.reset_mock()
                self._start()
                self._assert_failure(self._callback(f'wrong-tenant-{tenant_key}'), 'OAUTH_FAILED')
                self.assertEqual(self.http.call_count, 2)
        self.directory.resolve_identity.assert_not_called()

    def test_rejects_conflicting_inactive_or_unmappable_member(self):
        for changes, reason in (
            ({'open_id': 'ou_different'}, 'OAUTH_FAILED'),
            ({'status': {**self.status, 'is_resigned': True}}, 'EMPLOYEE_INACTIVE'),
            ({'status': {'is_activated': True}}, 'EMPLOYEE_INACTIVE'),
            ({'status': {**self.status, 'is_activated': 1}}, 'EMPLOYEE_INACTIVE'),
            ({'user_id': ''}, 'INVALID_IDENTITY'),
            ({'user_id': 'employee@example.invalid'}, 'INVALID_IDENTITY'),
        ):
            with self.subTest(changes=changes), patch.dict(self.member, changes):
                self._start()
                self._assert_failure(self._callback(f'member-code-{changes}'), reason)
        self.directory.resolve_identity.assert_not_called()

    def test_rejects_error_and_non_bearer_token_responses(self):
        for changes in ({'code': 20049}, {'code': False}, {'token_type': 'DPoP'}, {'error': 'invalid_grant'}):
            with self.subTest(changes=changes), patch.dict(self.user_token, changes):
                self._start()
                self.http.reset_mock()
                self._assert_failure(self._callback(f'invalid-token-{changes}'), 'OAUTH_FAILED')
                self.assertEqual(self.http.call_count, 1)
        self.directory.resolve_identity.assert_not_called()

    def test_requires_https_tenant_and_explicit_mapping_and_isolates_token_namespace(self):
        adapter = OAuthFactory.create_provider('larksuite')
        self.assertEqual(adapter.config_extension.credential_targets, ('app_id', 'tenant_key'))
        self.assertTrue(adapter.login.require_callback_entry)
        self.assertEqual(adapter.login.client_markers, ())
        self.assertEqual(office_client_providers('Lark/7.20.0'), {'feishu'})
        feishu = FeishuAPIClient(self.client_id, self.client_secret)
        lark = LarkSuiteAPIClient(self.client_id, self.client_secret)
        self.assertNotEqual(feishu._token_key, lark._token_key)
        for settings, changes, field in (
            (self.oauth, {'home_url': 'http://testserver'}, 'oauth.home_url'),
            (self.application, {'tenant_key': ''}, 'oauth_providers.larksuite.tenant_key'),
            (self.application, {'trust_user_id_mapping': False}, 'oauth_providers.larksuite.trust_user_id_mapping'),
        ):
            with self.subTest(changes=changes), patch.dict(settings, changes), self.assertRaises(ConfigurationError) as exc:
                adapter.login.validate_config(self.config, 'larksuite')
            self.assertEqual(exc.exception.field, field)

    def test_setup_wizard_only_enables_mapping_trust_when_explicitly_configured(self):
        for raw_env, expected in (({}, False), ({'LARKSUITE_TRUST_USER_ID_MAPPING': 'true'}, True)):
            with self.subTest(raw_env=raw_env):
                generated = {'oauth_providers': {}}
                _fill_providers(generated, ['larksuite'], deployment_environ(raw_env))
                settings = generated['oauth_providers']['larksuite']
                self.assertIs(settings['trust_user_id_mapping'], expected)
                self.assertEqual(settings['app_secret'], '${LARKSUITE_APP_SECRET}')
