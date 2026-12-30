import json
from unittest.mock import patch

from django.conf import settings
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse

from apps.password_manager.account import LDAPFactory, api_account_status
from apps.password_manager.oauth_entry import office_session_user_agent_matches
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config


class AccountStatusDiagnosticTests(SimpleTestCase):
    logger = 'apps.password_manager.account'
    username = 'synthetic-employee'
    stable_id = 'synthetic-object-id'
    user_agent = 'synthetic-login-agent'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse('api_account_status')
        self.session_config = get_config().get_dict('security.session')
        self.enterContext(patch.dict(self.session_config, {'check_user_agent': True, 'strict_ip_check': False}))
        self.create_adapter = self.enterContext(patch.object(LDAPFactory, 'create_adapter'))

    def authorize(self):
        request = RequestFactory().get(self.url, HTTP_USER_AGENT=self.user_agent)
        request.session = SessionStore()
        SessionManager.bind_oauth_identity(request, self.username, self.stable_id, 'synthetic-oauth-id', {})
        request.COOKIES[settings.SESSION_COOKIE_NAME] = request.session.session_key
        return request, request.session[SessionManager.OAUTH_AUTH_SESSION_KEY]

    def assert_denied(self, callback, reason, code='AUTH_EXPIRED'):
        with self.assertLogs(self.logger, 'WARNING') as captured:
            response = callback()
        self.assertEqual([record.getMessage() for record in captured.records], [f'account_status_denied reason={reason}'])
        self.assertIsNone(captured.records[0].exc_info)
        self.assertEqual(response.status_code, 403)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertEqual(json.loads(response.content), {
            'success': False, 'message': '请重新验证身份', 'error_code': code, 'data': {},
        })

    def test_distinguishes_missing_cookie_from_session_without_grant(self):
        self.assert_denied(lambda: self.client.get(self.url), 'no_session_cookie')
        session = self.client.session
        session['synthetic-marker'] = True
        session.save()
        self.assert_denied(lambda: self.client.get(self.url), 'session_grant_missing')
        self.create_adapter.assert_not_called()

    def test_authorization_rejections_stop_before_marker_lookup(self):
        for reason, changed_fields in (
            ('policy_rejected', {'realm': 'other-realm'}),
            ('invalid_grant', {'stable_id': ''}),
            ('grant_expired', {'expires_at': 0}),
            ('ip_mismatch', {'ip_address': '192.0.2.1'}),
            ('user_agent_mismatch', {'user_agent': 'different-synthetic-agent'}),
        ):
            with self.subTest(reason=reason):
                request, grant = self.authorize()
                grant.update(changed_fields)
                with patch.dict(self.session_config, {'strict_ip_check': True}), patch.object(cache, 'get') as lookup:
                    self.assert_denied(lambda: api_account_status(request), reason)
                lookup.assert_not_called()
        self.create_adapter.assert_not_called()

    def test_cache_marker_denials_read_once_without_logging_marker_or_exception(self):
        for reason, result, error in (
            ('cache_marker_missing', None, None),
            ('cache_marker_mismatch', 'different-synthetic-session-key', None),
            ('cache_read_failed', None, RuntimeError('synthetic-private-cache-diagnostic')),
        ):
            with self.subTest(reason=reason):
                request, grant = self.authorize()
                with patch.object(cache, 'get', return_value=result, side_effect=error) as lookup:
                    self.assert_denied(lambda: api_account_status(request), reason)
                lookup.assert_called_once_with(SessionManager._grant_marker(grant))
        self.create_adapter.assert_not_called()

    def test_directory_identity_mismatch_logs_only_the_enum(self):
        request, _ = self.authorize()
        adapter = self.create_adapter.return_value.__enter__.return_value
        adapter.resolve_identity.return_value = {'username': self.username, 'stable_id': 'different-object-id'}
        self.assert_denied(
            lambda: api_account_status(request), 'directory_identity_changed', 'DIRECTORY_IDENTITY_CHANGED',
        )
        adapter.get_account_status.assert_not_called()

    def test_success_does_not_log_a_denial(self):
        request, _ = self.authorize()
        adapter = self.create_adapter.return_value.__enter__.return_value
        adapter.resolve_identity.return_value = {'username': self.username, 'stable_id': self.stable_id}
        adapter.get_account_status.return_value = False, {}
        with self.assertNoLogs(self.logger, 'WARNING'):
            response = api_account_status(request)
        self.assertEqual(response.status_code, 200)


class EmployeeLandingDiagnosticTests(SimpleTestCase):
    logger = 'apps.password_manager.response_handler'
    browser = 'Mozilla/5.0 (Synthetic device) Safari/537.36'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch.dict(get_config().get_dict('security.session'), {
            'check_user_agent': True, 'strict_ip_check': False,
        }))

    def test_only_employee_landing_gets_report_office_requests_without_cookie(self):
        agent = self.browser + ' wxwork/4.1.0'
        for route in ('serviceCenter', 'resetPassword', 'unlockAccount'):
            with self.subTest(route=route), self.assertLogs(self.logger, 'INFO') as captured:
                self.client.get(reverse(route), HTTP_USER_AGENT=agent)
            self.assertEqual([record.getMessage() for record in captured.records], [
                f'employee_landing_denied route={route} reason=no_session_cookie',
            ])
        with self.assertNoLogs(self.logger, 'INFO'):
            self.client.get(reverse('serviceCenter'), HTTP_USER_AGENT=self.browser)
            self.client.post(reverse('serviceCenter'), HTTP_USER_AGENT=agent)
            self.client.get(reverse('index'), HTTP_USER_AGENT=agent)

    def test_cookie_without_cached_session_and_session_without_grant(self):
        url = reverse('serviceCenter')
        self.client.cookies[settings.SESSION_COOKIE_NAME] = 'a' * 32
        with self.assertLogs(self.logger, 'INFO') as captured:
            self.client.get(url)
        self.assertEqual([record.getMessage() for record in captured.records], [
            'employee_landing_denied route=serviceCenter reason=session_key_missing',
        ])

        session = self.client.session
        session['synthetic-non-grant-state'] = True
        session.save()
        self.client.cookies[settings.SESSION_COOKIE_NAME] = session.session_key
        with self.assertLogs(self.logger, 'INFO') as captured:
            self.client.get(url)
        self.assertEqual([record.getMessage() for record in captured.records], [
            'employee_landing_denied route=serviceCenter reason=session_grant_missing',
        ])

    def test_user_agent_denial_uses_only_fixed_reason_once_for_request(self):
        url = reverse('resetPassword')
        request = RequestFactory().get(url, HTTP_USER_AGENT=self.browser + ' wxwork/4.1.0')
        request.session = SessionStore()
        SessionManager.bind_oauth_identity(request, 'synthetic-employee', 'synthetic-id', 'synthetic-oauth', {})
        request.COOKIES[settings.SESSION_COOKIE_NAME] = request.session.session_key
        request.resolver_match = resolve(url)
        request.META['HTTP_USER_AGENT'] = self.browser + ' wxwork/4.2.0'
        with patch.object(cache, 'get') as lookup, self.assertLogs(self.logger, 'INFO') as captured:
            self.assertIsNone(SessionManager.get_authorization(request))
            self.assertIsNone(SessionManager.get_authorization(request))
        lookup.assert_not_called()
        self.assertEqual([record.getMessage() for record in captured.records], [
            'employee_landing_denied route=resetPassword reason=user_agent_mismatch',
        ])


class OfficeSessionUserAgentTests(SimpleTestCase):
    browser = (
        'Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/122.0.0.0 Safari/537.36 Language/zh_CN ExampleExtension/1'
    )

    def test_same_client_and_browser_allow_dynamic_suffix(self):
        for provider, product in (
            ('wework', 'wxwork/4.1.0'), ('ding', 'DingTalk/7.6.0'),
            ('feishu', 'Feishu/7.20.0'), ('feishu', 'Lark/7.20.0'),
        ):
            with self.subTest(provider=provider, product=product):
                ua = f'{self.browser} {product}'
                self.assertTrue(office_session_user_agent_matches(provider, ua + ' NetType/WIFI', ua + ' NetType/4G'))

    def test_wework_windows_preserves_complete_prefix_and_accepts_companion_products(self):
        ua = f'{self.browser} wxwork/4.1.0 MicroMessenger/8.0.31 WindowsWechat(0x63000000)'
        previous = ua + ' NetType/WIFI ColorScheme/Light ExampleA/1 ExampleB/2 ExampleC/3'
        current = ua + ' NetType/4G ColorScheme/Dark ExampleA/4 ExampleB/2 ExampleC/3'
        request = RequestFactory().get('/serviceCenter', HTTP_USER_AGENT=previous)
        request.session = SessionStore()
        SessionManager.bind_oauth_identity(request, 'synthetic-employee', 'synthetic-id', 'synthetic-oauth', {})
        grant = request.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        request.META['HTTP_USER_AGENT'] = current
        self.assertEqual(SessionManager.get_authorization(request), grant)
        self.assertEqual(grant['user_agent'], previous)

    def test_grant_provider_must_be_the_single_client_in_both_user_agents(self):
        ua = f'{self.browser} wxwork/4.1.0'
        for provider in ('oidc', 'directory', 'recovery', 'ding', 'feishu'):
            with self.subTest(provider=provider):
                self.assertFalse(office_session_user_agent_matches(provider, ua, ua + ' NetType/4G'))
        self.assertFalse(office_session_user_agent_matches(
            'feishu', f'{self.browser} Lark/7.20.0', f'{self.browser} Feishu/7.20.0',
        ))

    def test_ambiguous_missing_or_changed_browser_and_client_stay_strict(self):
        ua = f'{self.browser} wxwork/4.1.0'
        for previous, current in (
            (ua, ''),
            (ua, self.browser),
            (ua, f'{self.browser} DingTalk/7.6.0'),
            (ua, ua + ' wxwork/4.1.0'),
            (ua, ua + ' DingTalk/7.6.0'),
            (ua, ua.replace('wxwork/4.1.0', 'wxwork/4.2.0')),
            (ua, ua.replace('AppleWebKit/537.36', 'AppleWebKit/538.36')),
            (ua, ua.replace('Chrome/122.0.0.0', 'Chrome/123.0.0.0')),
            (ua, ua.replace('Language/zh_CN', 'Language/en_US')),
            (ua, ua + ' (Android 16)'),
            (ua, ua + ' Safari/605.1.15'),
            (ua, ua + ' Chromium/123.0.0.0'),
            (ua, ua + ' CustomBrowser/123.0'),
            (ua + ' Chrome/122.0', ua + ' Chrome/122.0 NetType/4G'),
            ('wxwork/4.1.0', 'wxwork/4.1.0 NetType/4G'),
            ('Mozilla/5.0 (Windows NT 10.0) wxwork/4.1.0',
             'Mozilla/5.0 (Windows NT 10.0) wxwork/4.1.0 NetType/4G'),
        ):
            with self.subTest(previous=previous, current=current):
                self.assertFalse(office_session_user_agent_matches('wework', previous, current))
