import json
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, override_settings

from apps.password_manager import api
from apps.password_manager.response_handler import SessionManager
from utils.config.config_manager import ConfigurationError
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.password_validator import PasswordPolicy, PasswordValidator
from utils.rate_limiter import RateLimiter


class PasswordOperationTests(SimpleTestCase):
    username = 'Alice'
    stable_id = 'a70614b3-c25b-43b8-8aa7-5922de719761'
    new_password = '  New!Pass947  '

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.requests = RequestFactory()
        self.SessionStore = import_module(settings.SESSION_ENGINE).SessionStore
        self.adapter = self.make_adapter()
        self.create_adapter = self.enterContext(patch.object(api.LDAPFactory, 'create_adapter', return_value=self.adapter))
        self.notify = self.enterContext(patch.object(api, 'notify_operation'))

    def make_adapter(self):
        adapter = MagicMock()
        adapter.__enter__.return_value = adapter
        adapter.resolve_identity.return_value = {
            'username': self.username,
            'dn': 'uid=alice,dc=example,dc=invalid',
            'stable_id': self.stable_id,
        }
        adapter.change_password.return_value = (True, 'changed')
        adapter.reset_password.return_value = (True, 'reset')
        adapter.unlock_account.return_value = (True, 'unlocked')
        return adapter

    def grant(self):
        request = self.requests.get('/auth')
        request.session = self.SessionStore()
        SessionManager.bind_oauth_identity(request, self.username, self.stable_id, 'offline-employee', {})
        request.session.save()
        return request.session.session_key, SessionManager.get_authorization(request)['code']

    def post(self, endpoint, data=None, session_key=None, **meta):
        request = self.requests.post('/', data or {}, **meta)
        request.session = self.SessionStore(session_key=session_key)
        return json.loads(endpoint(request).content)

    def post_reset(self, session_key, code, **overrides):
        fields = {
            'username': self.username,
            'code': code,
            'new_password': self.new_password,
            'confirm_password': self.new_password,
        }
        return self.post(api.api_reset_password, fields | overrides, session_key)

    def test_change_passes_exact_passwords_to_the_resolved_target(self):
        old_password = ' old password '
        response = self.post(api.api_change_password, {
            'username': ' alice ', 'old_password': old_password,
            'new_password': self.new_password, 'confirm_password': self.new_password,
        })
        self.assertTrue(response['success'])
        self.adapter.resolve_identity.assert_called_once_with('alice')
        self.adapter.change_password.assert_called_once_with(self.username, old_password, self.new_password)
        self.adapter.__exit__.assert_called_once()
        self.notify.assert_called_once_with(self.username, 'change', stable_id=self.stable_id)

    def test_change_rejects_identical_old_and_new_passwords(self):
        response = self.post(api.api_change_password, {
            'username': self.username, 'old_password': self.new_password,
            'new_password': self.new_password, 'confirm_password': self.new_password,
        })
        self.assertEqual(response['error_code'], 'FORM_VALIDATION_ERROR')
        self.assertEqual(response['message'], '新密码不能与当前密码相同。')
        self.create_adapter.assert_not_called()

    def test_change_rate_limit_normalizes_aliases_and_ignores_untrusted_forwarded_ip(self):
        passwords = {'old_password': 'old', 'new_password': self.new_password, 'confirm_password': self.new_password}
        get_dict = api.config.get_dict

        def policy(key, default=None):
            if key == 'security.rate_limiting.user':
                return {'max_attempts': 1, 'window_seconds': 60}
            return get_dict(key, default)

        with override_settings(TRUST_PROXY_HEADERS=False), patch.object(api.config, 'get_dict', side_effect=policy):
            first = self.post(api.api_change_password, passwords | {'username': 'ALICE@example.invalid'})
            second = self.post(
                api.api_change_password, passwords | {'username': 'EXAMPLE\\alice'}, HTTP_X_REAL_IP='192.0.2.10'
            )
        self.assertTrue(first['success'])
        self.assertEqual(second['error_code'], 'RATE_LIMIT_EXCEEDED')
        self.assertGreater(second['data']['wait_seconds'], 0)
        self.create_adapter.assert_called_once()

    @override_settings(TRUST_PROXY_HEADERS=False)
    def test_change_rate_limit_applies_to_multiple_accounts_from_one_ip(self):
        passwords = {'old_password': 'old', 'new_password': self.new_password, 'confirm_password': self.new_password}
        get_dict = api.config.get_dict

        def policy(key, default=None):
            if key == 'security.rate_limiting.ip':
                return {'max_attempts': 1, 'window_seconds': 60}
            return get_dict(key, default)

        with patch.object(api.config, 'get_dict', side_effect=policy):
            first = self.post(api.api_change_password, passwords | {'username': 'alice'})
            second = self.post(api.api_change_password, passwords | {'username': 'bob'}, HTTP_X_REAL_IP='192.0.2.10')
        self.assertTrue(first['success'])
        self.assertEqual(second['error_code'], 'RATE_LIMIT_EXCEEDED')
        self.create_adapter.assert_called_once()

    def test_limiter_cache_failure_prevents_directory_calls(self):
        with patch('utils.rate_limiter.cache.get', side_effect=RuntimeError('private-cache-error')):
            response = self.post(api.api_change_password, {
                'username': self.username, 'old_password': 'old',
                'new_password': self.new_password, 'confirm_password': self.new_password,
            })
        self.assertEqual(response['error_code'], 'RATE_LIMIT_UNAVAILABLE')
        self.assertNotIn('private-cache-error', repr(response))
        self.create_adapter.assert_not_called()

    def test_change_hides_account_state_before_credential_verification(self):
        fields = {
            'username': self.username, 'old_password': 'old',
            'new_password': self.new_password, 'confirm_password': self.new_password,
        }
        outcomes = []
        for code in (
            LDAPErrorCode.ACCOUNT_NOT_FOUND, LDAPErrorCode.ACCOUNT_DISABLED, LDAPErrorCode.INSUFFICIENT_PERMISSION,
        ):
            self.adapter.resolve_identity.side_effect = LDAPException(code, 'private-directory-diagnostic')
            outcomes.append(self.post(api.api_change_password, fields))
        self.assertEqual(outcomes[0]['error_code'], 'INVALID_CREDENTIALS')
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual(outcomes[0], outcomes[2])
        self.assertNotIn('private-directory-diagnostic', repr(outcomes[0]))
        self.adapter.change_password.assert_not_called()

    def test_reset_requires_correct_local_code_and_confirmed_password(self):
        session_key, code = self.grant()
        invalid_code = self.post_reset(session_key, 'wrong-code')
        mismatch = self.post_reset(session_key, code, confirm_password=self.new_password.strip())
        missing_confirm = self.post_reset(session_key, code, confirm_password='')
        self.assertEqual(invalid_code['error_code'], 'SESSION_EXPIRED')
        self.assertEqual(mismatch['error_code'], 'FORM_VALIDATION_ERROR')
        self.assertEqual(missing_confirm['error_code'], 'FORM_VALIDATION_ERROR')
        self.create_adapter.assert_not_called()

    def test_sms_is_required_for_both_writes_but_not_for_status_check(self):
        session_key, code = self.grant()
        fields = {'username': self.username, 'code': code}
        real_config_get = api.config.get

        def get(key, default=None):
            if key == 'sms.enabled':
                return True
            return real_config_get(key, default)

        with patch.object(api.config, 'get', side_effect=get):
            status = self.post(api.api_auth_status, fields, session_key)
            reset = self.post_reset(session_key, code)
            unlock = self.post(api.api_unlock_account, fields, session_key)
        self.assertTrue(status['success'])
        self.assertEqual(reset['error_code'], 'SMS_NOT_VERIFIED')
        self.assertEqual(unlock['error_code'], 'SMS_NOT_VERIFIED')
        self.create_adapter.assert_not_called()

    def test_auth_status_rejects_get(self):
        request = self.requests.get('/api/auth/status', {'username': self.username, 'code': 'url-code'})
        self.assertEqual(api.api_auth_status(request).status_code, 405)

    def test_changed_directory_identity_prevents_write(self):
        session_key, code = self.grant()
        self.adapter.resolve_identity.return_value['stable_id'] = 'replacement-id'
        response = self.post_reset(session_key, code)
        self.assertEqual(response['error_code'], 'DIRECTORY_IDENTITY_CHANGED')
        self.adapter.reset_password.assert_not_called()
        self.adapter.unlock_account.assert_not_called()
        self.notify.assert_not_called()

    def test_consume_failure_after_lookup_prevents_write(self):
        session_key, code = self.grant()
        with patch.object(SessionManager, 'consume_authorization', return_value=False):
            response = self.post_reset(session_key, code)
        self.assertEqual(response['error_code'], 'SESSION_EXPIRED')
        self.adapter.resolve_identity.assert_called_once_with(self.username)
        self.adapter.reset_password.assert_not_called()
        self.notify.assert_not_called()

    def test_confirmed_reset_survives_unlock_and_notification_failures(self):
        session_key, code = self.grant()
        self.adapter.unlock_account.return_value = (False, 'private-directory-error')
        self.notify.side_effect = RuntimeError('private-notification-error')
        response = self.post_reset(session_key, code)
        self.assertTrue(response['success'])
        self.assertEqual(response['data'], {
            'authorization_consumed': True, 'unlock_status': 'failed', 'unlock_failed': True,
        })
        self.assertNotIn('private-directory-error', repr(response))
        self.assertNotIn('private-notification-error', repr(response))
        self.adapter.reset_password.assert_called_once_with(self.username, self.new_password)
        self.adapter.unlock_account.assert_called_once_with(self.username)

        fields = {'username': self.username, 'code': code}
        self.assertEqual(self.post(api.api_auth_status, fields, session_key)['error_code'], 'AUTH_EXPIRED')
        self.assertFalse(self.post(api.api_unlock_account, fields, session_key)['success'])
        self.adapter.unlock_account.assert_called_once_with(self.username)

    def test_reset_result_unknown_never_attempts_unlock(self):
        session_key, code = self.grant()
        self.adapter.reset_password.side_effect = LDAPException(
            LDAPErrorCode.WRITE_RESULT_UNKNOWN, 'private-directory-response',
        )
        response = self.post_reset(session_key, code)
        self.assertEqual(response['error_code'], 'WRITE_RESULT_UNKNOWN')
        self.assertTrue(response['data']['authorization_consumed'])
        self.assertNotIn('private-directory-response', repr(response))
        self.adapter.unlock_account.assert_not_called()
        self.notify.assert_not_called()
        self.assertFalse(self.post_reset(session_key, code)['success'])
        self.adapter.reset_password.assert_called_once()

    def test_unlock_result_unknown_after_confirmed_reset_reports_partial_success(self):
        session_key, code = self.grant()
        self.adapter.unlock_account.side_effect = RuntimeError('private-directory-response')
        response = self.post_reset(session_key, code)
        self.assertTrue(response['success'])
        self.assertEqual(response['data']['unlock_status'], 'unknown')
        self.assertNotIn('private-directory-response', repr(response))
        self.notify.assert_called_once_with(self.username, 'reset', stable_id=self.stable_id)

    def test_unlock_of_unlocked_account_does_not_send_notification(self):
        session_key, code = self.grant()
        self.adapter.unlock_account.return_value = (True, '账号当前未锁定')
        response = self.post(api.api_unlock_account, {'username': self.username, 'code': code}, session_key)
        self.assertTrue(response['success'])
        self.assertEqual(response['data'], {'authorization_consumed': True, 'unlock_status': 'not_locked', 'identity_retained': True})
        self.notify.assert_not_called()

    def test_simultaneous_unlocks_share_one_authorization(self):
        session_key, code = self.grant()
        arrived = Barrier(2)
        adapters = (self.adapter, self.make_adapter())
        self.create_adapter.side_effect = adapters
        for adapter in adapters:
            identity = adapter.resolve_identity.return_value

            def resolve(username, identity=identity):
                arrived.wait(timeout=5)
                return identity

            adapter.resolve_identity.side_effect = resolve

        def unlock():
            fields = {'username': self.username, 'code': code}
            return self.post(api.api_unlock_account, fields, session_key)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = [pool.submit(unlock), pool.submit(unlock)]
            responses = [outcome.result(timeout=10) for outcome in outcomes]
        self.assertEqual(sum(response['success'] for response in responses), 1)
        self.assertEqual(sum(adapter.unlock_account.call_count for adapter in adapters), 1)
        self.notify.assert_called_once_with(self.username, 'unlock', stable_id=self.stable_id)


class RateLimiterConcurrencyTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_concurrent_attempts_cannot_exceed_limit(self):
        limiter = RateLimiter()
        arrived = Barrier(8)

        def attempt(_):
            arrived.wait(timeout=5)
            return limiter.check_rate_limit('concurrent-attempts', max_attempts=3, window_seconds=60)[0]

        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(attempt, range(8))), 3)


class PasswordPolicyConfigurationTests(SimpleTestCase):
    def test_dictionary_missing_or_malformed_prevents_policy_initialization(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'private-weak-password-filename.txt'
            policy = PasswordPolicy(forbidden_password_file=str(path))
            with self.assertRaises(ConfigurationError) as missing:
                PasswordValidator(policy)
            path.write_bytes(b'WeakWord!123\n\xff')
            with self.assertRaises(ConfigurationError) as malformed:
                PasswordValidator(policy)
        for error in (missing.exception, malformed.exception):
            self.assertEqual(error.field, 'password_policy.forbidden_password_file')
            self.assertNotIn(path.name, str(error))

    def test_invalid_forbidden_regex_prevents_policy_initialization(self):
        with self.assertRaises(ConfigurationError) as invalid:
            PasswordValidator(PasswordPolicy(forbidden_regex=['private-regex(']))
        self.assertEqual(invalid.exception.field, 'password_policy.forbidden_regex')
        self.assertNotIn('private-regex', str(invalid.exception))

    def test_local_password_history_cannot_be_enabled(self):
        with self.assertRaises(ConfigurationError) as unsupported:
            PasswordValidator(PasswordPolicy(check_history=True))
        self.assertEqual(unsupported.exception.field, 'password_policy.check_history')
