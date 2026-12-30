import json
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

from django.conf import settings
from django.core.cache import cache
from django.test import Client, SimpleTestCase
from django.urls import reverse
from requests import Response
from requests.exceptions import ConnectTimeout, ReadTimeout, SSLError

from apps.password_manager.response_handler import SessionManager
from tests.office_fixtures import APPS, APP_TOKEN, EMAIL, SUBJECT, USERNAME, office_http
from utils.config import get_config
from utils.ldap.factory import LDAPFactory
from utils.oauth.providers.wework_provider import WeWorkProvider
from utils.storage.memorystorage import MemoryStorage


MEMBER_ENDPOINT = {
    "wework": "/cgi-bin/user/get",
    "ding": "/topapi/v2/user/get",
    "feishu": f"/open-apis/contact/v3/users/{SUBJECT}",
}


class OfficeProviderFailureTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = get_config()
        self.enterContext(patch.dict(config.get_dict("auth"), {"providers": list(APPS), "directory_login": False}))
        self.enterContext(patch.dict(config.get_dict("oauth_providers"), APPS))
        self.sequence = 0
        self.token_store = MemoryStorage()
        for provider in APPS:
            self.enterContext(patch(
                f"utils.oauth.providers.{provider}_provider.get_token_storage", return_value=self.token_store,
            ))

    def assert_denied(self, provider, expected, *, active=True, alter_member=None):
        self.sequence += 1
        cache.clear()
        self.token_store.clear()
        browser = Client(enforce_csrf_checks=True)
        self.assertEqual(browser.get(reverse("index")).status_code, 200)
        self.assertContains(browser.get(reverse("changePassword")), 'name="csrfmiddlewaretoken"')
        start = browser.get(reverse("auth"), {"provider": provider})
        oauth = start.context["oauth_config"]
        callback = urlsplit(oauth["redirect_url"])
        code = f"office-{provider}-failed-{self.sequence}"
        query = {**dict(parse_qsl(callback.query)), "code": code, "state": oauth["state"]}
        fixture_send = office_http(provider, code, EMAIL, active, oauth["redirect_url"])
        paths = []

        def transmit(_adapter, request, **_kwargs):
            path = urlsplit(request.url).path
            paths.append(path)
            response = fixture_send(None, request)
            if alter_member and path == MEMBER_ENDPOINT[provider]:
                alter_member(response)
            response._content_consumed = True
            return response

        with (
            patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=transmit),
            patch.object(LDAPFactory, "create_adapter") as directory,
        ):
            response = browser.get(callback.path, query)
            self.assertRedirects(response, f"/messages?result={expected}", fetch_redirect_response=False)
            self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, browser.session)
            for endpoint in ("api_reset_password", "api_unlock_account"):
                rejected = browser.post(reverse(endpoint), {
                    "username": USERNAME, "code": code,
                    "new_password": "Sample!Office7", "confirm_password": "Sample!Office7",
                }, HTTP_X_CSRFTOKEN=browser.cookies[settings.CSRF_COOKIE_NAME].value).json()
                self.assertFalse(rejected["success"], rejected)
                self.assertEqual(rejected["error_code"], "UNAUTHORIZED")
            directory.assert_not_called()
        self.assertEqual(paths.count(MEMBER_ENDPOINT[provider]), 1)
        return paths

    def test_network_and_tls_errors_cannot_issue_local_authorization(self):
        errors = {"wework": ConnectTimeout, "ding": ReadTimeout, "feishu": SSLError}
        for provider, error_type in errors.items():
            with self.subTest(provider=provider):
                def abort(_response):
                    raise error_type("offline transport failure")

                paths = self.assert_denied(provider, "OAUTH_FAILED", alter_member=abort)
                self.assertEqual(paths[-1], MEMBER_ENDPOINT[provider])

    def test_http_error_with_success_shaped_json_cannot_authorize(self):
        def unavailable(response):
            response.status_code = 503

        for provider in APPS:
            with self.subTest(provider=provider):
                self.assert_denied(provider, "OAUTH_FAILED", alter_member=unavailable)

    def test_backend_redirect_is_rejected_without_following_location(self):
        def redirect(response):
            response.status_code = 307
            response.headers["Location"] = "https://unexpected.example.invalid/redirected"

        for provider in APPS:
            with self.subTest(provider=provider):
                paths = self.assert_denied(provider, "OAUTH_FAILED", alter_member=redirect)
                self.assertNotIn("/redirected", paths)
                self.assertEqual(paths[-1], MEMBER_ENDPOINT[provider])

    def test_rejected_or_malformed_platform_responses_cannot_authorize(self):
        for provider in APPS:
            for platform_status in (403, False, None):
                with self.subTest(provider=provider, platform_status=platform_status):
                    def reject(response):
                        if platform_status is None:
                            response._content = b"<html>Invalid response</html>"
                            return
                        payload = response.json()
                        status_field = "code" if provider == "feishu" else "errcode"
                        payload[status_field] = platform_status
                        response._content = json.dumps(payload).encode()

                    self.assert_denied(provider, "OAUTH_FAILED", alter_member=reject)

    def test_resigned_or_disabled_employee_cannot_authorize(self):
        for provider in APPS:
            with self.subTest(provider=provider):
                self.assert_denied(provider, "EMPLOYEE_INACTIVE", active=False)

    def test_missing_employee_status_cannot_authorize(self):
        for provider in APPS:
            with self.subTest(provider=provider):
                def hide_status(response):
                    payload = response.json()
                    if provider == "ding":
                        del payload["result"]["active"]
                    elif provider == "feishu":
                        del payload["data"]["user"]["status"]
                    else:
                        del payload["status"]
                    response._content = json.dumps(payload).encode()

                self.assert_denied(provider, "EMPLOYEE_INACTIVE", alter_member=hide_status)

    def test_wework_refreshes_an_expired_app_token_once(self):
        stale_token = "office-provider-expired-token"
        for second_status in (0, 42001):
            with self.subTest(second_status=second_status):
                self.token_store.clear()
                requests_sent = []
                replies = iter([
                    {"errcode": 0, "access_token": stale_token},
                    {"errcode": 42001},
                    {"errcode": 0, "access_token": APP_TOKEN},
                    {"errcode": second_status, "UserId": SUBJECT},
                ])

                def transmit(_adapter, request, **_kwargs):
                    url = urlsplit(request.url)
                    self.assertEqual(url.netloc, "qyapi.weixin.qq.com")
                    requests_sent.append((url.path, dict(parse_qsl(url.query)).get("access_token")))
                    response = Response()
                    response.status_code = 200
                    response.url = request.url
                    response.request = request
                    response._content = json.dumps(next(replies)).encode()
                    response._content_consumed = True
                    return response

                with patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=transmit):
                    result = WeWorkProvider().get_user_id_by_code("offline-wework-code")
                self.assertEqual(result, (True, SUBJECT) if second_status == 0 else (False, None))
                self.assertEqual(requests_sent, [
                    ("/cgi-bin/gettoken", None),
                    ("/cgi-bin/auth/getuserinfo", stale_token),
                    ("/cgi-bin/gettoken", None),
                    ("/cgi-bin/auth/getuserinfo", APP_TOKEN),
                ])
