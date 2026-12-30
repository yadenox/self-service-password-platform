from base64 import b64decode
from struct import unpack
from unittest.mock import patch

import pyotp
import segno
from cryptography.fernet import Fernet
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.ldap.factory import LDAPFactory


@override_settings(CONTROL_ENABLED=True)
class TotpQRCodeTests(TestCase):
    username = '员工.qr'
    password = 'offline-fixture-password'
    issuer = '密码服务测试'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = get_config()
        self.totp_config = {'enabled': True, 'fernet_key': Fernet.generate_key().decode(), 'issuer': self.issuer}
        self.enterContext(patch.dict(config._config, {
            'auth': {**config.get_dict('auth'), 'directory_login': True},
            'mfa': {'totp': self.totp_config},
        }))
        factory = self.enterContext(patch.object(LDAPFactory, 'create_adapter'))
        adapter = factory.return_value.__enter__.return_value
        adapter.resolve_identity.return_value = {
            'username': self.username, 'stable_id': '131c7941-6b11-4e04-9d9c-c39d0a6e536c',
        }
        adapter.authenticate.side_effect = lambda _, submitted: (submitted == self.password, '')
        response = self.client.post(reverse('login'), {'username': self.username, 'password': self.password})
        self.assertEqual(response.status_code, 302)
        self.grant = self.client.session[SessionManager.OAUTH_AUTH_SESSION_KEY]

    def start(self, password=None):
        return self.client.post(reverse('factor_totp_start'), {
            'username': self.grant['username'], 'code': self.grant['code'],
            'password': self.password if password is None else password,
        })

    def assert_png(self, data_url):
        prefix, png = data_url.split(',', 1)
        self.assertEqual(prefix, 'data:image/png;base64')
        raw = b64decode(png, validate=True)
        self.assertEqual(raw[:8], b'\x89PNG\r\n\x1a\n')
        width, height = unpack('>II', raw[16:24])
        self.assertEqual(width, height)
        self.assertGreater(width, 150)

    def test_start_generates_png_from_the_exact_provisioning_uri(self):
        with patch('apps.password_manager.factors.segno.make_qr', wraps=segno.make_qr) as encode:
            response = self.start()
        payload = response.json()
        self.assertTrue(payload['success'])
        data = payload['data']
        uri = data['provisioning_uri']
        encode.assert_called_once_with(uri)
        parsed = pyotp.parse_uri(uri)
        self.assertEqual(parsed.secret, data['secret'])
        self.assertEqual(parsed.issuer, self.issuer)
        self.assertEqual(parsed.name, f"{self.username}@{self.grant['realm']}")
        self.assert_png(data['qr_data_url'])
        self.assertIn('no-store', response['Cache-Control'])

        status = self.client.get(reverse('factor_totp_status'))
        for key in ('secret', 'provisioning_uri', 'qr_data_url'):
            self.assertNotIn(key, status.json()['data'])

    def test_unverified_password_does_not_get_a_qr_code(self):
        with patch('apps.password_manager.factors.segno.make_qr') as encode:
            response = self.start(password='incorrect')
        payload = response.json()
        self.assertEqual(payload['error_code'], 'TOTP_ENROLLMENT_AUTH_FAILED')
        self.assertNotIn('qr_data_url', payload.get('data') or {})
        self.assertNotIn('provisioning_uri', payload.get('data') or {})
        encode.assert_not_called()

    def test_oversized_uri_keeps_manual_enrollment_available(self):
        self.totp_config['issuer'] = 'A' * 4000
        payload = self.start().json()
        self.assertTrue(payload['success'])
        data = payload['data']
        self.assertIsNone(data['qr_data_url'])
        self.assertEqual(pyotp.parse_uri(data['provisioning_uri']).secret, data['secret'])
