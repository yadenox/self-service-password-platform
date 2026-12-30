from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache
from django.test import Client, SimpleTestCase
from django.urls import reverse

from apps.password_manager import views
from utils.config import get_config
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.factory import LDAPFactory
from utils.sms import SMSFactory


class PasswordWorkflowTests(SimpleTestCase):
    upstream_code = "offline-upstream-authorization"
    username = "workflow-employee"
    mobile = "13800138000"
    password = "  Sample!Pass7  "
    identity = {
        "username": username,
        "dn": "cn=workflow-employee,ou=employees,dc=example,dc=invalid",
        "stable_id": "fixture-object-01",
    }

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.browser = Client(enforce_csrf_checks=True)
        config = get_config()
        self.enterContext(patch.dict(config.get_dict('auth'), {'providers': ['wework'], 'directory_login': False}))
        self.enterContext(patch.dict(config.get("sms"), {"enabled": True}))
        self.enterContext(patch.dict(config.get("sms.mobile_mapping"), {
            "sources": [{"type": "oauth", "field": "mobile"}],
        }))

        self.employee = {
            "userid": "fixture-oauth-employee",
            "email": f"{self.username}@example.invalid",
            "status": 1,
            "mobile": self.mobile,
        }
        self.exchange = self.enterContext(patch.object(
            views.provider, "get_user_detail", return_value=(True, self.employee["userid"], self.employee),
        ))

        self.directory = MagicMock()
        self.directory.__enter__.return_value = self.directory
        self.directory.resolve_identity.return_value = self.identity.copy()
        self.directory.reset_password.return_value = (True, "Reset")
        self.directory.unlock_account.return_value = (True, "Unlocked")
        self.enterContext(patch.object(LDAPFactory, "create_adapter", return_value=self.directory))

        sms_provider = self.enterContext(patch.object(SMSFactory, "get_current_provider")).return_value
        self.send_sms = sms_provider.send_verification_code
        self.send_sms.return_value = (True, "fixture-message")

    def start_oauth(self, page="resetPassword", upstream_code=None):
        response = self.browser.get(reverse("auth"), {"next": page})
        self.assertEqual(response.status_code, 200)
        oauth_config = response.context["oauth_config"]
        self.assertTrue(oauth_config["state"])
        return urlsplit(oauth_config["redirect_url"]).path, {
            "code": upstream_code or self.upstream_code,
            "state": oauth_config["state"],
        }

    def read_grant(self, response, page):
        upstream_code = response.wsgi_request.GET["code"]
        self.assertRedirects(response, reverse(page), fetch_redirect_response=False)
        self.assertNotIn(upstream_code, response.headers["Location"])
        self.assertNotIn(upstream_code.encode(), response.content)

        form = self.browser.get(response.headers["Location"])
        self.assertNotContains(form, upstream_code)
        self.assertEqual(form.context["username"], self.username)
        self.assertTrue(form.context["code"])
        self.assertNotEqual(form.context["code"], upstream_code)
        self.assertTrue(form.context["enable_sms_verification"])
        return {"username": self.username, "code": form.context["code"]}

    def authenticate(self, page="resetPassword", upstream_code=None):
        path, params = self.start_oauth(page, upstream_code)
        return self.read_grant(self.browser.get(path, params), page)

    def post(self, route, data):
        token = self.browser.cookies[settings.CSRF_COOKIE_NAME].value
        return self.browser.post(reverse(route), data, HTTP_X_CSRFTOKEN=token).json()

    def send_verification_code(self, grant):
        result = self.post("send_sms_code", grant)
        self.assertTrue(result["success"], result)
        sent = self.send_sms.call_args.kwargs
        self.assertEqual(sent["mobile"], self.mobile)
        code = sent["code"]
        self.assertNotIn(self.mobile, result["data"]["mobile"])
        self.assertNotIn(code, str(result))
        return code

    def verify_sms(self, grant, code):
        return self.post("send_sms_verify", {**grant, "sms_code": code})

    def reset_params(self, grant):
        return {**grant, "new_password": self.password, "confirm_password": self.password}

    def assert_no_directory_writes(self):
        self.directory.reset_password.assert_not_called()
        self.directory.unlock_account.assert_not_called()
        self.directory.change_password.assert_not_called()

    def assert_rejected_callback(self, response):
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.headers["Location"]).path, reverse("messages"))
        self.assertNotIn(self.upstream_code, response.headers["Location"])

    def test_reset_requires_csrf_and_sms_then_consumes_the_grant(self):
        grant = self.authenticate()
        data = self.reset_params(grant)
        self.assertTrue(self.post("api_auth_status", grant)["success"])

        missing_csrf = self.browser.post(reverse("api_reset_password"), data)
        self.assertEqual(missing_csrf.status_code, 403)
        missing_sms = self.post("api_reset_password", data)
        self.assertFalse(missing_sms["success"], missing_sms)
        self.assertEqual(missing_sms["error_code"], "SMS_NOT_VERIFIED")
        self.assert_no_directory_writes()

        sms = self.verify_sms(grant, self.send_verification_code(grant))
        self.assertTrue(sms["success"], sms)
        result = self.post("api_reset_password", data)
        self.assertTrue(result["success"], result)
        self.assertTrue(result["data"]["authorization_consumed"])
        self.assertEqual(result["data"]["unlock_status"], "unlocked")

        self.assertFalse(self.post("api_auth_status", grant)["success"])
        self.assertFalse(self.post("api_reset_password", data)["success"])
        self.assertFalse(self.post("api_unlock_account", grant)["success"])
        self.directory.reset_password.assert_called_once_with(self.username, self.password)
        self.directory.unlock_account.assert_called_once_with(self.username)

    def unlock_then_read(self, *, not_locked=False):
        if not_locked:
            from utils.ldap.adapter import ACCOUNT_NOT_LOCKED_MESSAGE
            self.directory.unlock_account.return_value = (True, ACCOUNT_NOT_LOCKED_MESSAGE)
        grant = self.authenticate("unlockAccount")
        expires = self.browser.session['_oauth_auth']['expires_at']
        self.assertTrue(self.verify_sms(grant, self.send_verification_code(grant))['success'])
        result = self.post('api_unlock_account', grant)
        self.assertTrue(result['data']['authorization_consumed'])
        self.assertTrue(result['data']['identity_retained'])
        self.assertEqual(result['data']['unlock_status'], 'not_locked' if not_locked else 'unlocked')
        session = self.browser.session
        retained = session['_oauth_auth']
        self.assertEqual(retained['expires_at'], expires)
        self.assertNotEqual(retained['code'], grant['code'])
        self.assertNotIn('_oauth_sms', session)
        self.assertNotIn('user_info', retained)
        page = self.browser.get(reverse('serviceCenter'))
        self.assertTrue(page.context['authenticated'])
        self.assertEqual(page.context['employee_links']['reset']['url'], reverse('resetPassword'))
        readonly = {'username': self.username, 'code': retained['code']}
        self.assertTrue(self.post('api_auth_status', readonly)['success'])
        for old in (grant, readonly):
            self.assertFalse(self.post('api_reset_password', self.reset_params(old))['success'])
            self.assertFalse(self.post('api_unlock_account', old)['success'])
        self.directory.unlock_account.assert_called_once()
        self.directory.reset_password.assert_not_called()
        return expires

    def continue_reset(self):
        start = self.browser.get(reverse('resetPassword'))
        self.assertEqual(start.status_code, 302)
        self.assertEqual(urlsplit(start.url).scheme, 'https')
        self.assertEqual(start['Referrer-Policy'], 'no-referrer')
        pending = self.browser.session['_oauth_state']
        return self.browser.get(urlsplit(pending['redirect_uri']).path,
                                {'code': 'second-upstream-code', 'state': pending['state']})

    def test_not_locked_keeps_identity_and_reset_needs_a_new_scoped_grant(self):
        expires = self.unlock_then_read(not_locked=True)
        fresh = self.read_grant(self.continue_reset(), 'resetPassword')
        self.assertEqual(self.browser.session['_oauth_auth']['expires_at'], expires)
        self.assertEqual(self.post('api_reset_password', self.reset_params(fresh))['error_code'], 'SMS_NOT_VERIFIED')
        self.assertEqual(self.post('send_sms_code', fresh)['error_code'], 'SMS_RATE_LIMITED')
        with patch.object(views.SMSCodeManager, 'reserve_send', return_value=0):
            self.assertTrue(self.verify_sms(fresh, self.send_verification_code(fresh))['success'])
        self.assertFalse(self.post('api_unlock_account', fresh)['success'])
        self.assertTrue(self.post('api_reset_password', self.reset_params(fresh))['success'])
        self.assertNotIn('_oauth_auth', self.browser.session)

    def test_change_after_unlock_ends_employee_session(self):
        self.unlock_then_read()
        self.directory.change_password.return_value = (True, 'changed')
        changed = self.post('api_change_password', self.reset_params({
            'username': self.username, 'old_password': 'old-password',
        }))
        self.assertTrue(changed['success'], changed)
        self.assertNotIn('_oauth_auth', self.browser.session)

    def test_unlock_continuation_rejects_replaced_directory_object(self):
        self.unlock_then_read()
        self.directory.resolve_identity.return_value = dict(self.identity, stable_id='another')
        self.assert_rejected_callback(self.continue_reset())
        self.assertNotIn('_oauth_auth', self.browser.session)

    def test_retained_identity_allows_history_but_security_needs_authentication(self):
        self.unlock_then_read()
        with patch('apps.password_manager.portal._history_entries', return_value=[]):
            self.assertEqual(self.browser.get(reverse('history')).status_code, 200)
        security = self.browser.get(reverse('security'))
        self.assertEqual(urlsplit(security.url).path, reverse('auth'))
        self.assertIn('next=security', security.url)

    def test_unlock_still_succeeds_if_read_grant_cannot_be_saved(self):
        grant = self.authenticate('unlockAccount')
        self.assertTrue(self.verify_sms(grant, self.send_verification_code(grant))['success'])
        original = cache.add

        def unavailable(key, *args, **kwargs):
            if key.startswith('password_manager:oauth_grant:'):
                raise ConnectionError
            return original(key, *args, **kwargs)

        with patch.object(cache, 'add', side_effect=unavailable):
            result = self.post('api_unlock_account', grant)
        self.assertTrue(result['success'], result)
        self.assertNotIn('identity_retained', result['data'])
        self.assertNotIn('_oauth_auth', self.browser.session)
        self.directory.unlock_account.assert_called_once()

    def test_unlock_does_not_extend_the_original_deadline(self):
        deadline = self.unlock_then_read()
        with patch('apps.password_manager.response_handler.time.time', return_value=deadline + 1):
            self.assertFalse(self.browser.get(reverse('serviceCenter')).context['authenticated'])

    def test_unlock_uses_the_requested_page_and_consumes_the_same_grant(self):
        grant = self.authenticate("unlockAccount")
        self.assertTrue(self.verify_sms(grant, self.send_verification_code(grant))["success"])

        result = self.post("api_unlock_account", grant)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["unlock_status"], "unlocked")
        self.assertTrue(result["data"]["authorization_consumed"])

        self.assertFalse(self.post("api_reset_password", self.reset_params(grant))["success"])
        self.directory.unlock_account.assert_called_once_with(self.username)
        self.directory.reset_password.assert_not_called()

    def test_callback_state_belongs_to_initiating_browser_and_is_single_use(self):
        path, params = self.start_oauth()
        another_browser = Client(enforce_csrf_checks=True)

        self.assert_rejected_callback(another_browser.get(path, params))
        self.exchange.assert_not_called()
        self.directory.resolve_identity.assert_not_called()

        callback = self.browser.get(path, params)
        self.read_grant(callback, "resetPassword")
        self.assert_rejected_callback(self.browser.get(path, params))
        self.exchange.assert_called_once()
        self.directory.resolve_identity.assert_called_once_with(self.username, mail=self.employee["email"])
        self.assert_no_directory_writes()

    def test_verified_sms_state_does_not_transfer_to_new_authorization(self):
        first_grant = self.authenticate()
        first_sms = self.send_verification_code(first_grant)
        self.assertTrue(self.verify_sms(first_grant, first_sms)["success"])
        self.assertFalse(self.verify_sms(first_grant, first_sms)["success"])

        second_grant = self.authenticate(upstream_code="offline-second-upstream-authorization")
        self.assertNotEqual(first_grant["code"], second_grant["code"])
        self.assertFalse(self.verify_sms(second_grant, first_sms)["success"])
        self.assertFalse(self.post("api_unlock_account", first_grant)["success"])
        self.assertFalse(self.post("api_unlock_account", second_grant)["success"])
        self.assert_no_directory_writes()

    def test_pending_sms_challenge_does_not_transfer_to_new_authorization(self):
        first_grant = self.authenticate()
        first_sms = self.send_verification_code(first_grant)

        second_grant = self.authenticate(upstream_code="offline-second-upstream-authorization")
        self.assertFalse(self.verify_sms(second_grant, first_sms)["success"])
        self.assertFalse(self.post("api_reset_password", self.reset_params(second_grant))["success"])
        self.assert_no_directory_writes()

    def test_directory_object_change_after_oauth_prevents_writes(self):
        grant = self.authenticate()
        self.assertTrue(self.verify_sms(grant, self.send_verification_code(grant))["success"])
        self.directory.resolve_identity.return_value = {**self.identity, "stable_id": "fixture-object-02"}

        result = self.post("api_reset_password", self.reset_params(grant))
        self.assertFalse(result["success"], result)
        self.assertEqual(result["error_code"], "DIRECTORY_IDENTITY_CHANGED")
        self.assert_no_directory_writes()

    def test_unlock_failure_after_reset_reports_partial_success_and_consumes_grant(self):
        grant = self.authenticate()
        self.assertTrue(self.verify_sms(grant, self.send_verification_code(grant))["success"])
        self.directory.unlock_account.side_effect = LDAPException(LDAPErrorCode.MODIFY_FAILED)

        data = self.reset_params(grant)
        result = self.post("api_reset_password", data)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["unlock_status"], "failed")
        self.assertTrue(result["data"]["authorization_consumed"])
        self.assertFalse(self.post("api_reset_password", data)["success"])
        self.directory.reset_password.assert_called_once_with(self.username, self.password)
        self.directory.unlock_account.assert_called_once_with(self.username)
