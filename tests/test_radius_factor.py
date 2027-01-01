import json
import socket
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from io import StringIO
from time import time
from unittest.mock import AsyncMock, MagicMock, patch

from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import Client, RequestFactory, SimpleTestCase
from django.urls import reverse
from pyrad.dictionary import Dictionary
from pyrad.packet import AccessAccept, AccessChallenge, AccessReject, AccessRequest, AuthPacket

from apps.password_manager import api, factors, views
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.realms import use_realm
from utils.ldap.factory import LDAPFactory
from utils.mfa_otp import verify_external_otp
from utils.radius_otp import _ATTRIBUTES, validate_radius_config, verify_radius_otp


_SECRET = 'offline-shared-secret-for-radius-tests-only'
_OTP = '612031'


def _radius_config(**overrides):
    return {'enabled': True, 'host': '127.0.0.1', 'secret': _SECRET, 'timeout_seconds': 1, **overrides}


class RadiusProtocolTests(SimpleTestCase):
    def test_startup_rejects_invalid_or_unprotected_configuration(self):
        config = ConfigManager()
        config._config = get_config().to_dict()
        for field, value in (
            ('host', 'radius.example.invalid'), ('host', '1.1.1.1'), ('host', '169.254.1.1'),
            ('secret', ''), ('port', 65536), ('timeout_seconds', 60), ('enabled', 'true'),
            ('nas_identifier', 'invalid identifier'),
        ):
            with self.subTest(field=field, value=value):
                config._config['mfa'] = {'radius': _radius_config(**{field: value})}
                with self.assertRaises(ConfigurationError) as error:
                    build_runtime_settings(config, {'APP_ENV': 'dev'})
                self.assertEqual(error.exception.field, f'mfa.radius.{field}')
        config._config['mfa'] = {'radius': {'enabled': False}}
        self.assertIsNone(validate_radius_config(config))

    def test_library_accepts_only_an_authenticated_access_accept(self):
        for code, authenticated, expected in (
            (AccessAccept, True, True), (AccessReject, True, False),
            (AccessChallenge, True, False), (AccessAccept, False, None),
        ):
            with self.subTest(code=code, authenticated=authenticated), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
                peer.bind(('127.0.0.1', 0))
                peer.settimeout(3)
                config = ConfigManager()
                config._config = {
                    'mfa': {'radius': _radius_config(port=peer.getsockname()[1])}, 'realms': {'staff': {}},
                }

                def server():
                    data, address = peer.recvfrom(4096)
                    request = AuthPacket(packet=data, secret=_SECRET.encode(), dict=Dictionary(StringIO(_ATTRIBUTES)))
                    reply = request.CreateReply(message_authenticator=authenticated)
                    reply.code = code
                    peer.sendto(reply.ReplyPacket(), address)
                    return request

                with ThreadPoolExecutor(max_workers=1) as executor:
                    exchange = executor.submit(server)
                    if expected is None:
                        with self.assertRaises(TimeoutError):
                            verify_radius_otp(config, 'staff', 'alice', _OTP)
                    else:
                        self.assertIs(verify_radius_otp(config, 'staff', 'alice', _OTP), expected)
                    request = exchange.result(timeout=3)
                    self.assertEqual(request.code, AccessRequest)
                    self.assertTrue(request.verify_message_authenticator())
                    self.assertEqual(request['User-Name'], ['alice@staff'])
                    self.assertEqual(request['NAS-Identifier'], ['sspp'])
                    self.assertEqual(request.PwDecrypt(request['User-Password'][0]), _OTP)


class RadiusFactorTests(SimpleTestCase):
    username = 'fixture-employee'
    stable_id = 'f6992848-a5e5-4429-99c0-106b260bd01b'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.factory = RequestFactory()
        config = get_config()
        self.mfa = {'radius': _radius_config()}
        self.enterContext(patch.object(config, '_config', {
            **config.to_dict(), 'mfa': self.mfa,
            'realms': {
                name: {
                    'label': name, 'ldap': deepcopy(config.get_dict('ldap')),
                    'providers': ['wework'], 'directory_login': True,
                    'oauth_providers': deepcopy(config.get_dict('oauth_providers')),
                }
                for name in ('staff', 'branch')
            },
            'recovery': {'reset': [['recovery_code']]},
        }))
        self.enterContext(use_realm('staff'))
        self.adapter = MagicMock()
        self.adapter.__enter__.return_value = self.adapter
        self.adapter.resolve_identity.return_value = {
            'username': self.username, 'stable_id': self.stable_id, 'dn': f'uid={self.username},dc=example,dc=invalid',
        }
        self.enterContext(patch.object(LDAPFactory, 'create_adapter', return_value=self.adapter))
        self.verify = self.enterContext(patch.object(factors, 'verify_radius_otp', return_value=True))
        self.session = self.new_session()

    def new_session(self, provider='wework'):
        request = self.factory.get('/')
        request.session = SessionStore()
        if provider == 'directory':
            SessionManager.bind_directory_identity(request, self.username, self.stable_id)
        elif provider == 'recovery':
            SessionManager.bind_recovery_identity(request, self.username, self.stable_id, 'reset', ['recovery_code'])
        else:
            SessionManager.bind_oauth_identity(request, self.username, self.stable_id, 'fixture-oauth', {}, provider=provider)
        request.session.save()
        return request.session

    def request(self, path='/', session=None, **fields):
        session = self.session if session is None else session
        grant = session.get(SessionManager.OAUTH_AUTH_SESSION_KEY, {})
        request = self.factory.post(path, {'username': self.username, 'code': grant.get('code', ''), **fields})
        request.session = session
        return request

    def factor(self, session=None, **fields):
        response = factors.radius_verify(self.request(session=session, **{'radius_code': _OTP, **fields}))
        self.assertIn('no-store', response.headers['Cache-Control'])
        return json.loads(response.content)

    def test_oauth_reset_and_unlock_require_proof_and_other_factors_remain_required(self):
        for operation in (api.api_reset_password, api.api_unlock_account):
            denied = json.loads(operation(self.request()).content)
            self.assertEqual(denied['error_code'], 'FACTORS_NOT_VERIFIED')
            self.assertEqual(denied['data']['required_factors'], ['radius'])
        self.adapter.reset_password.assert_not_called()
        self.adapter.unlock_account.assert_not_called()

        self.assertTrue(self.factor()['success'])
        self.verify.assert_called_once_with(get_config(), 'staff', self.username, _OTP)
        self.adapter.authenticate.assert_not_called()
        self.assertTrue(factors.check_factors(self.request(), self.username))
        self.assertTrue(self.factor()['success'])
        self.assertEqual(self.verify.call_count, 1)
        self.assertFalse(factors.check_factors(self.request(session=self.new_session()), self.username))
        with use_realm('branch'):
            self.assertFalse(factors.check_factors(self.request(), self.username))

        self.mfa['email'] = {'enabled': True}
        self.assertFalse(factors.check_factors(self.request(), self.username))
        self.assertEqual(factors.verified_factors(self.request(), self.username), ['radius'])

    def test_active_radius_proof_allows_the_authorized_operation(self):
        self.adapter.reset_password.return_value = (True, '')
        self.adapter.unlock_account.return_value = (True, '')
        password = 'Fixture!Changed42'
        self.assertTrue(self.factor()['success'])
        reset = api.api_reset_password(self.request(new_password=password, confirm_password=password))
        self.assertTrue(json.loads(reset.content)['success'])
        self.adapter.reset_password.assert_called_once_with(self.username, password)

        session = self.new_session()
        self.assertTrue(self.factor(session)['success'])
        unlock = api.api_unlock_account(self.request(session=session))
        self.assertTrue(json.loads(unlock.content)['success'])
        self.assertEqual(self.adapter.unlock_account.call_args.args, (self.username,))
        self.assertFalse(factors.check_factors(self.request(session=session), self.username))

    def test_factor_dispatches_to_the_packaged_radius_backend_by_default(self):
        self.verify.side_effect = verify_external_otp
        with patch('plugins.mfa.radius.provider._exchange', new_callable=AsyncMock, return_value=True) as transport:
            self.assertTrue(self.factor()['success'])
            self.assertTrue(factors.check_factors(self.request(), self.username))
        transport.assert_awaited_once()
        _, identity, otp = transport.await_args.args
        self.assertEqual((identity, otp), (f'{self.username}@staff', _OTP))

    def test_recovery_and_password_login_cannot_call_the_radius_endpoint(self):
        recovery = self.new_session('recovery')
        for session in (SessionStore(), self.new_session('directory'), recovery):
            self.assertEqual(self.factor(session)['error_code'], 'AUTH_EXPIRED')
        self.assertEqual(self.factor(username='another-employee')['error_code'], 'AUTH_EXPIRED')
        self.assertEqual(self.factor(code='different-grant')['error_code'], 'AUTH_EXPIRED')
        for request_session, expected in ((self.session, True), (recovery, False)):
            request = self.factory.get('/resetPassword')
            request.session = request_session
            page = views.reset_password(request)
            self.assertEqual(page.status_code, 200)
            self.assertEqual(b'data-factor="radius"' in page.content, expected)
        self.verify.assert_not_called()

    def test_rate_limit_invalid_input_and_backend_failure_produce_no_proof(self):
        self.assertEqual(self.factor(radius_code=['123456', _OTP])['error_code'], 'RADIUS_CODE_INVALID')
        self.assertEqual(self.factor(radius_code='１23456')['error_code'], 'RADIUS_CODE_INVALID')
        self.verify.assert_not_called()
        self.verify.side_effect = TimeoutError('sensitive reply')
        unavailable = self.factor()
        self.assertEqual(unavailable['error_code'], 'RADIUS_UNAVAILABLE')
        self.assertNotIn('sensitive reply', str(unavailable))
        self.verify.side_effect = None
        self.verify.return_value = False
        for _ in range(4):
            self.assertEqual(self.factor()['error_code'], 'RADIUS_REJECTED')
        self.verify.return_value = True
        self.assertEqual(self.factor(self.new_session())['error_code'], 'RADIUS_RATE_LIMITED')
        self.assertEqual(self.verify.call_count, 5)
        self.assertFalse(factors.check_factors(self.request(), self.username))

    def test_expired_grant_after_service_accept_cannot_create_proof(self):
        expiry = self.session[SessionManager.OAUTH_AUTH_SESSION_KEY]['expires_at']
        with patch.object(factors, 'time', side_effect=[time(), expiry + 1]):
            self.assertEqual(self.factor()['error_code'], 'AUTH_EXPIRED')
        self.assertFalse(factors.check_factors(self.request(), self.username))

    def test_endpoint_remains_post_only_and_csrf_protected(self):
        client = Client(enforce_csrf_checks=True)
        url = reverse('factor_radius_verify')
        self.assertEqual(client.get(url).status_code, 405)
        self.assertEqual(client.post(url, {'radius_code': _OTP}).status_code, 403)
        self.verify.assert_not_called()
