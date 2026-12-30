from copy import deepcopy
from time import time
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qsl, urlsplit

import pyotp
from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse

from apps.control.models import ApprovalRequest, ControlIdentity, TotpEnrollment
from apps.control.permissions import bootstrap_roles, grant_role
from utils.config import get_config
from utils.ldap.factory import LDAPFactory
from utils.oauth.providers.wework_provider import WeWorkProvider


@override_settings(CONTROL_ENABLED=True, APPROVALS_ENABLED=True, APPROVAL_OPERATIONS=("reset",))
class ControlledResetWorkflowTests(TransactionTestCase):
    realm = "engineering"
    other_realm = "operations"
    username = "fixture-employee"
    stable_id = "9ccf59e2-7fbb-4efb-a555-65c85bd46b67"
    email = "fixture-employee@example.invalid"
    old_password = "Old!Fixture7"
    new_password = "  New!Fixture8  "

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.employee = Client(enforce_csrf_checks=True)

        config = get_config()
        base = config.to_dict()
        directory = config.get_dict("ldap")
        providers = config.get_dict("oauth_providers")
        self.enterContext(patch.object(config, "_config", {
            **base,
            "realms": {
                self.other_realm: {
                    "label": "Operations",
                    "ldap": {**directory, "type": "ad"},
                    "providers": ["wework"],
                    "oauth_providers": deepcopy(providers),
                },
                self.realm: {
                    "label": "Engineering",
                    "ldap": {**directory, "type": "openldap"},
                    "providers": ["wework"],
                    "oauth_providers": deepcopy(providers),
                },
            },
            "sms": {**config.get_dict("sms"), "enabled": False},
            "mfa": {"totp": {"enabled": True, "fernet_key": Fernet.generate_key().decode("ascii")}},
        }))

        self.target = self.directory_double(self.stable_id)
        self.other_target = self.directory_double("653aec11-30ef-4002-b661-4cb9a45a5541")
        self.enterContext(patch.object(LDAPFactory, "create_adapter", side_effect=self.adapter_for_realm))
        self.exchange = self.enterContext(patch.object(WeWorkProvider, "get_user_detail", return_value=(
            True, "fixture-wework-id", {"userid": "fixture-wework-id", "email": self.email, "status": 1},
        )))

    def adapter_for_realm(self, **kwargs):
        return self.target if get_config().current_realm() == self.realm else self.other_target

    def directory_double(self, stable_id):
        adapter = MagicMock()
        adapter.__enter__.return_value = adapter
        adapter.resolve_identity.return_value = {
            "username": self.username,
            "stable_id": stable_id,
            "dn": f"uid={self.username},ou=employees,dc=example,dc=invalid",
        }
        adapter.authenticate.return_value = (True, "Authenticated")
        adapter.reset_password.return_value = (True, "Reset")
        adapter.unlock_account.return_value = (True, "账号当前未锁定")
        return adapter

    def post(self, client, url, data):
        csrf = client.cookies[settings.CSRF_COOKIE_NAME].value
        return client.post(url, data, HTTP_X_CSRFTOKEN=csrf)

    def start_reset(self, client, upstream_code):
        auth = client.get(reverse("auth"), {
            "realm": self.realm, "provider": "wework", "next": "resetPassword",
        })
        self.assertEqual(auth.status_code, 200)
        config = auth.context["oauth_config"]
        redirect_uri = urlsplit(config["redirect_url"])
        callback = dict(parse_qsl(redirect_uri.query))
        self.assertEqual(callback, {"entry": f"{self.realm}.wework"})
        callback.update(state=config["state"], code=upstream_code)
        response = client.get(redirect_uri.path, callback)
        self.assertRedirects(response, reverse("resetPassword"), fetch_redirect_response=False)
        self.exchange.assert_called_with(upstream_code, config["redirect_url"])
        form = client.get(response.url)
        self.assertEqual(form.status_code, 200)
        self.assertEqual(form.context["username"], self.username)
        return {"username": self.username, "code": form.context["code"]}

    def verify_totp(self, grant):
        started = self.post(self.employee, reverse("factor_totp_start"), {
            **grant, "password": self.old_password,
        }).json()
        self.assertTrue(started["success"], started)
        secret = started["data"]["secret"]
        totp = pyotp.TOTP(secret)
        step = int(time() // totp.interval) * totp.interval
        with patch("apps.password_manager.factors.time", return_value=step):
            confirmed = self.post(self.employee, reverse("factor_totp_confirm"), {
                **grant, "totp_code": totp.at(step),
            }).json()
        self.assertTrue(confirmed["success"], confirmed)
        enrollment = TotpEnrollment.objects.get(realm=self.realm, stable_id=self.stable_id)
        self.assertNotIn(secret, enrollment.encrypted_secret)

        step += totp.interval
        with patch("apps.password_manager.factors.time", return_value=step):
            verified = self.post(self.employee, reverse("factor_totp_verify"), {
                **grant, "totp_code": totp.at(step),
            }).json()
        self.assertTrue(verified["success"], verified)
        self.target.authenticate.assert_called_once_with(self.username, self.old_password)

    def reviewer_browser(self, realm):
        password = "Reviewer!Fixture7"
        user = get_user_model().objects.create_user(username=f"reviewer-{realm}", password=password)
        ControlIdentity.objects.create(user=user, realm=realm, stable_id=f"fixture-reviewer-{realm}")
        grant_role(user, "approver", realm)

        client = Client(enforce_csrf_checks=True)
        login = reverse("console_login")
        self.assertEqual(client.get(login).status_code, 200)
        response = self.post(client, login, {"username": user.get_username(), "password": password})
        self.assertRedirects(response, reverse("console_home"), fetch_redirect_response=False)
        return client

    def test_realm_reset_requires_totp_and_same_realm_approval(self):
        bootstrap_roles()
        grant = self.start_reset(self.employee, "offline-platform-upstream-code")
        requested = self.post(self.employee, reverse("api_approvals"), {**grant, "operation": "reset"}).json()
        self.assertTrue(requested["success"], requested)
        receipt = requested["data"]["approval"]
        self.assertEqual(receipt["status"], "pending")
        approval = ApprovalRequest.objects.get(pk=receipt["id"], realm=self.realm, stable_id=self.stable_id)
        decision = reverse("console_approval_decision", args=(approval.pk, "approve"))

        reset_url = reverse("api_reset_password")
        reset_form = {
            **grant, "approval_id": receipt["id"],
            "new_password": self.new_password, "confirm_password": self.new_password,
        }

        other_reviewer = self.reviewer_browser(self.other_realm)
        self.post(other_reviewer, decision, {})
        approval.refresh_from_db()
        self.assertEqual(approval.status, ApprovalRequest.Status.PENDING)

        self.verify_totp(grant)
        pending = self.post(self.employee, reset_url, reset_form).json()
        self.assertFalse(pending["success"], pending)
        self.assertEqual(pending["error_code"], "APPROVAL_REQUIRED")
        self.target.reset_password.assert_not_called()
        self.target.unlock_account.assert_not_called()

        reviewer = self.reviewer_browser(self.realm)
        approved = self.post(reviewer, decision, {})
        self.assertEqual(approved.status_code, 302)
        approval.refresh_from_db()
        self.assertEqual(approval.status, ApprovalRequest.Status.APPROVED)
        self.assertEqual(approval.reviewer.get_username(), f"reviewer-{self.realm}")

        another_browser = Client(enforce_csrf_checks=True)
        unverified_grant = self.start_reset(another_browser, "offline-platform-second-upstream-code")
        missing_factor = self.post(another_browser, reset_url, {**reset_form, **unverified_grant}).json()
        self.assertFalse(missing_factor["success"], missing_factor)
        self.assertEqual(missing_factor["error_code"], "FACTORS_NOT_VERIFIED")
        approval.refresh_from_db()
        self.assertEqual(approval.status, ApprovalRequest.Status.APPROVED)
        self.target.reset_password.assert_not_called()
        self.target.unlock_account.assert_not_called()

        result = self.post(self.employee, reset_url, reset_form).json()
        self.assertTrue(result["success"], result)
        self.assertTrue(result["data"]["authorization_consumed"])
        approval.refresh_from_db()
        self.assertEqual(approval.status, ApprovalRequest.Status.CONSUMED)
        self.assertFalse(self.post(self.employee, reset_url, reset_form).json()["success"])
        self.target.reset_password.assert_called_once_with(self.username, self.new_password)
        self.other_target.resolve_identity.assert_not_called()
        self.other_target.reset_password.assert_not_called()
        self.other_target.unlock_account.assert_not_called()
