from base64 import urlsafe_b64encode
from hashlib import sha256
from unittest.mock import Mock, patch

from django.test import Client
from django.urls import reverse

from apps.password_manager.response_handler import SessionManager
from tests import test_directory as directory
from tests.workplace_signin_fixtures import ORIGIN, _WorkplaceSignInTests
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.oauth import OAuthFactory


ISSUER = 'https://slack.com'
DISCOVERY = f'{ISSUER}/.well-known/openid-configuration'
AUTHORIZE = f'{ISSUER}/openid/connect/authorize'
TOKEN = f'{ISSUER}/api/openid.connect.token'
KEYS = f'{ISSUER}/openid/connect/keys'
WORKSPACE = 'T0123ABCD'
MEMBER = 'U0123ABCD'
ATTRIBUTE = 'ssppSlackIdentity'
BINDING = f'slack:{WORKSPACE}:{MEMBER}'
CLIENT_ID = '123456789.987654321'
CLIENT_SECRET = 'offline-slack-client-secret'


class SlackSignInTests(_WorkplaceSignInTests):
    def setUp(self):
        super().setUp()
        self.slack_config = {
            'workspace_id': WORKSPACE, 'client_id': CLIENT_ID, 'client_secret': CLIENT_SECRET,
            'directory_attribute': ATTRIBUTE,
        }
        self.client_settings = self.slack_config
        self.subject = MEMBER
        self.identity_claims = {'https://slack.com/team_id': WORKSPACE}
        self._configure_provider('slack', self.client_settings)
        self.metadata = {
            'issuer': ISSUER, 'authorization_endpoint': AUTHORIZE, 'token_endpoint': TOKEN, 'jwks_uri': KEYS,
            'userinfo_endpoint': f'{ISSUER}/api/openid.connect.userInfo',
            'scopes_supported': ['openid', 'profile', 'email'],
            'response_types_supported': ['code'], 'response_modes_supported': ['query'],
            'id_token_signing_alg_values_supported': ['RS256'],
            'token_endpoint_auth_methods_supported': ['client_secret_basic', 'client_secret_post'],
        }
        self.token_response = {'ok': True, 'token_type': 'Bearer', 'access_token': 'unused-fixture-token'}
        self.http = self.enterContext(patch(
            'utils.oauth.providers.oidc_provider.requests.request', side_effect=self._slack_response,
        ))

    def _slack_response(self, method, url, **kwargs):
        self.assertFalse(kwargs['allow_redirects'])
        if (method, url) == ('GET', DISCOVERY):
            payload = self.metadata
        elif (method, url) == ('POST', TOKEN):
            payload = {**self.token_response, 'id_token': self.id_token}
        elif (method, url) == ('GET', KEYS):
            payload = {'keys': [self.jwk]}
        else:
            self.fail(f'Unexpected Slack request {method} {url}')
        return Mock(status_code=200, **{'json.return_value': payload})

    def test_signed_workspace_and_subject_bind_directory_identity(self):
        conn = self._mock_directory(directory.DirectoryTests.openldap_entry(**{ATTRIBUTE: [BINDING]}))
        self._start(self.client)
        self.assertEqual(self.authorize['scope'], ['openid'])
        self.assertEqual(self.authorize['team'], [WORKSPACE])
        self.assertEqual(self.authorize['response_mode'], ['query'])
        self.assertEqual(self.authorize['code_challenge_method'], ['S256'])
        self.assertNotIn('code_verifier', self.authorize)
        response = self._finish(self.client, 'valid-code')
        self.assertRedirects(response, reverse('serviceCenter'), fetch_redirect_response=False)
        grant = SessionManager.get_authorization(response.wsgi_request)
        self.assertEqual((grant['realm'], grant['provider'], grant['username'], grant['stable_id']), (
            'default', 'slack', 'Alice', str(directory.STABLE_ID),
        ))
        self.assertNotIn('oidc_console', grant)
        first, second = conn.search.call_args_list
        self.assertEqual(first.args[1], f'({ATTRIBUTE}={BINDING})')
        self.assertIn('(uid=Alice)', second.args[1])
        self.assertNotIn('mail', second.kwargs['attributes'])
        discovery, token, keys = self.http.call_args_list
        self.assertEqual((discovery.args, token.args, keys.args), (('GET', DISCOVERY), ('POST', TOKEN), ('GET', KEYS)))
        self.assertEqual(token.kwargs['auth'], (CLIENT_ID, CLIENT_SECRET))
        form = token.kwargs['data']
        self.assertEqual(form['redirect_uri'], self.authorize['redirect_uri'][0])
        self.assertEqual(form['code'], 'valid-code')
        verifier_hash = urlsafe_b64encode(sha256(form['code_verifier'].encode('ascii')).digest()).rstrip(b'=').decode()
        self.assertEqual(self.authorize['code_challenge'], [verifier_hash])
        self.assertNotIn('unused-fixture-token', repr(self.client.session.items()))
        self.assertRedirects(self._finish(self.client, 'valid-code'), '/messages?result=INVALID_STATE',
                             fetch_redirect_response=False)

    def test_wrong_workspace_claim_subject_or_token_rejected_before_directory(self):
        for label, changes, key in (
            ('workspace', {'https://slack.com/team_id': 'T9999OTHER'}, self.signing_key),
            ('missing-workspace', {'https://slack.com/team_id': None}, self.signing_key),
            ('nonce', {'nonce': 'different-nonce'}, self.signing_key),
            ('issuer', {'iss': 'https://login.example.invalid'}, self.signing_key),
            ('audience', {'aud': 'different-client-id'}, self.signing_key),
            ('signature', {}, self.other_key),
            ('expired', {'iat': 1, 'exp': 2}, self.signing_key),
            ('email-sub', {'sub': 'Alice@example.invalid'}, self.signing_key),
        ):
            with self.subTest(label=label):
                browser = Client()
                self._start(browser)
                self._assert_rejected(self._finish(browser, label, claims=changes, signing_key=key))
        self.directory_factory.assert_not_called()

    def test_token_http_success_with_slack_error_does_not_authenticate(self):
        self.token_response.update(ok=False, error='invalid_grant')
        self._start(self.client)
        self._assert_rejected(self._finish(self.client, 'slack-error'))
        self.assertEqual([request.args for request in self.http.call_args_list], [('GET', DISCOVERY), ('POST', TOKEN)])
        self.directory_factory.assert_not_called()

    def test_callback_requires_entry_state_and_original_config(self):
        for label, changes in (
            ('missing-entry', {'entry': None}), ('wrong-entry', {'entry': 'default.entra'}),
            ('wrong-state', {'state': 'wrong-state'}), ('wrong-issuer', {'iss': 'https://wrong.invalid'}),
        ):
            with self.subTest(label=label):
                browser = Client()
                self._start(browser)
                self._assert_rejected(self._finish(browser, label, callback=changes),
                                      'OAUTH_FAILED' if label == 'wrong-issuer' else 'INVALID_STATE')
        self._start(self.client)
        with patch.dict(self.slack_config, directory_attribute='otherSlackIdentity'):
            self._assert_rejected(self._finish(self.client, 'changed-attribute'), 'INVALID_STATE')
        self.assertTrue(all(request.args == ('GET', DISCOVERY) for request in self.http.call_args_list))
        self.directory_factory.assert_not_called()

    def test_discovery_endpoint_or_explicit_pkce_downgrade_fails(self):
        for field, value in (
            ('authorization_endpoint', 'https://other.invalid/authorize'),
            ('token_endpoint', 'https://other.invalid/token'),
            ('jwks_uri', 'https://other.invalid/keys'),
            ('code_challenge_methods_supported', ['plain']),
        ):
            with self.subTest(field=field), patch.dict(self.metadata, {field: value}):
                response = Client().get(reverse('auth'), {'provider': 'slack'}, secure=True)
                self.assertRedirects(response, '/messages?result=OAUTH_ERROR', fetch_redirect_response=False)
        self.assertTrue(all(request.args == ('GET', DISCOVERY) for request in self.http.call_args_list))
        self.directory_factory.assert_not_called()

    def test_directory_lookup_requires_one_exact_single_value(self):
        for label, entries in (
            ('missing', ()),
            ('wrong-case', (directory.DirectoryTests.openldap_entry(**{ATTRIBUTE: [BINDING.lower()]}),)),
            ('multiple-values', (directory.DirectoryTests.openldap_entry(**{ATTRIBUTE: [BINDING, 'unrelated']}),)),
        ):
            with self.subTest(label=label):
                conn = self._mock_directory(*entries)
                browser = Client()
                self._start(browser)
                result = self._finish(browser, label)
                self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, result.wsgi_request.session)
                conn.search.assert_called_once()
                self.assertEqual(conn.search.call_args.args[1], f'({ATTRIBUTE}={BINDING})')

    def test_configuration_requires_https_valid_workspace_and_directory_attribute(self):
        config = get_config()
        login = OAuthFactory.login_for('slack')
        login.validate_config(config, 'slack')
        for key, value in (('workspace_id', 'example.slack.com'), ('directory_attribute', 'mail;lang-en')):
            with self.subTest(key=key), patch.dict(self.slack_config, {key: value}):
                with self.assertRaises(ConfigurationError) as error:
                    login.validate_config(config, 'slack')
                self.assertEqual(error.exception.field, f'oauth_providers.slack.{key}')
        with patch.dict(self.oauth, {'home_url': 'http://testserver'}):
            with self.assertRaises(ConfigurationError) as error:
                login.validate_config(config, 'slack')
        self.assertEqual(error.exception.field, 'oauth.home_url')
