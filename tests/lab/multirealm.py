import json
import re
import subprocess
import sys
import time
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from tests.lab.openldap import ADMIN, HOST, OPERATOR, OpenLDAPLab
from tests.lab.openldap_integration import REPO, OpenLDAPLabTestCase, post_form


USERNAME = "same-employee"
EMAIL = "same-employee@sspp.invalid"


def browser_for_realm(realm):
    from django.test import Client
    from django.urls import reverse

    browser = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
    page = browser.get(reverse("changePassword"), {"realm": realm}, secure=True)
    assert page.status_code == 200, page.status_code
    return browser


def change_password(realm, old, new):
    return post_form(browser_for_realm(realm), "api_change_password", {
        "realm": realm, "username": USERNAME, "old_password": old,
        "new_password": new, "confirm_password": new,
    })


def oauth_grant(realm, expected_id):
    from django.urls import reverse

    from apps.password_manager.response_handler import SessionManager
    from utils.oauth.providers.wework_provider import WeWorkProvider

    browser = browser_for_realm(realm)
    page = browser.get(reverse("auth"), {"realm": realm, "provider": "wework"}, secure=True)
    assert page.status_code == 200, page.status_code
    oauth = json.loads(re.search(rb'<script id="oauth-config" type="application/json">(.*?)</script>', page.content)[1])
    callback = urlsplit(oauth["redirect_url"])
    entry = parse_qs(callback.query)["entry"][0]
    assert entry == f"{realm}.wework" and oauth["corp_id"] == f"{realm}-corp"

    def upstream_identity(provider, code, redirect_uri):
        assert provider.corp_id == f"{realm}-corp" and redirect_uri == oauth["redirect_url"]
        return True, "same-synthetic-oauth-id", {"email": EMAIL, "status": 1}

    credentials = {"code": "reused-across-realms", "state": oauth["state"]}
    with patch.object(WeWorkProvider, "get_user_detail", autospec=True, side_effect=upstream_identity) as upstream:
        other = "beta" if realm == "alpha" else "alpha"
        swapped = browser.get(callback.path, {**credentials, "entry": f"{other}.wework"}, secure=True)
        assert swapped.status_code == 302 and "INVALID_STATE" in swapped.url, swapped.status_code
        upstream.assert_not_called()
        accepted = browser.get(callback.path, {**credentials, "entry": entry}, secure=True)
        assert accepted.status_code == 302 and accepted.url == reverse("resetPassword"), accepted.url
        upstream.assert_called_once()

    grant = browser.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
    assert (grant["realm"], grant["provider"], grant["stable_id"]) == (realm, "wework", expected_id)
    return browser, grant["code"]


def healthy_realms():
    from config.wsgi import application
    from django.conf import settings

    from utils.config.realms import current_realm, realm_names, use_realm
    from utils.ldap.factory import LDAPFactory

    inputs = json.load(sys.stdin)
    assert callable(application) and settings.LDAP_STARTUP_CHECK_MODES == {"alpha": "strict", "beta": "strict"}
    assert realm_names() == ["alpha", "beta"] and current_realm() == "alpha"
    for name in realm_names():
        with use_realm(name), LDAPFactory.create_adapter(read_only=True) as directory:
            assert current_realm() == name
            assert directory.resolve_identity(USERNAME)["stable_id"] == inputs["ids"][name]
            assert directory.connection_info()["role"] == "primary"
    assert current_realm() == "alpha"

    changed = change_password("alpha", inputs["alpha_old"], inputs["alpha_new"])
    assert changed["success"] is True, changed.get("error_code")

    alpha, _ = oauth_grant("alpha", inputs["ids"]["alpha"])
    beta, beta_grant = oauth_grant("beta", inputs["ids"]["beta"])
    fields = {
        "username": USERNAME, "code": beta_grant,
        "new_password": inputs["beta_new"], "confirm_password": inputs["beta_new"],
    }
    rejected = post_form(alpha, "api_reset_password", fields)
    assert rejected["success"] is False, rejected.get("error_code")
    reset = post_form(beta, "api_reset_password", {**fields, "realm": "alpha"})
    assert reset["success"] is True, reset.get("error_code")


def primary_unavailable():
    from config.wsgi import application

    from utils.config.realms import use_realm
    from utils.ldap.errors import LDAPErrorCode, LDAPException
    from utils.ldap.factory import LDAPFactory

    assert callable(application)
    Path(sys.argv[1]).touch()
    inputs = json.load(sys.stdin)  # The parent sends these arguments after stopping the primary.
    with use_realm("alpha"), LDAPFactory.create_adapter(read_only=True) as directory:
        assert directory.connection_info()["role"] == "replica"
        assert directory.resolve_identity(USERNAME)["stable_id"] == inputs["replica_id"]
        for method, args in (
            (directory.authenticate, (USERNAME, inputs["replica_old"])),
            (directory.change_password, (USERNAME, inputs["replica_old"], inputs["new"])),
            (directory.reset_password, (USERNAME, inputs["new"])),
            (directory.unlock_account, (USERNAME,)),
        ):
            try:
                method(*args)
            except LDAPException as error:
                assert error.code == LDAPErrorCode.OPERATION_NOT_SUPPORTED, error.code
            else:
                raise AssertionError(f"{method.__name__} succeeded against the read-only endpoint")
    with use_realm("alpha"):
        try:
            with LDAPFactory.create_adapter():
                raise AssertionError("The primary-only operation fell back to the replica")
        except LDAPException as error:
            assert error.code == LDAPErrorCode.CONNECTION_FAILED, error.code
    result = change_password("alpha", inputs["replica_old"], inputs["new"])
    assert result["success"] is False, result.get("error_code")


class MultipleOpenLDAPRealmsTests(OpenLDAPLabTestCase):
    host = listen = "127.0.0.2"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.replica = OpenLDAPLab(
            cls.stack, cls.prefix, port=cls.lab.port, operator_password=cls.lab.secrets[OPERATOR],
        )
        cls.beta = OpenLDAPLab(cls.stack, cls.prefix)

    def configure_realms(self, config):
        template = config.pop("ldap")
        ca_bundle = self.lab.path / "alpha-ca-bundle.pem"
        ca_bundle.write_bytes(self.lab.ca.read_bytes() + self.replica.ca.read_bytes())
        config["realms"] = {}
        for name, lab in (("alpha", self.lab), ("beta", self.beta)):
            ldap = self.production_ldap(lab, deepcopy(template))
            config["realms"][name] = {
                "label": name.title(), "ldap": ldap, "providers": ["wework"],
                "oauth_providers": {"wework": {"corp_id": f"{name}-corp", "agent_id": "1",
                                               "agent_secret": f"offline-{name}-secret"}},
            }
        alpha_ldap = config["realms"]["alpha"]["ldap"]
        alpha_ldap["read_hosts"] = [self.replica.host]
        alpha_ldap["openldap"]["tls"]["ca_certs_file"] = str(ca_bundle)

    def exercise_primary_outage(self, env, fields):
        ready = self.lab.path / "worker-ready"
        worker = subprocess.Popen(
            [sys.executable, "-B", "-c", "from tests.lab.multirealm import primary_unavailable\nprimary_unavailable()",
             str(ready)],
            cwd=REPO, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
        )
        try:
            deadline = time.monotonic() + 15
            while worker.poll() is None and not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.025)
            if not ready.exists():
                if worker.poll() is None:
                    worker.kill()
                stdout, stderr = worker.communicate(timeout=5)
                self.fail(f"WSGI did not start before the primary outage:\n{stdout}\n{stderr}")
            self.lab.stop()
            stdout, stderr = worker.communicate(json.dumps(fields), timeout=20)
            self.assertEqual(worker.returncode, 0, f"{stdout}\n{stderr}")
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.communicate(timeout=5)

    def test_realms_resolve_and_write_separately_and_only_read_from_replica(self):
        dn = self.lab.dn(USERNAME)
        alpha_old, beta_old, replica_old = (self.form_password() for _ in range(3))
        for lab, password in ((self.lab, alpha_old), (self.beta, beta_old), (self.replica, replica_old)):
            with lab.connection(ADMIN) as conn:
                lab.add_person(conn, USERNAME, password, mail=EMAIL)
        ids = {
            "alpha": self.lab.attribute(dn, "entryUUID")[0].decode(),
            "beta": self.beta.attribute(dn, "entryUUID")[0].decode(),
        }
        self.assertNotEqual(ids["alpha"], ids["beta"])
        self.assertTrue(self.binds(dn, alpha_old))
        self.assertTrue(self.binds(dn, beta_old, lab=self.beta))
        self.assertTrue(self.binds(dn, replica_old, lab=self.replica))
        env = self.production_environment(self.configure_realms)
        alpha_new, beta_new = self.form_password(), self.form_password()
        self.run_production(
            env, "-c", "from tests.lab.multirealm import healthy_realms\nhealthy_realms()",
            input=json.dumps({"ids": ids, "alpha_old": alpha_old, "alpha_new": alpha_new, "beta_new": beta_new}),
        )
        for lab in (self.lab, self.beta):
            self.assertIn(f'SRCH base="{OPERATOR}" scope=0', lab.access_log.read_text(encoding="utf-8"))
        self.assertTrue(self.binds(dn, alpha_new))
        self.assertFalse(self.binds(dn, alpha_old))
        self.assertTrue(self.binds(dn, beta_new, lab=self.beta))
        self.assertFalse(self.binds(dn, beta_old, lab=self.beta))
        self.assertTrue(self.binds(dn, replica_old, lab=self.replica))

        replica_before = self.replica.attribute(dn, "userPassword")
        beta_before = self.beta.attribute(dn, "userPassword")
        self.exercise_primary_outage(env, {
            "replica_id": self.replica.attribute(dn, "entryUUID")[0].decode(),
            "replica_old": replica_old, "new": self.form_password(),
        })
        self.assertEqual(self.replica.attribute(dn, "userPassword"), replica_before)
        self.assertEqual(self.beta.attribute(dn, "userPassword"), beta_before)
        report = json.loads(self.run_production(env, "manage.py", "doctor", "--online", "--realm", "alpha", "--json"))
        statuses = {item["id"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["realms.alpha.ldap.online"], "warning")
        unavailable = self.production_process(env, "-c", "import config.wsgi")
        self.assertNotEqual(unavailable.returncode, 0)
        self.assertIn("LDAP 服务账号权限验证失败", unavailable.stderr)
