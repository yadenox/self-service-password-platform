import json
import time
from base64 import urlsafe_b64encode
from hashlib import sha256
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.control.directory_login import _trusted_grant
from apps.password_manager.response_handler import SessionManager
from tests import test_directory as directory
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.ldap.factory import LDAPFactory
from utils.ldap.openldap_adapter import OpenLDAPAdapter
from utils.oauth.factory import OAuthFactory


TENANT = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
OTHER_TENANT = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'
PERSONAL_TENANT = '9188040d-6c67-4c5b-b112-36a304b66dad'
USER_OBJECT = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
CLIENT_ID = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'
AUTHORITY = 'https://login.microsoftonline.com'
TENANT_URL = f'{AUTHORITY}/{TENANT}'
ISSUER = f'{TENANT_URL}/v2.0'
ATTRIBUTE = 'ssppEntraIdentity'
EXTERNAL_ID = f'{TENANT}:{USER_OBJECT}'
ORIGIN = 'https://testserver'


@override_settings(PUBLIC_ORIGIN=ORIGIN, CONTROL_ENABLED=True, CONSOLE_MFA_REQUIRED=True)
class EntraLoginTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.signing_key.public_key()))
        cls.jwk.update(kid='fixture-signing-key', use='sig', issuer=f'{AUTHORITY}/{{tenantid}}/v2.0')

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = get_config()
        selection = self.config.get_dict('auth')
        self.enterContext(patch.dict(selection, {'providers': ['entra']}))
        self.enterContext(patch.dict(self.config.get_dict('oauth'), {'home_url': ORIGIN}))
        self.entra_config = {
            'tenant_id': TENANT, 'client_id': CLIENT_ID, 'client_secret': 'fixture-client-secret',
            'directory_attribute': ATTRIBUTE,
        }
        self.enterContext(patch.dict(self.config.get_dict('oauth_providers'), {'entra': self.entra_config}))
        self.metadata = {
            'issuer': ISSUER,
            'authorization_endpoint': f'{TENANT_URL}/oauth2/v2.0/authorize',
            'token_endpoint': f'{TENANT_URL}/oauth2/v2.0/token',
            'jwks_uri': f'{TENANT_URL}/discovery/v2.0/keys',
            'userinfo_endpoint': 'https://graph.microsoft.com/oidc/userinfo',
            'response_types_supported': ['code'],
            'code_challenge_methods_supported': ['S256', 'plain'],
            'id_token_signing_alg_values_supported': ['RS256'],
            'token_endpoint_auth_methods_supported': ['client_secret_post', 'private_key_jwt'],
        }
        self.discovery = f'{ISSUER}/.well-known/openid-configuration'
        self.signing_keys = [self.jwk]
        self.http = self.enterContext(patch(
            'utils.oauth.providers.oidc_provider.requests.request', side_effect=self._microsoft_response,
        ))
        self.directory = self.enterContext(patch.object(LDAPFactory, 'create_adapter'))
        self.directory.side_effect = AssertionError('Unexpected directory connection')

    def _microsoft_response(self, method, url, **kwargs):
        if (method, url) == ('GET', self.discovery):
            data = self.metadata
        elif (method, url) == ('POST', f'{TENANT_URL}/oauth2/v2.0/token'):
            data = {'id_token': self.id_token, 'access_token': 'unused-fixture-token', 'token_type': 'Bearer'}
        elif (method, url) == ('GET', f'{TENANT_URL}/discovery/v2.0/keys'):
            data = {'keys': self.signing_keys}
        else:
            self.fail(f'Unexpected Microsoft request {method} {url}')
        return Mock(status_code=200, **{'json.return_value': data})

    def _directory_search(self, *entries):
        conn = directory.DirectoryTests.make_connection()
        conn.entries = list(entries)

        def create_adapter():
            adapter = OpenLDAPAdapter(config={
                'ldap.host': 'directory.invalid', 'ldap.domain': 'example.invalid',
                'ldap.base_dn': directory.BASE_DN, 'ldap.login_user': 'fixture-bind',
                'ldap.login_password': 'fixture-directory-secret',
            })
            adapter.conn = conn
            return adapter

        self.directory.side_effect = create_adapter
        return conn

    def _start(self, browser):
        response = browser.get(reverse('auth'), {'provider': 'entra', 'next': 'serviceCenter'}, secure=True)
        self.assertEqual(response.status_code, 200, response.headers.get('Location'))
        oauth = response.context['oauth_config']
        self.assertEqual(oauth['redirect_url'], f'{ORIGIN}/resetPassword?entry=default.entra')
        self.assertNotContains(response, self.entra_config['client_secret'])
        self.authorization = parse_qs(urlsplit(oauth['authorization_url']).query)
        self.callback = {'entry': 'default.entra', 'state': oauth['state']}

    def _finish(self, browser, code, *, claims=None, callback=None):
        now = int(time.time())
        self.id_token = jwt.encode({
            'iss': ISSUER, 'aud': CLIENT_ID, 'sub': 'pairwise-subject', 'ver': '2.0',
            'tid': TENANT.upper(), 'oid': USER_OBJECT.upper(), 'iat': now, 'exp': now + 120,
            'nonce': self.authorization['nonce'][0], 'email': 'different@example.invalid',
            'upn': 'different@example.invalid', 'preferred_username': 'different@example.invalid',
            'email_verified': True, **(claims or {}),
        }, self.signing_key, algorithm='RS256', headers={'kid': self.jwk['kid']})
        query = urlencode({**self.callback, 'code': code, **(callback or {})})
        return browser.get(f'{reverse("resetPassword")}?{query}', secure=True)

    def _assert_rejected(self, response, error='OAUTH_FAILED'):
        self.assertRedirects(response, f'/messages?result={error}', fetch_redirect_response=False)
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, response.wsgi_request.session)

    def test_employee_login_uses_verified_tenant_object_binding(self):
        entry = directory.DirectoryTests.openldap_entry(**{ATTRIBUTE: [EXTERNAL_ID]})
        conn = self._directory_search(entry)
        self._start(self.client)
        response = self._finish(self.client, 'valid-code')

        self.assertRedirects(response, reverse('serviceCenter'), fetch_redirect_response=False)
        grant = SessionManager.get_authorization(response.wsgi_request)
        self.assertEqual((grant['realm'], grant['provider'], grant['username'], grant['stable_id']), (
            'default', 'entra', 'Alice', str(directory.STABLE_ID),
        ))
        self.assertNotIn('oidc_console', grant)
        self.assertFalse(_trusted_grant(grant))
        first, second = conn.search.call_args_list
        self.assertEqual(first.args[1], f'({ATTRIBUTE}={EXTERNAL_ID})')
        self.assertIn('(uid=Alice)', second.args[1])
        self.assertNotIn('mail', second.kwargs['attributes'])

        self.assertEqual(self.authorization['scope'], ['openid profile'])
        self.assertEqual(self.authorization['response_type'], ['code'])
        self.assertEqual(self.authorization['response_mode'], ['query'])
        self.assertEqual(self.authorization['code_challenge_method'], ['S256'])
        self.assertNotIn('code_verifier', self.authorization)
        discovery, token, keys = self.http.call_args_list
        self.assertEqual(discovery.args, ('GET', self.discovery))
        self.assertEqual(keys.args, ('GET', self.metadata['jwks_uri']))
        self.assertEqual(token.args, ('POST', self.metadata['token_endpoint']))
        self.assertNotIn('auth', token.kwargs)
        form = token.kwargs['data']
        self.assertEqual(form['redirect_uri'], self.authorization['redirect_uri'][0])
        self.assertEqual(form['client_id'], CLIENT_ID)
        self.assertEqual(form['client_secret'], self.entra_config['client_secret'])
        verifier_hash = urlsafe_b64encode(sha256(form['code_verifier'].encode()).digest()).rstrip(b'=').decode()
        self.assertEqual(self.authorization['code_challenge'], [verifier_hash])

    def test_missing_directory_binding_does_not_fall_back_to_email(self):
        conn = self._directory_search()
        self._start(self.client)
        self._assert_rejected(self._finish(self.client, 'no-binding'), 'ACCOUNT_NOT_FOUND')
        conn.search.assert_called_once()
        self.assertEqual(conn.search.call_args.args[1], f'({ATTRIBUTE}={EXTERNAL_ID})')

    def test_wrong_tenant_invalid_object_or_non_user_fails_before_directory_lookup(self):
        for name, claims in (
            ('tenant', {'tid': OTHER_TENANT}), ('no-object', {'oid': None}),
            ('invalid-object', {'oid': 'not-an-object-guid'}), ('application', {'idtyp': 'app'}),
            ('token-version', {'ver': '1.0'}),
        ):
            with self.subTest(name=name):
                browser = Client()
                self._start(browser)
                self._assert_rejected(self._finish(browser, f'invalid-{name}', claims=claims))
        self.directory.assert_not_called()

    def test_key_from_another_tenant_is_rejected(self):
        self.signing_keys = [{**self.jwk, 'issuer': f'{AUTHORITY}/{OTHER_TENANT}/v2.0'}]
        self._start(self.client)
        self._assert_rejected(self._finish(self.client, 'wrong-key-issuer'))
        self.directory.assert_not_called()

    def test_discovery_endpoints_cannot_leave_the_configured_tenant(self):
        for field, url in (
            ('authorization_endpoint', f'{AUTHORITY}/{OTHER_TENANT}/oauth2/v2.0/authorize'),
            ('token_endpoint', 'https://not-microsoft.example.invalid/token'),
            ('jwks_uri', f'{AUTHORITY}/common/discovery/v2.0/keys'),
        ):
            with self.subTest(field=field), patch.dict(self.metadata, {field: url}):
                self.http.reset_mock()
                response = Client().get(reverse('auth'), {'provider': 'entra'}, secure=True)
                self.assertRedirects(response, '/messages?result=OAUTH_ERROR', fetch_redirect_response=False)
                self.assertEqual([call.args for call in self.http.call_args_list], [('GET', self.discovery)])

    def test_configuration_change_invalidates_pending_directory_binding(self):
        self._start(self.client)
        self.entra_config['directory_attribute'] = 'otherEntraIdentity'
        self._assert_rejected(self._finish(self.client, 'binding-changed'), 'INVALID_STATE')
        self.assertEqual([call.args for call in self.http.call_args_list], [('GET', self.discovery)])
        self.directory.assert_not_called()

    def test_configuration_requires_enterprise_tenant_and_https_origin(self):
        login = OAuthFactory.login_for('entra')
        login.validate_config(self.config, 'entra')
        for field, value in (
            ('tenant_id', 'organizations'), ('tenant_id', PERSONAL_TENANT),
            ('directory_attribute', 'mail;lang-en'), ('client_id', 'invalid-client'),
        ):
            with self.subTest(field=field, value=value), patch.dict(self.entra_config, {field: value}):
                with self.assertRaises(ConfigurationError) as error:
                    login.validate_config(self.config, 'entra')
                self.assertEqual(error.exception.field, f'oauth_providers.entra.{field}')
        with patch.dict(self.config.get_dict('oauth'), {'home_url': 'http://testserver'}):
            with self.assertRaises(ConfigurationError) as error:
                login.validate_config(self.config, 'entra')
            self.assertEqual(error.exception.field, 'oauth.home_url')
        with override_settings(PUBLIC_ORIGIN='http://testserver'):
            response = self.client.get(reverse('auth'), {'provider': 'entra'})
        self.assertRedirects(response, '/messages?result=OAUTH_ERROR', fetch_redirect_response=False)
