import json
import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from apps.password_manager.response_handler import SessionManager
from tests import test_directory as directory
from utils.config import get_config
from utils.ldap.factory import LDAPFactory
from utils.ldap.openldap_adapter import OpenLDAPAdapter


ORIGIN = 'https://testserver'


@override_settings(PUBLIC_ORIGIN=ORIGIN, CONTROL_ENABLED=False)
class _WorkplaceSignInTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.signing_key.public_key()))
        cls.jwk.update(kid='workplace-fixture', use='sig')

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected network request')))
        self.config = get_config()
        self.oauth = self.config.get_dict('oauth')
        self.enterContext(patch.dict(self.oauth, {'home_url': ORIGIN}))
        self.directory_factory = self.enterContext(patch.object(
            LDAPFactory, 'create_adapter', side_effect=AssertionError('Unexpected directory connection'),
        ))

    def _configure_provider(self, name, values):
        self.provider = name
        self.enterContext(patch.dict(self.config.get_dict('auth'), {'providers': [name]}))
        self.enterContext(patch.dict(self.config.get_dict('oauth_providers'), {name: values}))

    def _mock_directory(self, *entries):
        conn = directory.DirectoryTests.make_connection()
        conn.entries = list(entries)

        def create_adapter():
            adapter = OpenLDAPAdapter(config={
                'ldap.host': 'directory.invalid', 'ldap.domain': 'example.invalid', 'ldap.base_dn': directory.BASE_DN,
                'ldap.login_user': 'fixture-bind', 'ldap.login_password': 'fixture-directory-secret',
            })
            adapter.conn = conn
            return adapter

        self.directory_factory.side_effect = create_adapter
        return conn

    def _start(self, browser):
        response = browser.get(reverse('auth'), {'provider': self.provider, 'next': 'serviceCenter'}, secure=True)
        self.assertEqual(response.status_code, 200, response.headers.get('Location'))
        oauth = response.context['oauth_config']
        self.assertNotContains(response, self.client_settings['client_secret'])
        entry = f'default.{self.provider}'
        self.assertEqual(oauth['redirect_url'], f'{ORIGIN}/resetPassword?entry={entry}')
        authorize = urlsplit(oauth['authorization_url'])
        self.assertEqual(authorize._replace(query='').geturl(), self.metadata['authorization_endpoint'])
        self.authorize = parse_qs(authorize.query)
        self.callback = {'entry': entry, 'state': oauth['state']}

    def _finish(self, browser, code, *, claims=None, signing_key=None, callback=None):
        now = int(time.time())
        self.id_token = jwt.encode({
            'iss': self.metadata['issuer'], 'aud': self.client_settings['client_id'],
            'sub': self.subject, 'iat': now, 'exp': now + 120, 'nonce': self.authorize['nonce'][0],
            'email': 'Alice@example.invalid', 'email_verified': True, 'name': 'Alice',
            **self.identity_claims, **(claims or {}),
        }, signing_key or self.signing_key, algorithm='RS256', headers={'kid': self.jwk['kid']})
        values = {**self.callback, 'code': code, **(callback or {})}
        return browser.get(reverse('resetPassword'), {key: value for key, value in values.items() if value is not None},
                           secure=True)

    def _assert_rejected(self, response, reason='OAUTH_FAILED'):
        self.assertRedirects(response, f'/messages?result={reason}', fetch_redirect_response=False)
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, response.wsgi_request.session)
