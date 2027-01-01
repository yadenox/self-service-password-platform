import json
import time
from base64 import urlsafe_b64encode
from hashlib import sha256
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.test import Client, SimpleTestCase, override_settings
from django.urls import reverse

from apps.password_manager.response_handler import SessionManager
from tests import test_directory as directory
from utils.config import get_config
from utils.ldap.factory import LDAPFactory
from utils.ldap.openldap_adapter import OpenLDAPAdapter


@override_settings(PUBLIC_ORIGIN='https://testserver')
class OIDCInteroperabilityTests(SimpleTestCase):
    """Exercise provider-specific claim shapes through the employee callback without network access."""

    client_id = 'fixture-client'
    client_secret = 'fixture-secret'
    email = 'alice@staff.example.invalid'
    subject = 'fixture-subject'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.signing_key.public_key()))
        cls.jwk.update(kid='fixture-key', use='sig', alg='RS256')

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = get_config()
        self.enterContext(patch.dict(config.get_dict('auth'), {'providers': ['oidc']}))
        self.workflow = self.enterContext(patch.object(LDAPFactory, 'create_adapter'))
        self.workflow.side_effect = AssertionError('Unexpected directory lookup')
        self.http = self.enterContext(patch(
            'utils.oauth.providers.oidc_provider.requests.request', side_effect=self._respond,
        ))

    def _provider(self, issuer, authorize, token, jwks, userinfo, *, post=False, tenant=None, callback_issuer=False):
        method = 'client_secret_post' if post else 'client_secret_basic'
        config = {
            'issuer': issuer, 'client_id': self.client_id, 'client_secret': self.client_secret,
            'allowed_email_domains': ['staff.example.invalid'], 'token_endpoint_auth_method': method,
        }
        if tenant:
            config.update(tenant_claim=tenant[0], tenant_value=tenant[1])
        self.enterContext(patch.dict(get_config().get_dict('oauth_providers'), {'oidc': config}))
        self.metadata = {
            'issuer': issuer, 'authorization_endpoint': authorize, 'token_endpoint': token,
            'jwks_uri': jwks, 'userinfo_endpoint': userinfo, 'response_types_supported': ['code'],
            'id_token_signing_alg_values_supported': ['RS256'], 'code_challenge_methods_supported': ['S256'],
            'token_endpoint_auth_methods_supported': [method],
            'authorization_response_iss_parameter_supported': callback_issuer,
        }
        self.discovery_url = f'{issuer}/.well-known/openid-configuration'

    def _respond(self, method, url, **kwargs):
        if (method, url) == ('GET', self.discovery_url):
            payload = self.metadata
        elif (method, url) == ('GET', self.metadata['jwks_uri']):
            payload = {'keys': [self.jwk]}
        elif (method, url) == ('GET', self.metadata['userinfo_endpoint']):
            self.assertEqual(kwargs['headers']['Authorization'], 'Bearer fixture-access-token')
            payload = self.userinfo
        elif (method, url) == ('POST', self.metadata['token_endpoint']):
            payload = {'id_token': self.id_token, 'access_token': 'fixture-access-token', 'token_type': 'Bearer'}
        else:
            self.fail(f'Unexpected identity-provider request {method} {url}')
        return Mock(status_code=200, **{'json.return_value': payload})

    def _directory(self, mail):
        connection = directory.DirectoryTests.make_connection()
        connection.entries = [directory.DirectoryTests.openldap_entry(mail=[mail])]

        def connect():
            adapter = OpenLDAPAdapter(config={
                'ldap.host': 'directory.invalid', 'ldap.domain': 'example.invalid',
                'ldap.base_dn': directory.BASE_DN, 'ldap.login_user': 'fixture-bind',
                'ldap.login_password': 'fixture-directory-secret',
            })
            adapter.conn = connection
            return adapter

        self.workflow.side_effect = connect
        return connection

    def _complete(self, code, claims, *, userinfo=None, callback=None):
        self.http.reset_mock()
        self.workflow.reset_mock()
        browser = Client()
        response = browser.get(reverse('auth'), {'provider': 'oidc', 'next': 'serviceCenter'}, secure=True)
        self.assertEqual(response.status_code, 200, response.headers.get('Location'))
        oauth = response.context['oauth_config']
        authorization = urlsplit(oauth['authorization_url'])
        self.authorization = parse_qs(authorization.query)
        now = int(time.time())
        self.id_token = jwt.encode({
            'iss': self.metadata['issuer'], 'sub': self.subject, 'aud': self.client_id,
            'iat': now, 'exp': now + 120, 'nonce': self.authorization['nonce'][0], **claims,
        }, self.signing_key, algorithm='RS256', headers={'kid': self.jwk['kid']})
        self.userinfo = userinfo or {}
        url = urlsplit(oauth['redirect_url'])
        query = urlencode({'state': oauth['state'], 'code': code, **(callback or {})})
        return browser.get(f'{url.path}?{url.query}&{query}', secure=True)

    def _assert_rejected(self, response, error='OAUTH_FAILED'):
        self.assertRedirects(response, f'/messages?result={error}', fetch_redirect_response=False)
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, response.wsgi_request.session)

    def _assert_directory_login(self, response):
        self.assertRedirects(response, reverse('serviceCenter'), fetch_redirect_response=False)
        grant = SessionManager.get_authorization(response.wsgi_request)
        self.assertEqual((grant['provider'], grant['username'], grant['stable_id']), (
            'oidc', 'Alice', str(directory.STABLE_ID),
        ))

    def test_entra_post_exchange_rejects_email_without_standard_verification(self):
        tenant = '00000000-0000-4000-8000-000000000001'
        base = f'https://login.microsoftonline.com/{tenant}'
        self._provider(
            f'{base}/v2.0', f'{base}/oauth2/v2.0/authorize', f'{base}/oauth2/v2.0/token',
            f'{base}/discovery/v2.0/keys', 'https://graph.microsoft.com/oidc/userinfo',
            post=True, tenant=('tid', tenant),
        )
        response = self._complete('entra-code', {
            'tid': tenant, 'email': self.email, 'preferred_username': self.email, 'xms_edov': True,
        }, userinfo={'sub': self.subject, 'email': self.email})
        self._assert_rejected(response)
        self.workflow.assert_not_called()
        self.assertEqual(self.authorization['scope'], ['openid email'])
        self.assertEqual(self.authorization['response_mode'], ['query'])
        self.assertEqual(self.authorization['redirect_uri'], ['https://testserver/resetPassword?entry=default.oidc'])
        self.assertEqual([call.args for call in self.http.call_args_list], [
            ('GET', self.discovery_url), ('POST', self.metadata['token_endpoint']),
            ('GET', self.metadata['jwks_uri']), ('GET', self.metadata['userinfo_endpoint']),
        ])
        exchange = self.http.call_args_list[1].kwargs
        self.assertNotIn('auth', exchange)
        self.assertEqual(exchange['data']['client_id'], self.client_id)
        self.assertEqual(exchange['data']['client_secret'], self.client_secret)
        self.assertEqual(exchange['data']['redirect_uri'], self.authorization['redirect_uri'][0])
        challenge = urlsafe_b64encode(sha256(exchange['data']['code_verifier'].encode()).digest()).rstrip(b'=')
        self.assertEqual(self.authorization['code_challenge_method'], ['S256'])
        self.assertEqual(self.authorization['code_challenge'], [challenge.decode()])

    def test_google_hosted_domain_and_directory_mail_are_both_required(self):
        hosted_domain = 'workspace.example.invalid'
        self._provider(
            'https://accounts.google.com', 'https://accounts.google.com/o/oauth2/v2/auth',
            'https://oauth2.googleapis.com/token', 'https://www.googleapis.com/oauth2/v3/certs',
            'https://openidconnect.googleapis.com/v1/userinfo', tenant=('hd', hosted_domain),
        )
        claims = {'email': self.email, 'email_verified': True, 'azp': self.client_id}
        self._assert_rejected(self._complete('google-no-hosted-domain', claims))
        self.workflow.assert_not_called()

        claims['hd'] = hosted_domain
        connection = self._directory('alice@another.example.invalid')
        self._assert_rejected(self._complete('google-mail-mismatch', claims), 'ACCOUNT_NOT_FOUND')
        connection.search.assert_called_once()

        connection = self._directory(self.email.upper())
        self._assert_directory_login(self._complete('google-mail-match', claims))
        connection.search.assert_called_once()
        self.assertIn('(uid=alice)', connection.search.call_args.args[1])
        self.assertIn('mail', connection.search.call_args.kwargs['attributes'])
        self.assertNotIn(('GET', self.metadata['userinfo_endpoint']), [call.args for call in self.http.call_args_list])

    def test_okta_userinfo_must_agree_with_email_already_in_id_token(self):
        issuer = 'https://workforce.okta.example.invalid/oauth2/employees'
        endpoints = f'{issuer}/v1'
        self._provider(
            issuer, f'{endpoints}/authorize', f'{endpoints}/token', f'{endpoints}/keys', f'{endpoints}/userinfo',
        )
        claims = {'email': self.email}
        userinfo = {'sub': self.subject, 'email_verified': True}
        self._assert_rejected(self._complete(
            'okta-conflicting-email', claims, userinfo={**userinfo, 'email': 'bob@staff.example.invalid'},
        ))
        self.workflow.assert_not_called()

        self._directory(self.email)
        self._assert_directory_login(self._complete(
            'okta-verified-email', claims, userinfo={**userinfo, 'email': self.email},
        ))
        self.assertEqual(self.http.call_args.args, ('GET', self.metadata['userinfo_endpoint']))

    def test_keycloak_does_not_exchange_code_without_advertised_callback_issuer(self):
        issuer = 'https://identity.example.invalid/realms/employees'
        endpoints = f'{issuer}/protocol/openid-connect'
        self._provider(
            issuer, f'{endpoints}/auth', f'{endpoints}/token', f'{endpoints}/certs', f'{endpoints}/userinfo',
            callback_issuer=True,
        )
        claims = {'email': self.email, 'email_verified': True}
        self._assert_rejected(self._complete('keycloak-missing-issuer', claims))
        self.assertEqual([call.args for call in self.http.call_args_list], [('GET', self.discovery_url)])
        self.workflow.assert_not_called()

        self._directory(self.email)
        self._assert_directory_login(self._complete('keycloak-with-issuer', claims, callback={'iss': issuer}))
