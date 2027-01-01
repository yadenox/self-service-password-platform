from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import yaml
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.control.permissions import bootstrap_roles, grant_role
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.config_manager import ConfigManager
from utils.config.django_runtime import build_runtime_settings
from utils.config.realms import current_realm, use_realm
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.factory import LDAPFactory


class MockRecoveryFlowTests(TestCase):
    username = "fixture-employee"
    unapproved = "fixture-outsider"
    group_dn = "CN=Recovery Test,OU=Groups,DC=example,DC=invalid"
    base_dn = "OU=Staff,DC=example,DC=invalid"
    origin = "https://testserver"
    console_password = "Synthetic-console-fixture!57"
    new_password = "Spring7!GoodPlan28"
    stable_ids = {
        "test-east": "49cff086-9c17-4c31-94c7-5989de19b860",
        "test-west": "e5c12024-ac02-48f0-917d-967902e120fd",
    }
    unapproved_id = "4a951ed4-cc1c-4b27-ab65-a86719effd73"

    def setUp(self):
        self.load_mock_configuration()
        cache.clear()
        self.addCleanup(cache.clear)
        if hasattr(mail, "outbox"):
            mail.outbox.clear()

        self.directories = {realm: self.directory_double(realm) for realm in self.stable_ids}
        self.enterContext(patch.object(
            LDAPFactory, "create_adapter", side_effect=lambda *args, **kwargs: self.directories[current_realm()],
        ))
        self.real_delivery = self.enterContext(patch(
            "apps.password_manager.recovery_otp.send_otp",
            side_effect=AssertionError("Mock recovery attempted a real delivery"),
        ))
        self.real_contact = self.enterContext(patch(
            "apps.password_manager.recovery_otp._bound_contact",
            side_effect=AssertionError("Mock recovery attempted to read a real recipient"),
        ))

        bootstrap_roles()
        users = get_user_model()
        self.east_tester = users.objects.create_user(username="fixture-east-tester", password=self.console_password)
        self.west_tester = users.objects.create_user(username="fixture-west-tester", password=self.console_password)
        self.operator = users.objects.create_user(username="fixture-operator", password=self.console_password)
        grant_role(self.east_tester, "tester", "test-east")
        grant_role(self.west_tester, "tester", "test-west")
        grant_role(self.operator, "operator", "test-east")

    def load_mock_configuration(self):
        data = deepcopy(get_config().to_dict())
        folder = self.enterContext(TemporaryDirectory(prefix="sspp-mock-flow-"))
        data["auth"].update(provider="", providers=[], directory_login=True)
        data["oauth"]["home_url"] = self.origin
        data["app"]["allowed_hosts"] = ["testserver"]
        data["control"].update(enabled=True, database={
            "engine": "sqlite", "name": str(Path(folder) / "control.sqlite3"),
        })
        data["sms"]["enabled"] = False
        data["recovery"] = {"reset": ["email"], "unlock": ["sms"]}
        ldap = deepcopy(data["ldap"])
        ldap.update(base_dn=self.base_dn, use_ssl=True)
        ldap["security"].update(validate_permissions_on_startup=True, validation_mode="strict")
        data["realms"] = {
            realm: {
                "label": realm, "providers": [], "directory_login": True,
                "ldap": {**deepcopy(ldap), "host": f"{realm}.directory.invalid"},
            }
            for realm in self.stable_ids
        }
        data["mock"] = {
            "enabled": True,
            "email": {"enabled": True},
            "sms": {"enabled": True},
            "inbox": {"enabled": True, "retention_minutes": 5},
            "scope": {"allowed_realms": list(self.stable_ids), "allowed_groups": [self.group_dn]},
        }
        fixture = Path(folder) / "config.yaml"
        fixture.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        config = ConfigManager()
        config.load_config(fixture, {})
        config.validate()
        self.enterContext(patch.object(get_config(), "_config", config.to_dict()))
        self.enterContext(patch.dict(os.environ, {"APP_ENV": "test"}))
        runtime = build_runtime_settings(get_config(), {"APP_ENV": "test"})
        self.assertTrue(runtime["MOCK_ENABLED"])
        runtime.pop("DATABASES")
        self.enterContext(override_settings(
            **runtime, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        ))

    def directory_double(self, realm):
        def resolve(username):
            if username not in (self.username, self.unapproved):
                raise LDAPException(LDAPErrorCode.ACCOUNT_NOT_FOUND)
            return {
                "username": username, "dn": f"CN={username},{self.base_dn}",
                "stable_id": self.stable_ids[realm] if username == self.username else self.unapproved_id,
            }

        adapter = MagicMock()
        adapter.__enter__.return_value = adapter
        adapter.resolve_identity.side_effect = resolve
        adapter.get_user_groups.side_effect = lambda username: (
            True, [self.group_dn if username == self.username else self.group_dn.replace("OU=Groups", "OU=Outside")],
        )
        adapter.get_unique_recovery_contact.side_effect = AssertionError("Mock must not read real contact attributes")
        adapter.is_account_locked.return_value = True, True
        adapter.reset_password.return_value = True, "已重置"
        adapter.unlock_account.return_value = True, "已解锁"
        return adapter

    def post(self, browser, url, data):
        token = browser.cookies[settings.CSRF_COOKIE_NAME].value
        return browser.post(url, data, secure=True, HTTP_ORIGIN=self.origin, HTTP_X_CSRFTOKEN=token)

    def console_browser(self, user):
        browser = Client(enforce_csrf_checks=True)
        login = reverse("console_login")
        self.assertEqual(browser.get(login, secure=True).status_code, 200)
        response = self.post(browser, login, {"username": user.username, "password": self.console_password})
        self.assertRedirects(response, reverse("console_home"), fetch_redirect_response=False)
        return browser

    def start(self, operation, *, realm="test-east", username=None):
        browser = Client(enforce_csrf_checks=True)
        page = browser.get(reverse("recover"), {"operation": operation, "realm": realm}, secure=True)
        self.assertContains(page, 'name="username"')
        self.assertNotContains(page, "其他身份验证方式")
        result = self.post(browser, page.context["recover_url"], {
            "realm": realm, "username": self.username if username is None else username,
        })
        self.assertRedirects(result, reverse("verify"), fetch_redirect_response=False)
        stage = browser.get(result.url, secure=True)
        self.assertContains(stage, 'name="response"')
        self.assertNotContains(stage, self.username)
        return browser, stage.context["step"]

    @staticmethod
    def messages(user, realm):
        from apps.control.mock_inbox import list_messages

        with use_realm(realm):
            return list_messages(realm, tester=user)

    def reveal(self, tester, realm, channel):
        browser = self.console_browser(tester)
        listing = browser.get(reverse("console_testing"), secure=True)
        self.assertEqual(listing.status_code, 200)
        message, = self.messages(tester, realm)
        self.assertEqual(message["channel"], channel)
        self.assertNotIn("code", message)
        self.assertNotContains(listing, self.username)
        url = reverse("console_testing_reveal", args=[message["id"]])
        self.assertEqual(browser.post(url, {"password": self.console_password}, secure=True).status_code, 403)
        result = self.post(browser, url, {"password": self.console_password})
        self.assertEqual(result.status_code, 200)
        code = result.context["message"]["code"]
        self.assertRegex(code, r"^[0-9]{6}$")
        self.assertContains(result, code)
        self.assertNotContains(listing, code)
        return code, browser, url

    def assert_no_delivery(self):
        self.real_delivery.assert_not_called()
        self.real_contact.assert_not_called()
        self.assertFalse(getattr(mail, "outbox", []))
        for adapter in self.directories.values():
            adapter.get_unique_recovery_contact.assert_not_called()

    def complete_operation(self, operation, channel):
        employee, step = self.start(operation)
        code, tester, reveal_url = self.reveal(self.east_tester, "test-east", channel)
        verification_url = reverse("verify")
        wrong_code = f"{(int(code) + 1) % 1_000_000:06d}"
        wrong = self.post(employee, verification_url, {"step": step, "response": wrong_code})
        self.assertContains(wrong, "验证未通过")
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, employee.session)
        proof = {"step": wrong.context["step"], "response": code}
        result = self.post(employee, verification_url, proof)
        form_name = "resetPassword" if operation == "reset" else "unlockAccount"
        self.assertRedirects(result, reverse(form_name), fetch_redirect_response=False)
        form = employee.get(result.url, secure=True)
        grant = employee.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        self.assertEqual(
            (grant["provider"], grant["realm"], grant["operation"], grant["stable_id"], grant["methods"]),
            ("recovery", "test-east", operation, self.stable_ids["test-east"], [channel]),
        )
        self.assertTrue(grant["mock_delivery"])
        denied = self.post(tester, reveal_url, {"password": self.console_password})
        self.assertNotContains(denied, code, status_code=404)

        replay = self.post(employee, verification_url, proof)
        self.assertContains(replay, "本次验证已失效")
        request_data = {"username": form.context["username"], "code": form.context["code"]}
        if operation == "reset":
            request_data.update(new_password=self.new_password, confirm_password=self.new_password)
        api = reverse("api_reset_password" if operation == "reset" else "api_unlock_account")
        accepted = self.post(employee, api, request_data).json()
        self.assertTrue(accepted["success"], accepted)
        self.assertTrue(accepted["data"]["authorization_consumed"])
        reused = self.post(employee, api, request_data).json()
        self.assertFalse(reused["success"], reused)
        self.assert_no_delivery()

    def test_mock_email_can_grant_and_execute_one_reset(self):
        self.complete_operation("reset", "email")
        self.directories["test-east"].reset_password.assert_called_once_with(self.username, self.new_password)
        self.directories["test-east"].unlock_account.assert_not_called()
        self.directories["test-west"].reset_password.assert_not_called()

    def test_mock_sms_can_grant_and_execute_one_unlock(self):
        self.complete_operation("unlock", "sms")
        self.directories["test-east"].unlock_account.assert_called_once_with(self.username)
        self.directories["test-east"].reset_password.assert_not_called()
        self.directories["test-west"].unlock_account.assert_not_called()

    def test_directory_user_outside_test_group_cannot_receive_or_redeem_mock_code(self):
        employee, step = self.start("reset", username=self.unapproved)
        self.assertEqual(self.messages(self.east_tester, "test-east"), [])
        result = self.post(employee, reverse("verify"), {"step": step, "response": "123456"})
        self.assertContains(result, "验证未通过")
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, employee.session)
        self.directories["test-east"].get_user_groups.assert_called_with(self.unapproved)
        self.assert_no_delivery()

    def test_group_removal_after_verification_prevents_directory_write(self):
        employee, step = self.start("reset")
        code, _, _ = self.reveal(self.east_tester, "test-east", "email")
        completed = self.post(employee, reverse("verify"), {"step": step, "response": code})
        self.assertRedirects(completed, reverse("resetPassword"), fetch_redirect_response=False)
        form = employee.get(completed.url, secure=True)
        adapter = self.directories["test-east"]
        adapter.get_user_groups.side_effect = None
        adapter.get_user_groups.return_value = True, []
        blocked = self.post(employee, reverse("api_reset_password"), {
            "username": form.context["username"], "code": form.context["code"],
            "new_password": self.new_password, "confirm_password": self.new_password,
        }).json()
        self.assertFalse(blocked["success"], blocked)
        self.assertEqual(blocked["error_code"], "UNAUTHORIZED")
        adapter.reset_password.assert_not_called()
        self.assert_no_delivery()

    def test_tester_and_employee_cannot_cross_realms_and_other_console_roles_cannot_reveal(self):
        east, east_step = self.start("reset")
        west, _ = self.start("reset", realm="test-west")
        east_code, tester, east_url = self.reveal(self.east_tester, "test-east", "email")
        west_message, = self.messages(self.west_tester, "test-west")
        west_url = reverse("console_testing_reveal", args=[west_message["id"]])
        cross_realm = self.post(tester, west_url, {"password": self.console_password, "realm": "test-west"})
        self.assertEqual(cross_realm.status_code, 404)
        operator = self.console_browser(self.operator)
        self.assertEqual(operator.get(reverse("console_testing"), secure=True).status_code, 403)
        self.assertEqual(self.post(operator, east_url, {"password": self.console_password}).status_code, 403)
        wrong_password = self.post(tester, east_url, {"password": "Incorrect-test-password!"})
        self.assertNotContains(wrong_password, east_code, status_code=401)
        proof = {"step": east_step, "response": east_code}
        moved = self.post(west, reverse("verify"), proof)
        self.assertContains(moved, "本次验证已失效", status_code=400)
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, west.session)
        accepted = self.post(east, reverse("verify"), proof)
        self.assertRedirects(accepted, reverse("resetPassword"), fetch_redirect_response=False)
        self.assert_no_delivery()
