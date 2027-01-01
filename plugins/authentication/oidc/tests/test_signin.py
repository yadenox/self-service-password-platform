import json
import time
from base64 import urlsafe_b64encode
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.test import Client, SimpleTestCase
from django.urls import reverse
from requests.certs import where as default_ca_bundle

from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.ldap.factory import LDAPFactory


class OIDCLoginTests(SimpleTestCase):
    issuer = 'https://identity.example.invalid/realm/workforce'
    client_id = 'offline-oidc-client'
    client_secret = 'offline-oidc-secret'
    kid = 'workforce-signing-key'
    auth_url = 'https://identity.example.invalid/authorize'
    token_url = 'https://identity.example.invalid/token'
    keys_url = 'https://identity.example.invalid/keys'
    userinfo_url = 'https://identity.example.invalid/userinfo'
    email = 'employee@example.invalid'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.signing_key.public_key()))
        cls.jwk.update(kid=cls.kid, use='sig', alg='RS256')

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = get_config()
        self.enterContext(patch.dict(config.get_dict('auth'), {'providers': ['oidc']}))
        self.enterContext(patch.dict(config.get_dict('oauth_providers'), {
            'oidc': {
                'issuer': self.issuer,
                'client_id': self.client_id,
                'client_secret': self.client_secret,
                'allowed_email_domains': ['example.invalid'],
                'tenant_claim': 'tenant',
                'tenant_value': 'workforce',
            },
        }))
        self.oidc_config = config.get_dict('oauth_providers.oidc')
        self.metadata = {
            'issuer': self.issuer,
            'authorization_endpoint': self.auth_url,
            'token_endpoint': self.token_url,
            'jwks_uri': self.keys_url,
            'userinfo_endpoint': self.userinfo_url,
            'response_types_supported': ['code'],
            'id_token_signing_alg_values_supported': ['RS256'],
            'code_challenge_methods_supported': ['S256'],
            'authorization_response_iss_parameter_supported': True,
        }
        self.http = self.enterContext(patch(
            'utils.oauth.providers.oidc_provider.requests.request', side_effect=self._idp_http,
        ))
        self.directory = MagicMock()
        self.directory.__enter__.return_value = self.directory
        self.directory.resolve_identity.return_value = {'username': 'employee', 'stable_id': 'directory-object-id'}
        self.enterContext(patch.object(LDAPFactory, 'create_adapter', return_value=self.directory))
        self.userinfo = {'sub': 'oidc-employee', 'email': self.email, 'email_verified': True}

    def _idp_http(self, method, url, **kwargs):
        self.assertFalse(kwargs['allow_redirects'])
        backchannel = self.oidc_config.get('backchannel_origin')
        if backchannel:
            internal = urlsplit(url)
            self.assertEqual(f'{internal.scheme}://{internal.netloc}', backchannel)
            self.assertEqual(kwargs['headers']['Host'], urlsplit(self.issuer).netloc)
            self.assertEqual(kwargs['proxies'], {'https': '', 'all': ''})
            endpoints = (
                f'{self.issuer}/.well-known/openid-configuration',
                self.token_url, self.keys_url, self.userinfo_url,
            )
            for endpoint in endpoints:
                external = urlsplit(endpoint)
                if (internal.path, internal.query) == (external.path, external.query):
                    url = endpoint
                    break
        ca_file = self.oidc_config.get('ca_certs_file')
        if ca_file:
            self.assertEqual(kwargs['verify'], ca_file)
        else:
            self.assertNotIn('verify', kwargs)

        response = MagicMock(status_code=200)
        if (method, url) == ('GET', f'{self.issuer}/.well-known/openid-configuration'):
            response.json.return_value = self.metadata
        elif (method, url) == ('GET', self.keys_url):
            response.json.return_value = {'keys': [self.jwk]}
        elif (method, url) == ('GET', self.userinfo_url):
            self.assertEqual(kwargs['headers']['Authorization'], 'Bearer offline-access-token')
            response.json.return_value = self.userinfo
        elif (method, url) == ('POST', self.token_url):
            data = kwargs['data']
            self.assertEqual(kwargs['auth'], (self.client_id, self.client_secret))
            self.assertEqual(data['grant_type'], 'authorization_code')
            self.assertEqual(data['redirect_uri'], self.auth_params['redirect_uri'][0])
            digest = urlsafe_b64encode(sha256(data['code_verifier'].encode()).digest()).rstrip(b'=').decode()
            self.assertEqual(digest, self.auth_params['code_challenge'][0])
            response.json.return_value = {
                'id_token': self.id_token, 'access_token': 'offline-access-token', 'token_type': 'Bearer',
            }
        else:
            self.fail(f'Unexpected OIDC request {method} {url}')
        return response

    def _start(self, browser, destination='resetPassword'):
        response = browser.get(reverse('auth'), {'provider': 'oidc', 'next': destination})
        self.assertEqual(response.status_code, 200, response.headers.get('Location'))
        oauth_config = response.context['oauth_config']
        self.authorization_url = oauth_config['authorization_url']
        self.auth_params = parse_qs(urlsplit(self.authorization_url).query)
        callback = urlsplit(oauth_config['redirect_url'])
        self.assertEqual(self.auth_params['response_type'], ['code'])
        self.assertEqual(self.auth_params['code_challenge_method'], ['S256'])
        self.assertNotIn('code_verifier', self.auth_params)
        self.assertNotContains(response, self.client_secret)
        self.callback_path = callback.path
        self.callback_query = {
            **{key: values[0] for key, values in parse_qs(callback.query).items()},
            'state': oauth_config['state'],
            'iss': self.issuer,
        }
        self.assertEqual(self.callback_query['entry'], 'default.oidc')

    def _token(self, *, changes=None, key=None, omitted=()):
        now = int(time.time())
        claims = {
            'iss': self.issuer, 'aud': self.client_id, 'iat': now, 'exp': now + 120,
            'sub': 'oidc-employee', 'nonce': self.auth_params['nonce'][0],
            'email': self.email, 'email_verified': True, 'tenant': 'workforce',
        }
        claims.update(changes or {})
        for name in omitted:
            del claims[name]
        self.id_token = jwt.encode(claims, key or self.signing_key, algorithm='RS256', headers={'kid': self.kid})

    def _callback(self, browser, code, **overrides):
        return browser.get(self.callback_path, {**self.callback_query, 'code': code, **overrides})

    def test_signed_oidc_login_issues_realm_bound_local_credential(self):
        self._start(self.client, destination='serviceCenter')
        self._token()
        response = self._callback(self.client, 'offline-code')
        self.assertRedirects(response, reverse('serviceCenter'), fetch_redirect_response=False)
        self.directory.resolve_identity.assert_called_once_with('employee', mail=self.email)
        grant = SessionManager.get_authorization(response.wsgi_request)
        self.assertEqual((grant['realm'], grant['provider'], grant['stable_id']), ('default', 'oidc', 'directory-object-id'))
        self.assertNotEqual(grant['code'], 'offline-code')
        self.assertNotIn('offline-code', str(self.client.session.items()))
        self.assertNotIn(self.id_token, str(self.client.session.items()))
        self.assertNotIn('code_verifier', str(self.client.session.items()))

    def test_console_trust_recorded_only_after_verified_oidc_callback(self):
        self.oidc_config['console_login'] = True
        self._start(self.client, destination='serviceCenter')
        self._token()
        response = self._callback(self.client, 'synthetic-code')
        self.assertRedirects(response, reverse('serviceCenter'), fetch_redirect_response=False)
        grant = SessionManager.get_authorization(response.wsgi_request)
        self.assertEqual(grant['oidc_console']['application']['issuer'], self.issuer)
        self.assertNotIn(self.client_secret, str(grant))

    def test_invalid_signature_and_claims_fail_before_directory_lookup(self):
        cases = {
            'signature': ({}, self.other_key),
            'issuer': ({'iss': 'https://other.example.invalid'}, None),
            'audience': ({'aud': 'a-different-client'}, None),
            'additional-audience': ({'aud': [self.client_id, 'a-different-client'], 'azp': self.client_id}, None),
            'authorized-party': ({'azp': 'a-different-client'}, None),
            'nonce': ({'nonce': 'another-nonce'}, None),
            'expired': ({'exp': 1}, None),
            'verified-email': ({'email_verified': 'true'}, None),
            'email-domain': ({'email': 'employee@another.example.invalid'}, None),
            'tenant': ({'tenant': 'another-tenant'}, None),
        }
        for name, (changes, key) in cases.items():
            with self.subTest(name=name):
                browser = Client()
                self._start(browser)
                self._token(changes=changes, key=key)
                result = self._callback(browser, f'offline-code-{name}')
                self.assertRedirects(result, '/messages?result=OAUTH_FAILED', fetch_redirect_response=False)
                self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, browser.session)
        self.directory.resolve_identity.assert_not_called()

    def test_response_issuer_must_match_before_code_exchange(self):
        self._start(self.client)
        response = self._callback(self.client, 'offline-code', iss='https://other.example.invalid')
        self.assertRedirects(response, '/messages?result=OAUTH_FAILED', fetch_redirect_response=False)
        self.http.assert_called_once()
        self.directory.resolve_identity.assert_not_called()

    def test_userinfo_email_requires_the_same_signed_subject(self):
        for subject in ('another-employee', 'oidc-employee'):
            with self.subTest(subject=subject):
                browser = Client()
                self._start(browser)
                self._token(omitted=('email', 'email_verified'))
                self.userinfo['sub'] = subject
                response = self._callback(browser, f'offline-code-{subject}')
                if subject == 'oidc-employee':
                    self.assertRedirects(response, reverse('resetPassword'), fetch_redirect_response=False)
                else:
                    self.assertRedirects(response, '/messages?result=OAUTH_FAILED', fetch_redirect_response=False)
                    self.directory.resolve_identity.assert_not_called()
        self.directory.resolve_identity.assert_called_once_with('employee', mail=self.email)

    def test_discovery_issuer_mismatch_stops_before_browser_redirect(self):
        self.metadata['issuer'] = 'https://other.example.invalid'
        response = self.client.get(reverse('auth'), {'provider': 'oidc'})
        self.assertRedirects(response, '/messages?result=OAUTH_ERROR', fetch_redirect_response=False)
        self.http.assert_called_once()

    def test_backchannel_preserves_public_identity_and_backend_paths(self):
        internal = 'https://sspp-proxy:8443'
        self.token_url = 'https://identity.example.invalid:443/token;variant=employee?hint=a%2Fb&hint=b+c'
        self.metadata['token_endpoint'] = self.token_url
        self.oidc_config.update(backchannel_origin=internal, ca_certs_file=default_ca_bundle())
        build_runtime_settings(get_config(), {'APP_ENV': 'dev'})

        self._start(self.client)
        self._token(omitted=('email', 'email_verified'))
        response = self._callback(self.client, 'offline-backchannel-code')
        self.assertRedirects(response, reverse('resetPassword'), fetch_redirect_response=False)
        self.assertEqual(urlsplit(self.authorization_url).netloc, urlsplit(self.auth_url).netloc)
        self.assertTrue(self.auth_params['redirect_uri'][0].startswith('http://testserver/'))
        self.directory.resolve_identity.assert_called_once_with('employee', mail=self.email)

        self.assertEqual([call.args[1] for call in self.http.call_args_list], [
            f'{internal}/realm/workforce/.well-known/openid-configuration',
            f'{internal}/token;variant=employee?hint=a%2Fb&hint=b+c',
            f'{internal}/keys',
            f'{internal}/userinfo',
        ])

    def test_backchannel_rejects_cross_origin_discovery_endpoints(self):
        self.oidc_config['backchannel_origin'] = 'https://sspp-proxy:8443'
        for field, endpoint in (
            ('token_endpoint', 'https://other.example.invalid/token'),
            ('jwks_uri', 'https://identity.example.invalid:8443/keys'),
            ('userinfo_endpoint', 'https://other.example.invalid/userinfo'),
        ):
            with self.subTest(field=field), patch.dict(self.metadata, {field: endpoint}):
                self.http.reset_mock()
                response = self.client.get(reverse('auth'), {'provider': 'oidc'})
                self.assertRedirects(response, '/messages?result=OAUTH_ERROR', fetch_redirect_response=False)
                self.http.assert_called_once()
        self.directory.resolve_identity.assert_not_called()

    def test_backchannel_does_not_follow_redirects(self):
        self.oidc_config['backchannel_origin'] = 'https://sspp-proxy:8443'
        self.http.side_effect = None
        self.http.return_value = MagicMock(status_code=302)
        response = self.client.get(reverse('auth'), {'provider': 'oidc'})
        self.assertRedirects(response, '/messages?result=OAUTH_ERROR', fetch_redirect_response=False)
        self.http.assert_called_once()
        self.assertFalse(self.http.call_args.kwargs['allow_redirects'])

    def test_startup_rejects_invalid_backchannel_origins(self):
        for origin in (
            'http://sspp-proxy:8080', 'https://name:secret@sspp-proxy',
            'https://sspp-proxy/oidc', 'https://sspp-proxy?', 'https://sspp-proxy#',
            'https://sspp-proxy:0', 'https://sspp-proxy:65536',
        ):
            with self.subTest(origin=origin):
                self.oidc_config['backchannel_origin'] = origin
                with self.assertRaises(ConfigurationError) as caught:
                    build_runtime_settings(get_config(), {'APP_ENV': 'dev'})
                self.assertEqual(caught.exception.field, 'oauth_providers.oidc.backchannel_origin')

    def test_startup_rejects_missing_or_invalid_ca_certificate_in_realm(self):
        config = get_config()
        with TemporaryDirectory() as directory, patch.dict(config._config, {
            'realms': {
                'office': {
                    'ldap': config.get_dict('ldap'),
                    'providers': ['oidc'],
                    'oauth_providers': {'oidc': self.oidc_config},
                },
            },
        }):
            broken_ca = Path(directory) / 'invalid.pem'
            broken_ca.write_text('not a certificate', encoding='ascii')
            for path in (Path(directory) / 'missing.pem', broken_ca):
                with self.subTest(path=path.name):
                    self.oidc_config['ca_certs_file'] = str(path)
                    with self.assertRaises(ConfigurationError) as caught:
                        build_runtime_settings(config, {'APP_ENV': 'dev'})
                    self.assertEqual(caught.exception.field, 'realms.office.oauth_providers.oidc.ca_certs_file')
