"""Exercise corporate OAuth providers against a temporary OpenLDAP directory."""

import json
import re
import sys
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

from tests.lab.openldap import HOST
from tests.lab.openldap_integration import OpenLDAPLabTestCase, post_form
from tests.office_fixtures import (
    APPS, APP_TOKEN, EMAIL, SUBJECT, TICKET, USERNAME, USER_TOKEN, Endpoint, office_http, office_routes,
)


def exercise_portal():
    from django.conf import settings
    from django.test import Client
    from django.urls import reverse

    inputs = json.load(sys.stdin)
    provider = inputs["provider"]
    password = inputs["new_password"]
    fields = {"username": USERNAME, "new_password": password, "confirm_password": password}
    unexpected_http = AssertionError("Unexpected outbound HTTP outside an office OAuth callback")

    with patch("requests.sessions.Session.send", autospec=True, side_effect=unexpected_http) as transport:
        from config.wsgi import application

        from apps.password_manager.response_handler import SessionManager
        from utils.ldap.factory import LDAPFactory

        assert callable(application) and settings.LDAP_STARTUP_CHECK_MODE == "strict"
        for email, active, rejection in (
            (f"{USERNAME}@other.invalid", True, "ACCOUNT_NOT_FOUND"),
            (EMAIL, False, "EMPLOYEE_INACTIVE"),
            (EMAIL, True, ""),
        ):
            browser = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
            assert browser.get(reverse("changePassword"), secure=True).status_code == 200
            page = browser.get(reverse("auth"), {"provider": provider}, secure=True)
            assert page.status_code == 200, (provider, page.status_code)
            oauth = json.loads(re.search(
                rb'<script id="oauth-config" type="application/json">(.*?)</script>', page.content,
            )[1])
            assert oauth["provider_type"] == provider
            callback = urlsplit(oauth["redirect_url"])
            code = f"offline-{provider}-{rejection or 'accepted'}"
            query = {**dict(parse_qsl(callback.query)), "code": code, "state": oauth["state"]}
            transport.side_effect = office_http(provider, code, email, active, oauth["redirect_url"])
            response = browser.get(callback.path, query, secure=True)
            transport.side_effect = unexpected_http
            assert response.status_code == 302 and code not in response.url, provider

            if rejection:
                assert response.url == f"{reverse('messages')}?result={rejection}", (provider, response.url)
                assert SessionManager.OAUTH_AUTH_SESSION_KEY not in browser.session
                denied = post_form(browser, "api_reset_password", {**fields, "code": code})
                assert denied["success"] is False and denied["error_code"] == "UNAUTHORIZED", denied.get("error_code")
                with LDAPFactory.create_adapter() as adapter:
                    assert adapter.authenticate(USERNAME, inputs["old_password"])[0] is True, provider
                continue

            assert response.url == reverse("resetPassword"), (provider, response.url)
            form = browser.get(response.url, secure=True)
            assert form.status_code == 200
            local_code = re.search(rb'name="code" value="([A-Za-z0-9_-]+)"', form.content)[1].decode()
            grant = browser.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
            assert (grant["provider"], grant["stable_id"]) == (provider, inputs["stable_id"])
            assert local_code == grant["code"] and local_code != code
            result = post_form(browser, "api_reset_password", {**fields, "code": local_code})
            assert result["success"] is True and result["data"]["authorization_consumed"] is True, result.get("error_code")


class OfficePortalOpenLDAPTests(OpenLDAPLabTestCase):
    def exercise_provider(self, provider):
        dn, old = self.person(USERNAME, mail=EMAIL)
        new = self.form_password()
        self.assertTrue(self.binds(dn, old))

        def configure(config):
            self.production_ldap(self.lab, config["ldap"])
            config["auth"].update(provider=provider, providers=[provider])
            config["oauth_providers"][provider] = APPS[provider].copy()

        self.run_production(
            self.production_environment(configure),
            "-c", "from tests.lab.office_portal import exercise_portal\nexercise_portal()",
            input=json.dumps({
                "provider": provider, "stable_id": self.lab.attribute(dn, "entryUUID")[0].decode(),
                "old_password": old, "new_password": new,
            }),
        )
        self.assertTrue(self.binds(dn, new))
        self.assertFalse(self.binds(dn, old))

    def test_wework_private_email_and_member_status(self):
        self.exercise_provider("wework")

    def test_ding_employee_email_and_activation(self):
        self.exercise_provider("ding")

    def test_feishu_employee_email_and_resignation(self):
        self.exercise_provider("feishu")
