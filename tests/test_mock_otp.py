import json
from time import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, override_settings

from apps.control import mock_inbox
from apps.password_manager import api, recovery_otp
from apps.password_manager.mock_scope import mock_identity_allowed
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.realms import use_realm
from utils.ldap.factory import LDAPFactory


@override_settings(MOCK_ENABLED=True)
class MockRecoveryOTPTests(SimpleTestCase):
    realm = 'isolated'
    other_realm = 'other'
    group = 'cn=Recovery Testers,ou=Groups,dc=example,dc=invalid'
    identity = {
        'realm': realm,
        'username': 'test.employee',
        'stable_id': 'offline-mock-object',
        'dn': 'cn=Test Employee,ou=Employees,dc=example,dc=invalid',
    }

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.factory = RequestFactory()
        self.request = self.request_with_session()
        self.mock = {
            'enabled': True,
            'scope': {'allowed_realms': [self.realm], 'allowed_groups': [self.group]},
            'email': {'enabled': True},
            'sms': {'enabled': True},
            'inbox': {'enabled': True, 'retention_minutes': 5},
        }
        config = get_config()
        self.enterContext(patch.object(config, '_config', {
            **config.to_dict(),
            'realms': {self.realm: {}, self.other_realm: {}},
            'recovery': {'reset': ['email'], 'unlock': ['sms'], 'directory': {'email_attribute': 'mail'}},
            'mock': self.mock,
        }))
        self.enterContext(use_realm(self.realm))
        self.adapter = MagicMock()
        self.adapter.__enter__.return_value = self.adapter
        self.adapter.resolve_identity.return_value = self.identity.copy()
        self.adapter.get_user_groups.return_value = (True, [self.group.upper()])
        self.adapter.get_unique_recovery_contact.return_value = 'private-fixture@example.invalid'
        self.create_adapter = self.enterContext(patch.object(LDAPFactory, 'create_adapter', return_value=self.adapter))
        self.send_real = self.enterContext(patch.object(recovery_otp, 'send_otp', return_value=True))
        self.read_contacts = self.enterContext(patch.object(
            recovery_otp, '_bound_contact', wraps=recovery_otp._bound_contact,
        ))
        self.tester = SimpleNamespace(is_authenticated=True)
        self.enterContext(patch(
            'apps.control.permissions.roles_for', return_value=(set(), {self.realm: {'tester'}}),
        ))
        self.challenge = {
            'method': 'email', 'identity': self.identity, 'challenge_id': 'test-challenge',
            'operation': 'reset', 'expires_at': time() + 300,
        }

    def request_with_session(self):
        request = self.factory.post('/', {'email': 'ignored@example.invalid', 'mobile': '13800138000'})
        request.session = SessionStore()
        request.session.create()
        return request

    def begin(self, *, request=None, **overrides):
        return recovery_otp.begin_recovery_otp(
            self.request if request is None else request,
            **{**self.challenge, **overrides},
        )

    def verify(self, code, *, request=None, **overrides):
        return recovery_otp.verify_recovery_otp(
            self.request if request is None else request,
            response=code, **{**self.challenge, **overrides},
        )

    def messages(self):
        return mock_inbox.list_messages(self.realm, tester=self.tester)

    def reveal(self, message):
        return mock_inbox.get_message(self.realm, message['id'], tester=self.tester)

    def test_email_and_sms_use_only_mock_inbox_and_delete_code_after_use(self):
        for method, operation in (('email', 'reset'), ('sms', 'unlock')):
            with self.subTest(method=method):
                options = {'method': method, 'operation': operation}
                self.assertTrue(self.begin(**options))
                message = next(entry for entry in self.messages() if entry['channel'] == method)
                self.assertNotIn('code', message)
                self.assertNotIn('private-fixture', str(message))
                code = self.reveal(message)['code']
                self.assertRegex(code, r'^[0-9]{6}$')
                self.assertFalse(self.verify(code, request=self.request_with_session(), **options))
                with patch.object(mock_inbox, 'forget_mock_code', wraps=mock_inbox.forget_mock_code) as forget:
                    self.assertTrue(self.verify(code, **options))
                    forget.assert_called_once()
                self.assertIsNone(self.reveal(message))
                self.assertFalse(self.verify(code, **options))
        self.send_real.assert_not_called()
        self.read_contacts.assert_not_called()

    def test_denied_or_unavailable_mock_never_looks_up_or_delivers_real_contact(self):
        self.assertFalse(self.begin(identity=None))
        self.assertFalse(self.begin(method='sms'))
        self.adapter.get_user_groups.return_value = (
            True, ['cn=Recovery Testers,ou=Another Group,dc=example,dc=invalid'],
        )
        self.assertFalse(self.begin())
        self.assertEqual(self.messages(), [])
        self.adapter.get_user_groups.return_value = (True, [self.group])
        with patch.dict(self.mock['email'], {'enabled': False}):
            self.assertFalse(self.begin())
        with patch('apps.control.mock_inbox.deliver_mock_code', side_effect=OSError):
            with patch.object(recovery_otp._RecoveryCodes, 'reserve_send', return_value=0):
                self.assertFalse(self.begin())
        self.send_real.assert_not_called()
        self.read_contacts.assert_not_called()

    def test_scope_requires_primary_directory_and_exact_group_identity(self):
        self.assertTrue(mock_identity_allowed(self.identity))
        self.adapter._require_primary.assert_called_once()
        for groups in (
            ['cn=Recovery Testers'],
            ['cn=Recovery Testers,ou=Teams,dc=example,dc=invalid'],
            [self.group, 'cn=Incomplete'],
        ):
            with self.subTest(groups=groups):
                self.adapter.get_user_groups.return_value = (True, groups)
                self.assertFalse(mock_identity_allowed(self.identity))
        self.adapter.get_user_groups.return_value = (True, [self.group])
        self.adapter.resolve_identity.return_value = {**self.identity, 'stable_id': 'different-object'}
        self.assertFalse(mock_identity_allowed(self.identity))
        with use_realm(self.other_realm):
            self.assertFalse(mock_identity_allowed({**self.identity, 'realm': self.other_realm}))

    def test_group_removal_blocks_verification_and_reveal(self):
        self.assertTrue(self.begin())
        message = self.messages()[0]
        code = self.reveal(message)['code']
        self.adapter.get_user_groups.return_value = (True, [])
        self.assertIsNone(self.reveal(message))
        self.assertFalse(self.verify(code))
        self.send_real.assert_not_called()
        self.read_contacts.assert_not_called()

    def test_mock_code_honors_attempt_limit_and_expiry(self):
        self.assertTrue(self.begin())
        message = self.messages()[0]
        code = self.reveal(message)['code']
        invalid = '0' * 6 if code[0] != '0' else '1' * 6
        for _ in range(5):
            self.assertFalse(self.verify(invalid))
        self.assertFalse(self.verify(code))

        cache.clear()
        self.request = self.request_with_session()
        self.assertTrue(self.begin())
        message = self.messages()[0]
        code = self.reveal(message)['code']
        expired = time() + 301
        with (
            patch('apps.control.mock_inbox.time', return_value=expired),
            patch('utils.sms.code_manager.time', SimpleNamespace(time=lambda: expired)),
        ):
            self.assertIsNone(self.reveal(message))
            self.assertFalse(self.verify(code))
        self.send_real.assert_not_called()

    def test_resend_invalidates_old_challenge_and_inbox_message(self):
        with patch.object(recovery_otp._RecoveryCodes, 'generate_code', side_effect=['271034', '740135']):
            self.assertTrue(self.begin())
            previous = self.messages()[0]
            old_code = self.reveal(previous)['code']
            self.assertFalse(self.begin(challenge_id='too-soon'))
            with patch.object(recovery_otp._RecoveryCodes, 'reserve_send', return_value=0):
                second_request = self.request_with_session()
                self.assertTrue(self.begin(request=second_request, challenge_id='replacement'))
            latest = self.messages()[0]
            self.assertNotEqual(previous['id'], latest['id'])
            self.assertIsNone(self.reveal(previous))
            self.assertFalse(self.verify(old_code))
            self.assertTrue(self.verify(self.reveal(latest)['code'], request=second_request, challenge_id='replacement'))

    def test_real_and_mock_codes_remain_in_separate_namespaces(self):
        with patch.object(recovery_otp._RecoveryCodes, 'generate_code', side_effect=['270152', '152270']):
            with self.settings(MOCK_ENABLED=False):
                self.assertTrue(self.begin())
            real_code = self.send_real.call_args.args[2]
            self.assertEqual(self.messages(), [])
            self.assertFalse(self.verify(real_code))
            self.assertTrue(self.begin())
            mock_code = self.reveal(self.messages()[0])['code']
            with self.settings(MOCK_ENABLED=False):
                self.assertFalse(self.verify(mock_code))
            self.assertTrue(self.verify(mock_code))
        self.send_real.assert_called_once()

    def bind_grant(self):
        SessionManager.bind_recovery_identity(
            self.request, self.identity['username'], self.identity['stable_id'], 'unlock', ['sms'], mock_delivery=True,
        )
        return self.request.session[SessionManager.OAUTH_AUTH_SESSION_KEY]

    def post_unlock(self, grant):
        request = self.factory.post('/', {'username': grant['username'], 'code': grant['code']})
        request.session = self.request.session
        return json.loads(api.api_unlock_account(request).content)

    def test_mock_grant_expires_when_mode_or_channel_is_disabled(self):
        grant = self.bind_grant()
        self.assertTrue(SessionManager.get_authorization(self.request))
        with patch.dict(self.mock['sms'], {'enabled': False}):
            self.assertIsNone(SessionManager.get_authorization(self.request))
        with self.settings(MOCK_ENABLED=False):
            self.assertIsNone(SessionManager.get_authorization(self.request))
            grant['mock_delivery'] = False
            self.assertIsNone(SessionManager.get_authorization(self.request))

    def test_write_rechecks_test_group_and_does_not_send_real_notification(self):
        grant = self.bind_grant()
        self.adapter.unlock_account.return_value = (True, 'unlocked')
        self.adapter.get_user_groups.return_value = (True, [])
        with patch.object(api, 'notify_operation') as notify:
            self.assertEqual(self.post_unlock(grant)['error_code'], 'UNAUTHORIZED')
            self.adapter.unlock_account.assert_not_called()
            self.adapter.get_user_groups.return_value = (True, [self.group])
            self.assertTrue(self.post_unlock(grant)['success'])
            self.adapter.unlock_account.assert_called_once_with(self.identity['username'])
            notify.assert_not_called()
