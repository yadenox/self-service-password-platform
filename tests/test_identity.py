from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import Client, RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse

from apps.password_manager import views
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.realms import current_realm, use_realm
from utils.format_username import get_user_identifier, get_user_is_active
from utils.ldap.factory import LDAPFactory
from utils.oauth.providers.ding_provider import DingTalkProvider
from utils.oauth.providers.feishu_provider import FeishuProvider
from utils.oauth.providers.wework_provider import WeWorkProvider
from utils.storage.memorystorage import MemoryStorage


class ProviderIdentityTests(SimpleTestCase):
    code = "offline-oauth-code"
    callback = "https://password.example.invalid/unlockAccount"
    active_feishu = {
        "is_activated": True,
        "is_frozen": False,
        "is_resigned": False,
        "is_exited": False,
        "is_unjoin": False,
    }

    def test_ding_requires_matching_employee_and_boolean_activation(self):
        provider = DingTalkProvider()
        provider._client = Mock()
        provider._client.get_user_info_by_code.return_value = {"userid": "employee"}
        provider._client.get_user_detail.return_value = {"userid": "someone-else", "active": True}
        self.assertFalse(provider.get_user_detail(self.code, self.callback)[0])
        provider._client.get_user_detail.return_value = {"userid": "employee", "active": True}
        ok, _, detail = provider.get_user_detail(self.code, self.callback)
        self.assertTrue(ok)
        self.assertTrue(get_user_is_active(detail, "ding"))
        self.assertFalse(get_user_is_active({**detail, "disable_status": True}, "ding"))
        self.assertFalse(get_user_is_active({**detail, "active": "false"}, "ding"))

    def test_wework_uses_directory_status_and_private_profile_for_same_employee(self):
        provider = WeWorkProvider()
        with patch.object(provider, "http_call", side_effect=[
            {"UserId": "employee", "user_ticket": "offline-ticket"},
            {"userid": "employee", "status": 2},
            {"userid": "employee", "status": 1, "Email": "employee@example.invalid"},
        ]):
            ok, subject, detail = provider.get_user_detail(self.code, self.callback)
        self.assertTrue(ok)
        self.assertEqual(subject, "employee")
        self.assertEqual(get_user_identifier(detail, "wework"), (True, "employee@example.invalid"))
        self.assertFalse(get_user_is_active(detail, "wework"))
        self.assertFalse(get_user_is_active({"status": True}, "wework"))
        self.assertTrue(get_user_is_active({"status": 1}, "wework"))

    def test_feishu_uses_original_callback_and_requires_known_employee_status(self):
        provider = FeishuProvider()
        provider._client = Mock()
        provider._client.get_user_info_by_code.return_value = {
            "open_id": "ou_offline", "email": "employee@example.invalid",
        }
        provider._client.get_employee.return_value = {
            "open_id": "ou_offline", "status": self.active_feishu,
        }
        ok, _, detail = provider.get_user_detail(self.code, self.callback)
        self.assertTrue(ok)
        provider._client.get_user_info_by_code.assert_called_once_with(self.code, self.callback)
        provider._client.get_employee.assert_called_once_with("ou_offline")
        self.assertTrue(get_user_is_active(detail, "feishu"))
        self.assertFalse(get_user_is_active({"status": {"is_activated": True}}, "feishu"))
        self.assertFalse(get_user_is_active({
            "status": {**self.active_feishu, "is_resigned": True},
        }, "feishu"))

    def test_identifier_uses_fallback_only_when_primary_is_absent(self):
        mapping = get_config().get_dict("oauth.user_identifier_mapping")
        with patch.dict(mapping, {"feishu": {"primary": "email", "fallback": ["userid"]}}):
            self.assertEqual(get_user_identifier({"UserId": "employee"}, "feishu"), (True, "employee"))
            self.assertFalse(get_user_identifier({"email": [], "userid": "employee"}, "feishu")[0])

    def test_identifier_without_mapping_only_accepts_email(self):
        mapping = get_config().get_dict("oauth.user_identifier_mapping")
        with patch.dict(mapping, clear=True):
            for provider in ("ding", "wework", "feishu"):
                with self.subTest(provider=provider):
                    self.assertFalse(get_user_identifier({"mobile": "13800138000"}, provider)[0])
                    self.assertFalse(get_user_identifier({"biz_mail": "employee@example.invalid"}, provider)[0])
                    self.assertEqual(
                        get_user_identifier({"email": "employee@example.invalid"}, provider),
                        (True, "employee@example.invalid"),
                    )


class OAuthCallbackTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch.dict(get_config().get_dict('auth'), {'providers': ['wework'], 'directory_login': False}))

    def _start(self, browser):
        config = browser.get(reverse("auth")).context["oauth_config"]
        return urlsplit(config["redirect_url"]).path, config["state"]

    def test_same_upstream_code_cannot_be_exchanged_under_another_state(self):
        with patch.object(views.provider, "get_user_detail", return_value=(False, None, None)) as exchange:
            first = Client()
            path, state = self._start(first)
            result = first.get(path, {"code": "first-offline-code", "state": state})
            self.assertRedirects(result, "/messages?result=OAUTH_FAILED", fetch_redirect_response=False)

            second = Client()
            path, state = self._start(second)
            result = second.get(path, {"code": "first-offline-code", "state": state})
            self.assertRedirects(result, "/messages?result=INVALID_CODE", fetch_redirect_response=False)
        exchange.assert_called_once()

    def test_state_for_one_callback_path_is_rejected_on_the_other_path(self):
        _, state = self._start(self.client)
        with patch.object(views.provider, "get_user_detail") as exchange:
            result = self.client.get(reverse("unlockAccount"), {
                "code": "offline-oauth-code", "state": state,
            })
        self.assertRedirects(result, "/messages?result=INVALID_STATE", fetch_redirect_response=False)
        exchange.assert_not_called()

    def test_messages_ignores_caller_supplied_button_actions(self):
        response = self.client.get(reverse("messages"), {"button_click": "CALLER_ACTION", "msg": "Result"})
        self.assertContains(response, "Result")
        self.assertNotContains(response, "CALLER_ACTION")
        self.assertEqual(response.context["button_url"], reverse("index"))


class OAuthEntryIsolationTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = get_config()
        shared = {
            'ldap': deepcopy(config.get_dict('ldap')),
            'oauth_providers': deepcopy(config.get_dict('oauth_providers')),
        }
        self.enterContext(patch.dict(config._config, {
            'realms': {
                'employees': {**deepcopy(shared), 'providers': ['ding', 'wework']},
                'vendors': {**deepcopy(shared), 'providers': ['wework']},
            },
        }))

    def test_home_redirect_preserves_the_explicit_realm(self):
        with patch.dict(get_config().get_dict('app'), {'landing_page': 'auth', 'auto_redirect_in_office_clients': False}):
            response = self.client.get(reverse('index'), {'realm': 'vendors'}, HTTP_USER_AGENT='wxwork/5.0')
            self.assertRedirects(response, '/auth?next=serviceCenter&realm=vendors', fetch_redirect_response=False)
            response = self.client.get(reverse('index'), HTTP_USER_AGENT='wxwork/5.0')
            self.assertRedirects(response, '/auth?next=serviceCenter', fetch_redirect_response=False)

    def test_application_tokens_are_reused_only_within_their_realm(self):
        storage = MemoryStorage()
        with (
            patch('utils.oauth.providers.wework_provider.get_token_storage', return_value=storage),
            patch.object(WeWorkProvider, 'get_access_token', side_effect=[
                {'access_token': 'employees-offline-token'},
                {'access_token': 'vendors-offline-token'},
            ]) as acquire,
        ):
            with use_realm('employees'):
                self.assertEqual(WeWorkProvider().access_token(), 'employees-offline-token')
                self.assertEqual(WeWorkProvider().access_token(), 'employees-offline-token')
            with use_realm('vendors'):
                self.assertEqual(WeWorkProvider().access_token(), 'vendors-offline-token')
            with use_realm('employees'):
                self.assertEqual(WeWorkProvider().access_token(), 'employees-offline-token')
        self.assertEqual(acquire.call_count, 2)

    def test_selection_and_callback_bind_realm_and_provider(self):
        menu = self.client.get(reverse('auth'), {'next': 'unlockAccount'}, HTTP_USER_AGENT='DingTalk/7.0')
        self.assertContains(menu, 'provider=ding')
        self.assertNotContains(menu, 'provider=wework')
        menu = self.client.get(reverse('auth'), {'next': 'unlockAccount'}, HTTP_USER_AGENT='wxwork/5.0')
        self.assertContains(menu, 'realm=vendors')
        denied = self.client.get(reverse('auth'), {'realm': 'vendors', 'provider': 'ding'})
        self.assertRedirects(denied, '/messages?result=INVALID_STATE', fetch_redirect_response=False)

        start = self.client.get(reverse('auth'), {
            'realm': 'employees', 'provider': 'ding', 'next': 'unlockAccount',
        })
        oauth_config = start.context['oauth_config']
        callback = urlsplit(oauth_config['redirect_url'])
        self.assertEqual(parse_qs(callback.query)['entry'], ['employees.ding'])
        data = {'code': 'offline-ding-code', 'state': oauth_config['state']}

        directory = MagicMock()
        directory.__enter__.return_value = directory

        def resolve(user, *, mail):
            self.assertEqual(current_realm(), 'employees')
            self.assertEqual(mail, 'employee@example.invalid')
            return {'username': user, 'stable_id': 'employees-employee'}

        directory.resolve_identity.side_effect = resolve
        profile = {'userid': 'employee', 'active': True, 'email': 'employee@example.invalid'}
        with patch.object(DingTalkProvider, 'get_user_detail', return_value=(True, 'employee', profile)) as exchange:
            wrong = self.client.get(callback.path, {**data, 'entry': 'employees.wework'})
            self.assertRedirects(wrong, '/messages?result=INVALID_STATE', fetch_redirect_response=False)
            exchange.assert_not_called()

            with patch.object(LDAPFactory, 'create_adapter', return_value=directory):
                success = self.client.get(callback.path, {
                    **data, 'entry': 'employees.ding', 'realm': 'vendors', 'provider': 'wework',
                })
            self.assertRedirects(success, reverse('unlockAccount'), fetch_redirect_response=False)
        exchange.assert_called_once_with(data['code'], oauth_config['redirect_url'])
        grant = SessionManager.get_authorization(success.wsgi_request)
        self.assertEqual((grant['realm'], grant['provider']), ('employees', 'ding'))
        with use_realm('vendors'):
            self.assertIsNone(SessionManager.get_authorization(success.wsgi_request))


class AuthorizationTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.factory = RequestFactory()

    def _request(self, session_key=None):
        request = self.factory.get("/", HTTP_USER_AGENT="Offline client")
        request.session = SessionStore(session_key)
        return request

    def test_only_one_request_can_consume_a_grant(self):
        request = self._request()
        SessionManager.bind_oauth_identity(request, "employee", "directory-id", "provider-id", {})
        request.session.save()
        session_key = request.session.session_key
        code = SessionManager.get_authorization(request)["code"]
        barrier = Barrier(2)
        verify = SessionManager.verify_auth_code

        def verify_together(*args):
            result = verify(*args)
            barrier.wait(timeout=5)
            return result

        def submit():
            return SessionManager.consume_authorization(self._request(session_key), "employee", code)

        with patch.object(SessionManager, "verify_auth_code", side_effect=verify_together):
            with ThreadPoolExecutor(max_workers=2) as workers:
                futures = [workers.submit(submit), workers.submit(submit)]
                self.assertEqual(sorted(future.result(timeout=10) for future in futures), [False, True])
        self.assertIsNone(SessionManager.get_authorization(self._request(session_key)))

    @override_settings(TRUST_PROXY_HEADERS=True)
    def test_grant_preserves_strict_ip_and_user_agent_checks(self):
        request = self._request()
        request.META["HTTP_X_REAL_IP"] = "192.0.2.2"
        with patch.dict(get_config().get("security.session"), {"strict_ip_check": True}):
            SessionManager.bind_oauth_identity(request, "employee", "directory-id", "provider-id", {})
            self.assertTrue(SessionManager.verify_identity(request, "employee"))
            request.META["HTTP_X_REAL_IP"] = "192.0.2.3"
            self.assertFalse(SessionManager.verify_identity(request, "employee"))
            request.META["HTTP_X_REAL_IP"] = "192.0.2.2"
            request.META["HTTP_USER_AGENT"] = "Different browser"
            self.assertFalse(SessionManager.verify_identity(request, "employee"))
