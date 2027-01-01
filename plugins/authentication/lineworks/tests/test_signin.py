from unittest.mock import Mock, patch

from django.test import Client
from django.urls import reverse

from apps.password_manager.response_handler import SessionManager
from tests import test_directory as directory
from tests.workplace_signin_fixtures import ORIGIN, _WorkplaceSignInTests


class LineWorksSignInTests(_WorkplaceSignInTests):
    issuer = 'https://auth.worksmobile.com'
    tenant = '1234567'
    discovery = f'{issuer}/{tenant}/.well-known/openid-configuration'
    token_url = f'{issuer}/oauth2/v2.0/token'
    jwks_url = f'{issuer}/oauth2/v2.0/certs/{tenant}'
    attribute = 'ssppLineWorksIdentity'
    subject = '9012345678'
    identity_claims = {}
    external_id = f'lineworks:{tenant}:{subject}'

    def setUp(self):
        super().setUp()
        self.client_settings = {
            'tenant_id': self.tenant, 'client_id': 'lineworks-fixture-client',
            'client_secret': 'lineworks-fixture-secret', 'directory_attribute': self.attribute,
        }
        self._configure_provider('lineworks', self.client_settings)
        self.metadata = {
            'issuer': self.issuer, 'authorization_endpoint': f'{self.issuer}/oauth2/v2.0/authorize',
            'token_endpoint': self.token_url, 'jwks_uri': self.jwks_url,
            'userinfo_endpoint': f'{self.issuer}/oauth2/v2.0/userinfo',
            'scopes_supported': ['openid', 'email', 'profile'], 'response_types_supported': ['code', 'id_token'],
            'grant_types_supported': ['authorization_code', 'implicit', 'refresh_token'],
            'id_token_signing_alg_values_supported': ['RS256'],
            'token_endpoint_auth_methods_supported': ['client_secret_post'],
        }
        self.http = self.enterContext(patch(
            'utils.oauth.providers.oidc_provider.requests.request', side_effect=self._lineworks_response,
        ))

    def _lineworks_response(self, method, url, **kwargs):
        self.assertFalse(kwargs['allow_redirects'])
        if (method, url) == ('GET', self.discovery):
            payload = self.metadata
        elif (method, url) == ('POST', self.token_url):
            payload = {'id_token': self.id_token, 'access_token': 'ignore-lineworks-token'}
        elif (method, url) == ('GET', self.jwks_url):
            payload = {'keys': [self.jwk]}
        else:
            self.fail(f'Unexpected LINE WORKS request {method} {url}')
        return Mock(status_code=200, **{'json.return_value': payload})

    def test_code_only_uses_tenant_key_set_and_exact_directory_binding(self):
        conn = self._mock_directory(directory.DirectoryTests.openldap_entry(**{self.attribute: [self.external_id]}))
        self._start(self.client)
        self.assertEqual(self.authorize['scope'], ['openid'])
        self.assertEqual(self.authorize['response_type'], ['code'])
        self.assertNotIn('code_challenge', self.authorize)
        self.assertTrue(self.authorize['nonce'][0])
        response = self._finish(self.client, 'valid-lineworks-code')
        self.assertRedirects(response, reverse('serviceCenter'), fetch_redirect_response=False)
        grant = SessionManager.get_authorization(response.wsgi_request)
        self.assertEqual((grant['provider'], grant['stable_id']), ('lineworks', str(directory.STABLE_ID)))
        self.assertNotIn('oidc_console', grant)
        self.assertNotIn('ignore-lineworks-token', repr(self.client.session.items()))
        self.assertEqual(conn.search.call_args_list[0].args[1], f'({self.attribute}={self.external_id})')
        discovery, token, keys = self.http.call_args_list
        self.assertEqual((discovery.args, token.args, keys.args), (
            ('GET', self.discovery), ('POST', self.token_url), ('GET', self.jwks_url),
        ))
        self.assertEqual(token.kwargs['data'], {
            'grant_type': 'authorization_code', 'redirect_uri': self.authorize['redirect_uri'][0],
            'code': 'valid-lineworks-code', 'client_id': self.client_settings['client_id'],
            'client_secret': self.client_settings['client_secret'],
        })
        self.assertNotIn('auth', token.kwargs)

    def test_missing_nonce_wrong_nonce_or_untrusted_signing_key_fails(self):
        for label, claims, key in (
            ('missing-nonce', {'nonce': None}, self.signing_key),
            ('wrong-nonce', {'nonce': 'different-session-nonce'}, self.signing_key),
            ('wrong-client', {'aud': 'different-lineworks-client'}, self.signing_key),
            ('wrong-key', {}, self.other_key),
            ('email-sub', {'sub': 'Alice@example.invalid'}, self.signing_key),
        ):
            with self.subTest(label=label):
                browser = Client()
                self._start(browser)
                self._assert_rejected(self._finish(browser, label, claims=claims, signing_key=key))
        self.directory_factory.assert_not_called()

    def test_callback_requires_the_same_browser_and_a_code_from_token_endpoint(self):
        self._start(self.client)
        self._assert_rejected(self._finish(Client(), 'copied-callback'), 'INVALID_STATE')
        self._assert_rejected(self._finish(self.client, None, callback={'id_token': self.id_token}), 'INVALID_CODE')
        self.directory_factory.assert_not_called()
        self.assertEqual([request.args for request in self.http.call_args_list], [('GET', self.discovery)])

    def test_different_tenant_jwks_is_rejected_during_discovery(self):
        different_jwks = f'{self.issuer}/oauth2/v2.0/certs/999999'
        with patch.dict(self.metadata, jwks_uri=different_jwks):
            response = self.client.get(reverse('auth'), {'provider': 'lineworks'}, secure=True)
        self.assertRedirects(response, '/messages?result=OAUTH_ERROR', fetch_redirect_response=False)
        self.directory_factory.assert_not_called()
        self.assertEqual([request.args for request in self.http.call_args_list], [('GET', self.discovery)])
