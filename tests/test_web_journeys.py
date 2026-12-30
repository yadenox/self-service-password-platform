import re
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qsl, urlsplit

import pyotp
from cryptography.fernet import Fernet
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.control.factor_models import TotpEnrollment
from apps.password_manager.factors import _encrypt_secret
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.realms import current_realm
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.factory import LDAPFactory
from utils.oauth.providers.wework_provider import WeWorkProvider


class WebJourneysTests(TestCase):
    username = "web-employee"
    email = "web-employee@example.invalid"
    old_password = "  Current!Fixture7  "
    new_password = "  Updated!Fixture8  "
    expires_at = datetime(2030, 2, 1, 9, 30, tzinfo=timezone.utc)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.browser = Client(enforce_csrf_checks=True)
        config = get_config()
        self.data = deepcopy(config.to_dict())
        auth = self.data["auth"]
        auth.update(provider="", providers=[])
        auth.pop("directory_login", None)
        self.data["sms"]["enabled"] = False
        self.data["recovery"] = {"reset": ["email"], "unlock": [], "directory": {"email_attribute": "mail"}}
        self.enterContext(patch.object(config, "_config", self.data))
        config.validate()

        self.directory = self.directory_double("directory-object-01")
        self.directories = {"default": self.directory}
        self.factory = self.enterContext(patch.object(
            LDAPFactory, "create_adapter", side_effect=lambda *args, **kwargs: self.directories[current_realm()],
        ))

    def directory_double(self, stable_id, *, locked=True, password=None):
        adapter = MagicMock()
        adapter.__enter__.return_value = adapter
        adapter.resolve_identity.side_effect = lambda username, **kwargs: self.resolve(username, stable_id)
        expected_password = self.old_password if password is None else password
        adapter.authenticate.side_effect = lambda username, submitted: (
            username == self.username and submitted == expected_password, "Credentials checked",
        )
        adapter.get_unique_recovery_contact.side_effect = lambda username, attribute, canonicalize: (
            canonicalize(self.email)[0] if (username, attribute) == (self.username, "mail") else None
        )
        adapter.get_account_status.return_value = (True, {
            "locked": locked, "password_expired": False, "password_expiry_known": True,
            "password_expires_at": self.expires_at,
        })
        adapter.connection_info.return_value = {"role": "primary"}
        adapter.is_account_locked.return_value = (True, locked)
        adapter.reset_password.return_value = (True, "Reset")
        adapter.unlock_account.return_value = (True, "Unlocked")
        return adapter

    def resolve(self, username, stable_id):
        if username != self.username:
            raise LDAPException(LDAPErrorCode.ACCOUNT_NOT_FOUND)
        return {
            "username": self.username, "stable_id": stable_id,
            "dn": f"uid={self.username},ou=staff,dc=example,dc=invalid",
        }

    def post(self, browser, url, fields):
        token = browser.cookies[settings.CSRF_COOKIE_NAME].value
        return browser.post(url, fields, HTTP_X_CSRFTOKEN=token)

    def login(self, browser, realm=None, *, password=None):
        login_url = reverse("login")
        selection = {"realm": realm} if realm else {}
        page = browser.get(login_url, selection)
        self.assertContains(page, 'name="password"')
        self.assertContains(page, 'name="csrfmiddlewaretoken"')
        result = self.post(browser, login_url, {
            "username": self.username, "password": self.old_password if password is None else password, **selection,
        })
        self.assertRedirects(result, reverse("serviceCenter"), fetch_redirect_response=False)
        center = browser.get(result.url)
        self.assertContains(center, self.username)
        self.assertEqual(center.context["username"], self.username)
        return {"username": self.username, "code": center.context["code"]}

    def reset_fields(self, grant):
        return {**grant, "new_password": self.new_password, "confirm_password": self.new_password}

    def assert_no_directory_writes(self):
        for adapter in self.directories.values():
            adapter.reset_password.assert_not_called()
            adapter.unlock_account.assert_not_called()
            adapter.change_password.assert_not_called()

    def test_pure_web_login_reads_only_own_directory_account(self):
        status_url = reverse("api_account_status")
        login_url = reverse("login")
        self.assertEqual(self.browser.get(status_url).status_code, 403)
        fields = {"username": self.username, "password": self.old_password}
        self.assertEqual(self.browser.post(login_url, fields).status_code, 403)
        auth = self.browser.get(reverse("auth"), {"next": "serviceCenter"})
        self.assertEqual(auth.status_code, 302)
        self.assertEqual(urlsplit(auth.url).path, login_url)
        self.factory.assert_not_called()

        grant = self.login(self.browser)
        self.directory.authenticate.assert_called_once_with(self.username, self.old_password)
        account = self.browser.get(status_url, {"username": "another-employee"})
        self.assertEqual(account.status_code, 200)
        self.assertTrue(account.json()["data"]["locked"])
        self.assertEqual(account.json()["data"]["password_expires_at"], self.expires_at.isoformat())
        self.directory.get_account_status.assert_called_once_with(
            self.username, include_display_name=True, include_upn=False,
        )
        self.assertEqual(self.factory.call_args.kwargs, {"read_only": True})

        denied_reset = self.post(self.browser, reverse("api_reset_password"), self.reset_fields(grant)).json()
        denied_unlock = self.post(self.browser, reverse("api_unlock_account"), grant).json()
        self.assertEqual(denied_reset.get("error_code"), "UNAUTHORIZED")
        self.assertEqual(denied_unlock.get("error_code"), "UNAUTHORIZED")
        self.assert_no_directory_writes()
        self.assertEqual(self.browser.get(status_url).status_code, 200)

        logout = self.post(self.browser, reverse("logout"), {})
        self.assertRedirects(logout, reverse("serviceCenter"), fetch_redirect_response=False)
        self.assertEqual(self.browser.get(status_url).status_code, 403)

    def test_independent_email_recovery_grants_a_single_reset(self):
        proof = self.start_email_recovery()
        verify_url = reverse("verify")
        self.assert_no_directory_writes()
        self.assertEqual(self.browser.post(verify_url, proof).status_code, 403)
        changed_intent = self.post(self.browser, verify_url, {**proof, "operation": "unlock"})
        self.assertEqual(changed_intent.status_code, 400)
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, self.browser.session)

        accepted = self.post(self.browser, verify_url, proof)
        self.assertRedirects(accepted, reverse("resetPassword"), fetch_redirect_response=False)
        form = self.browser.get(accepted.url)
        self.assertContains(form, 'name="new_password"')
        grant = {"username": form.context["username"], "code": form.context["code"]}
        self.assertEqual(grant["username"], self.username)
        self.assertTrue(grant["code"])

        wrong_operation = self.post(self.browser, reverse("api_unlock_account"), grant).json()
        self.assertEqual(wrong_operation.get("error_code"), "UNAUTHORIZED")
        self.assert_no_directory_writes()

        reset_url = reverse("api_reset_password")
        reset = self.post(self.browser, reset_url, self.reset_fields(grant)).json()
        self.assertTrue(reset["success"], reset)
        self.assertTrue(reset["data"]["authorization_consumed"])
        replay = self.post(self.browser, reset_url, self.reset_fields(grant)).json()
        self.assertFalse(replay["success"], replay)
        self.post(self.browser, verify_url, proof)
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, self.browser.session)
        self.directory.reset_password.assert_called_once_with(self.username, self.new_password)
        self.directory.unlock_account.assert_not_called()
        self.directory.authenticate.assert_not_called()

    def start_email_recovery(self):
        recovery = self.browser.get(reverse("forgot_password"), follow=True)
        self.assertContains(recovery, 'name="username"')
        recover_url = recovery.context["recover_url"]
        self.assertEqual(urlsplit(recover_url).path, reverse("recover"))
        self.assertEqual(self.browser.post(recover_url, {"username": self.username}).status_code, 403)

        start = self.post(self.browser, recover_url, {"username": self.username})
        verify_url = reverse("verify")
        self.assertRedirects(start, verify_url, fetch_redirect_response=False)
        page = self.browser.get(start.url)
        self.assertContains(page, 'name="response"')
        step = page.context["step"]
        self.assertTrue(step)
        message, = mail.outbox
        self.assertEqual(message.to, [self.email])
        otp = re.search(r"\b[0-9]{6}\b", message.body).group()
        return {"step": step, "response": otp}

    @override_settings(CONTROL_ENABLED=True)
    def test_recovery_with_email_and_totp_waits_for_both_factors(self):
        self.data["recovery"]["reset"] = ["email", "totp"]
        self.data["mfa"] = {"totp": {"fernet_key": Fernet.generate_key().decode()}}
        identity = {"realm": "default", "stable_id": "directory-object-01"}
        secret = pyotp.random_base32()
        enrollment = TotpEnrollment.objects.create(
            **identity, encrypted_secret=_encrypt_secret(identity, secret), last_time_step=-1,
        )

        proof = self.start_email_recovery()
        verify_url = reverse("verify")
        pending = self.post(self.browser, verify_url, proof)
        self.assertRedirects(pending, verify_url, fetch_redirect_response=False)
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, self.browser.session)
        self.assert_no_directory_writes()

        page = self.browser.get(pending.url)
        self.assertContains(page, 'name="response"')
        accepted = self.post(self.browser, verify_url, {
            "step": page.context["step"], "response": pyotp.TOTP(secret).now(),
        })
        self.assertRedirects(accepted, reverse("resetPassword"), fetch_redirect_response=False)
        grant = self.browser.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        self.assertEqual(grant["methods"], ["email", "totp"])
        enrollment.refresh_from_db()
        self.assertGreaterEqual(enrollment.last_time_step, 0)
        self.assert_no_directory_writes()

    def test_explicit_directory_login_can_coexist_with_wework(self):
        self.data["auth"].update(provider="wework", providers=["wework"], directory_login=True)
        self.login(self.browser)
        direct = self.browser.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        self.assertEqual(direct["provider"], "directory")

        office_browser = Client(enforce_csrf_checks=True)
        page = office_browser.get(reverse("auth"), {"provider": "wework", "next": "serviceCenter"})
        self.assertEqual(page.status_code, 200)
        config = page.context["oauth_config"]
        callback = urlsplit(config["redirect_url"])
        fields = dict(parse_qsl(callback.query))
        fields.update(code="offline-office-code", state=config["state"])
        with patch.object(WeWorkProvider, "get_user_detail", return_value=(
            True, "offline-office-user", {"email": self.email, "status": 1},
        )) as exchange:
            response = office_browser.get(callback.path, fields)
        self.assertRedirects(response, reverse("serviceCenter"), fetch_redirect_response=False)
        self.assertContains(office_browser.get(response.url), self.username)
        exchange.assert_called_once_with(fields["code"], config["redirect_url"])
        office = office_browser.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        self.assertEqual(office["provider"], "wework")
        self.assertEqual(office["stable_id"], direct["stable_id"])
        self.assert_no_directory_writes()

    def test_selecting_another_realm_requires_its_own_login(self):
        self.data["realms"] = {
            name: {"label": name.title(), "ldap": deepcopy(self.data["ldap"]), "providers": []}
            for name in ("east", "west")
        }
        west_password = "  West!Fixture9  "
        west = self.directory_double("directory-object-02", locked=False, password=west_password)
        self.directories = {"east": self.directory, "west": west}

        east_grant = self.login(self.browser, realm="east")
        status_url = reverse("api_account_status")
        page = self.browser.get(reverse("login"), {"realm": "west"})
        self.assertContains(page, 'name="password"')
        status = self.browser.get(status_url, {"realm": "west"})
        self.assertTrue(status.json()["data"]["locked"])
        west.get_account_status.assert_not_called()
        west.authenticate.assert_not_called()

        denied = self.post(self.browser, reverse("login"), {
            "realm": "west", "username": self.username, "password": self.old_password,
        })
        self.assertEqual(denied.status_code, 401)
        self.assertTrue(self.browser.get(status_url).json()["data"]["locked"])
        west.authenticate.assert_called_once_with(self.username, self.old_password)

        west_grant = self.login(self.browser, realm="west", password=west_password)
        self.assertNotEqual(west_grant["code"], east_grant["code"])
        auth = self.browser.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        self.assertEqual((auth["realm"], auth["stable_id"]), ("west", "directory-object-02"))
        stale = self.post(self.browser, reverse("api_auth_status"), east_grant).json()
        self.assertFalse(stale["success"], stale)
        status = self.browser.get(status_url)
        self.assertFalse(status.json()["data"]["locked"])
        self.assertEqual(west.authenticate.call_count, 2)
        west.authenticate.assert_called_with(self.username, west_password)
        west.get_account_status.assert_called_once_with(
            self.username, include_display_name=True, include_upn=False,
        )
        self.assert_no_directory_writes()
