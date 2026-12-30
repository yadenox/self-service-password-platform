from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from apps.password_manager import api, views
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.realms import use_realm


class GrantScopeTests(TestCase):
    username = 'Offline-Employee'
    stable_id = '6c3fe074-ed95-4de6-b457-7a09d053db94'
    password = ' Recovery!Pass72 '

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.requests = RequestFactory()
        self.config = get_config()
        self.enterContext(patch.dict(self.config.get_dict('auth'), {'directory_login': True}))
        self.policy = {'reset': ['email', 'totp'], 'unlock': [['totp'], ['email', 'sms']]}
        self.enterContext(patch.dict(self.config._config, {'recovery': self.policy}))
        self.adapter = MagicMock()
        self.adapter.__enter__.return_value = self.adapter
        self.adapter.resolve_identity.return_value = {
            'username': self.username, 'stable_id': self.stable_id, 'dn': 'uid=offline,dc=example,dc=invalid',
        }
        self.adapter.reset_password.return_value = (True, 'reset')
        self.adapter.is_account_locked.return_value = (True, True)
        self.adapter.unlock_account.return_value = (True, 'unlocked')
        self.create_adapter = self.enterContext(patch.object(api.LDAPFactory, 'create_adapter', return_value=self.adapter))
        self.enterContext(patch.object(api, 'notify_operation'))

    def request(self, session_key=None):
        request = self.requests.get('/')
        request.session = SessionStore(session_key)
        return request

    def bind(self, provider, operation='reset', methods=('email', 'totp')):
        request = self.request()
        if provider == 'directory':
            SessionManager.bind_directory_identity(request, self.username, self.stable_id)
        elif provider == 'recovery':
            SessionManager.bind_recovery_identity(request, self.username, self.stable_id, operation, list(methods))
        else:
            SessionManager.bind_oauth_identity(request, self.username, self.stable_id, 'offline-employee', {})
        request.session.save()
        self.client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
        grant = SessionManager.get_authorization(request)
        return request, grant, {'username': self.username, 'code': grant['code']}

    def reset(self, credentials):
        return self.client.post(reverse('api_reset_password'), credentials | {
            'new_password': self.password, 'confirm_password': self.password,
        }).json()

    @override_settings(APPROVALS_ENABLED=True, CONTROL_ENABLED=True)
    def test_directory_login_only_allows_query_and_factor_management(self):
        request, grant, credentials = self.bind('directory')
        self.assertEqual(grant['provider'], 'directory')
        self.assertTrue(SessionManager.can_operate(grant, 'query'))
        self.assertTrue(SessionManager.can_operate(grant, 'manage_factors'))
        self.assertFalse(SessionManager.can_operate(grant, 'oauth_factors'))
        self.assertTrue(self.client.post(reverse('api_auth_status'), credentials).json()['success'])
        self.assertEqual(self.reset(credentials)['error_code'], 'UNAUTHORIZED')
        self.assertEqual(self.client.post(reverse('api_unlock_account'), credentials).json()['error_code'], 'UNAUTHORIZED')
        for operation in ('reset', 'unlock'):
            response = self.client.post(reverse('api_approvals'), credentials | {'operation': operation}).json()
            self.assertEqual(response['error_code'], 'UNAUTHORIZED')
            self.assertFalse(SessionManager.consume_authorization(request, self.username, grant['code'], operation=operation))
        self.create_adapter.assert_not_called()

    def test_recovery_methods_must_match_one_complete_enabled_group(self):
        request = self.request()
        for operation, methods in (
            ('reset', ['email']), ('reset', ['email', 'totp', 'sms']), ('reset', ['totp', 'email', 'email']),
            ('unlock', ['sms']), ('unlock', ['email', 'totp']), ('change', ['totp']),
        ):
            with self.subTest(operation=operation, methods=methods), self.assertRaises(ValueError):
                SessionManager.bind_recovery_identity(request, self.username, self.stable_id, operation, methods)
        self.assertIsNone(SessionManager.get_authorization(request))

        _, grant, _ = self.bind('recovery', 'unlock', ('sms', 'email'))
        self.assertTrue(SessionManager.can_operate(grant, 'unlock'))
        self.assertFalse(SessionManager.can_operate(grant, 'reset'))
        self.assertFalse(SessionManager.can_operate(grant, 'manage_factors'))
        self.assertFalse(SessionManager.can_operate(grant, 'oauth_factors'))

    def test_recovery_grant_binds_browser_directory_domain_and_stable_object(self):
        realms = {'default': {}, 'other': {}}
        with patch.dict(self.config._config, {'realms': realms}):
            request, grant, _ = self.bind('recovery')
            foreign_browser = self.request()
            foreign_browser.session.create()
            foreign_browser.session[SessionManager.OAUTH_AUTH_SESSION_KEY] = grant.copy()
            self.assertIsNone(SessionManager.get_authorization(foreign_browser))
            with use_realm('other'):
                self.assertIsNone(SessionManager.get_authorization(request))
            request.session[SessionManager.OAUTH_AUTH_SESSION_KEY] = grant | {'stable_id': 'replacement-id'}
            self.assertIsNone(SessionManager.get_authorization(request))

    def test_recovery_reset_skips_oauth_mfa_and_cannot_unlock(self):
        _, grant, credentials = self.bind('recovery')
        self.assertFalse(SessionManager.can_operate(grant, 'unlock'))
        with patch.dict(self.config.get_dict('sms'), {'enabled': True}), patch.object(
            api, '_verification_error', side_effect=AssertionError('unexpected OAuth factor check'),
        ) as oauth_factors:
            self.assertEqual(self.client.post(reverse('api_unlock_account'), credentials).json()['error_code'], 'UNAUTHORIZED')
            self.assertEqual(self.client.post(reverse('send_sms_code'), credentials).json()['error_code'], 'AUTH_EXPIRED')
            form = self.client.get(reverse('resetPassword'))
            self.assertEqual(form.context['code'], credentials['code'])
            self.assertTrue(form.context['independent_recovery'])
            self.assertFalse(form.context['enable_sms_verification'])
            response = self.reset(credentials)
        oauth_factors.assert_not_called()
        self.assertTrue(response['success'], response)
        self.assertTrue(response['data']['authorization_consumed'])
        self.assertEqual(response['data']['unlock_status'], 'recovery_required')
        self.adapter.reset_password.assert_called_once_with(self.username, self.password)
        self.adapter.unlock_account.assert_not_called()
        self.assertFalse(self.reset(credentials)['success'])

    def test_recovery_unlock_writes_once_and_checks_directory_identity(self):
        _, _, credentials = self.bind('recovery', 'unlock', ('totp',))
        target = self.adapter.resolve_identity.return_value
        self.adapter.resolve_identity.return_value = target | {'stable_id': 'replacement-object'}
        url = reverse('api_unlock_account')
        denied = self.client.post(url, credentials).json()
        self.assertEqual(denied['error_code'], 'DIRECTORY_IDENTITY_CHANGED')
        self.adapter.unlock_account.assert_not_called()

        self.adapter.resolve_identity.return_value = target
        allowed = self.client.post(url, credentials).json()
        self.assertTrue(allowed['success'], allowed)
        self.assertEqual(allowed['data']['unlock_status'], 'unlocked')
        self.assertTrue(allowed['data']['authorization_consumed'])
        self.assertNotIn('identity_retained', allowed['data'])
        self.assertFalse(self.client.post(url, credentials).json()['success'])
        self.adapter.unlock_account.assert_called_once_with(self.username)

    @override_settings(APPROVALS_ENABLED=True, APPROVAL_OPERATIONS=('unlock',))
    def test_recovery_unlock_still_requires_approval(self):
        _, _, credentials = self.bind('recovery', 'unlock', ('totp',))
        with patch.object(api, 'approval_ready', return_value=False) as approval:
            response = self.client.post(reverse('api_unlock_account'), credentials).json()
        self.assertEqual(response['error_code'], 'APPROVAL_REQUIRED')
        approval.assert_called_once_with('', realm='default', stable_id=self.stable_id, operation='unlock')
        self.create_adapter.assert_not_called()

    def test_recovery_grant_is_single_use_across_requests(self):
        request, grant, _ = self.bind('recovery', 'unlock', ('totp',))
        session_key = request.session.session_key
        code = grant['code']
        self.assertFalse(SessionManager.consume_authorization(request, self.username, code, operation='reset'))

        def consume(_):
            return SessionManager.consume_authorization(self.request(session_key), self.username, code, operation='unlock')

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(consume, range(2))), [False, True])
        self.assertIsNone(SessionManager.get_authorization(self.request(session_key)))

    def test_recovery_and_directory_grants_follow_current_configuration(self):
        directory_request, _, _ = self.bind('directory')
        recovery_request, _, _ = self.bind('recovery')
        with patch.dict(self.config.get_dict('auth'), {'directory_login': False}):
            self.assertIsNone(SessionManager.get_authorization(directory_request))
        with patch.dict(self.policy, {'reset': []}):
            self.assertIsNone(SessionManager.get_authorization(recovery_request))

    def test_external_oauth_keeps_existing_permission_and_factor_checks(self):
        _, grant, credentials = self.bind('wework')
        for operation in ('reset', 'unlock', 'manage_factors', 'oauth_factors', 'query'):
            self.assertTrue(SessionManager.can_operate(grant, operation))
        with patch.dict(self.config.get_dict('sms'), {'enabled': True}):
            self.assertEqual(self.reset(credentials)['error_code'], 'SMS_NOT_VERIFIED')
        self.create_adapter.assert_not_called()

    def test_pure_web_home_and_old_auth_do_not_open_oauth(self):
        with (
            patch.dict(self.config.get_dict('auth'), {'providers': [], 'provider': ''}),
            patch.dict(self.config.get_dict('app'), {'landing_page': 'auth', 'auto_redirect_in_mobile': True}),
            patch.object(views, '_oauth_provider', side_effect=AssertionError('unexpected OAuth provider')) as provider,
        ):
            self.assertTemplateUsed(self.client.get(reverse('index'), HTTP_USER_AGENT='Mobile'), 'home.html')
            response = self.client.get(reverse('auth'))
            self.assertRedirects(response, f'{reverse("login")}?realm=default', fetch_redirect_response=False)
            for operation, destination, target in (
                ('reset', 'resetPassword', f'{reverse("forgot_password")}?realm=default'),
                ('unlock', 'unlockAccount', f'{reverse("recover")}?operation=unlock'),
            ):
                with self.subTest(operation=operation):
                    response = self.client.get(reverse('auth'), {'next': destination})
                    self.assertRedirects(response, target, fetch_redirect_response=False)
            provider.assert_not_called()
