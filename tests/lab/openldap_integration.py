import json
import os
import secrets
import string
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase

from tests.lab.openldap import ADMIN, GROUPS, HOST, LISTEN, OPERATOR, OPERATOR_GROUP, PEOPLE, READER, OpenLDAPLab
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.openldap_adapter import OpenLDAPAdapter


REPO = Path(__file__).resolve().parents[2]


def post_form(browser, name, fields):
    from django.conf import settings
    from django.urls import reverse

    response = browser.post(
        reverse(name), {**fields, "csrfmiddlewaretoken": browser.cookies[settings.CSRF_COOKIE_NAME].value},
        secure=True, HTTP_ORIGIN=f"https://{HOST}",
    )
    assert response.status_code == 200, response.status_code
    return response.json()


def submit_password_change():
    from config.wsgi import application
    from django.conf import settings
    from django.test import Client
    from django.urls import reverse

    assert callable(application) and settings.LDAP_STARTUP_CHECK_MODE == "strict"
    client = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
    page = client.get(reverse("changePassword"), secure=True)
    assert page.status_code == 200 and b'id="changePasswordForm"' in page.content, page.status_code
    result = post_form(client, "api_change_password", json.load(sys.stdin))
    assert result["success"] is True, result.get("error_code")


class OpenLDAPLabTestCase(SimpleTestCase):
    ppolicy = True
    host = HOST
    listen = LISTEN

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.prefix = Path(os.environ["SSPP_SLAPD_ROOT"]).resolve(strict=True)
        cls.stack = ExitStack()
        cls.addClassCleanup(cls.stack.close)
        cls.lab = OpenLDAPLab(cls.stack, cls.prefix, ppolicy=cls.ppolicy, host=cls.host, listen=cls.listen)

    @contextmanager
    def adapter(self, account=OPERATOR, **overrides):
        config = self.lab.adapter_config(account)
        config.update(overrides)
        with patch("utils.ldap.openldap_adapter.get_config", return_value=config):
            with OpenLDAPAdapter() as adapter:
                self.assertEqual(adapter.conn.receive_timeout, 2)
                yield adapter

    @staticmethod
    def password():
        return f" {secrets.token_urlsafe(18)}-测! "

    @staticmethod
    def form_password():
        return " Aa7!" + "".join(secrets.choice(string.ascii_lowercase) for _ in range(18)) + "测 "

    def delete_entry(self, dn):
        with self.lab.connection(ADMIN) as conn:
            conn.delete(dn)
            self.assertIn(conn.result["result"], (0, 32), conn.result)

    def person(self, username, *, dn=None, **attrs):
        password = self.password()
        with self.lab.connection(ADMIN) as conn:
            dn = self.lab.add_person(conn, username, password, dn=dn, **attrs)
        self.addCleanup(self.delete_entry, dn)
        return dn, password

    def binds(self, dn, password, *, lab=None):
        conn = (lab or self.lab).connection(dn, password, auto_bind=False)
        try:
            return conn.bind()
        finally:
            conn.unbind()

    def lock(self, dn):
        for _ in range(3):
            self.assertFalse(self.binds(dn, self.password()))
        self.assertTrue(self.lab.attribute(dn, "pwdAccountLockedTime"))

    @staticmethod
    def production_ldap(lab, ldap):
        ldap.update(
            type="openldap", host=lab.host, port=lab.port, use_ssl=True, base_dn=PEOPLE, groups_base_dn=GROUPS,
            login_user=OPERATOR, login_password=lab.secrets[OPERATOR], connection_timeout=2, response_timeout=2,
            search_filter="(&(objectClass=inetOrgPerson)(uid={}))", search_attributes=["uid", "cn", "mail"],
        )
        ldap["openldap"]["memberof_overlay"] = False
        ldap["openldap"]["tls"].update(validate="required", ca_certs_file=str(lab.ca), validate_hostname=True)
        ldap["openldap"]["account_status"]["disable_detection"] = lab.adapter_config()[
            "ldap.openldap.account_status"
        ]["disable_detection"]
        ldap["security"].update(
            validate_permissions_on_startup=True, validation_mode="strict", require_recommended_group=True,
            recommended_groups=[{"dn": OPERATOR_GROUP}],
        )
        return ldap

    def production_environment(self, configure=None):
        template = REPO / "conf/config.yaml.example"
        config = yaml.safe_load(template.read_text(encoding="utf-8"))
        config["sms"]["enabled"] = False
        config["notifications"]["operations"]["enabled"] = False
        config["notifications"]["expiry"]["enabled"] = False
        if configure is None:
            self.production_ldap(self.lab, config["ldap"])
        else:
            configure(config)
        path = self.lab.path / "production.yaml"
        path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
        return {
            "APP_CONFIG_FILE": str(path),
            "APP_ENV": "production",
            "DJANGO_SECRET_KEY": secrets.token_urlsafe(48),
            "HOME_URL": f"https://{HOST}",
            "LOG_PATH": str(self.lab.path),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUTF8": "1",
            "WEWORK_CORP_ID": "offline-test-corp",
            "WEWORK_AGENT_ID": "1",
            "WEWORK_AGENT_SECRET": "offline-test-secret",
        }

    @staticmethod
    def production_process(env, *args, input=None):
        return subprocess.run(
            [sys.executable, "-B", *args], cwd=REPO, env=env, input=input,
            capture_output=True, encoding="utf-8", timeout=30,
        )

    def run_production(self, env, *args, input=None):
        result = self.production_process(env, *args, input=input)
        self.assertEqual(result.returncode, 0, f"{result.stdout}\n{result.stderr}")
        return result.stdout


class OpenLDAPIntegrationTests(OpenLDAPLabTestCase):
    def test_production_wsgi_startup_password_form_and_read_only_doctor(self):
        name = "production-form"
        dn, old = self.person(name)
        new = self.form_password()
        self.assertTrue(self.binds(dn, old))

        env = self.production_environment()
        before = self.lab.attribute(dn, "userPassword")
        log_offset = self.lab.access_log.stat().st_size
        report = json.loads(self.run_production(env, "manage.py", "doctor", "--online", "--json"))
        self.assertTrue(report["ok"], report)
        statuses = {item["id"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["ldap.online"], "ok")
        with self.lab.access_log.open("rb") as access_log:
            access_log.seek(log_offset)
            operations = access_log.read().decode()
        self.assertIn(f'SRCH base="{PEOPLE}" scope=0', operations)
        self.assertNotRegex(operations, r"op=\d+ (?:ADD|MOD|DEL|MODRDN|EXT)\b")
        self.assertEqual(self.lab.attribute(dn, "userPassword"), before)

        log_offset = self.lab.access_log.stat().st_size
        self.run_production(
            env, "-c", "from tests.lab.openldap_integration import submit_password_change\nsubmit_password_change()",
            input=json.dumps({"username": name, "old_password": old, "new_password": new, "confirm_password": new}),
        )
        with self.lab.access_log.open("rb") as access_log:
            access_log.seek(log_offset)
            operations = access_log.read().decode()
        self.assertIn(f'SRCH base="{OPERATOR}" scope=0', operations)
        self.assertIn(f'SRCH base="{GROUPS}" scope=2', operations)
        self.assertTrue(self.binds(dn, new))
        self.assertFalse(self.binds(dn, old))

    def test_unique_resolution_returns_entry_uuid(self):
        dn, _ = self.person("unique")
        with self.adapter() as adapter:
            self.assertEqual(adapter.resolve_identity("unique"), {
                "username": "unique", "dn": dn,
                "stable_id": self.lab.attribute(dn, "entryUUID")[0].decode(),
            })
        self.assertIsNone(adapter.conn)

    def test_change_works_with_self_only_password_acl_and_safe_modify(self):
        dn, old = self.person("self-change")
        new = self.password()
        self.assertTrue(self.binds(dn, old))
        with self.adapter(READER) as adapter:
            self.assertTrue(adapter.change_password("self-change", old, new)[0])
        self.assertTrue(self.binds(dn, new))
        self.assertFalse(self.binds(dn, old))

    def test_wrong_old_password_does_not_change_password(self):
        dn, old = self.person("wrong-old")
        before = self.lab.attribute(dn, "userPassword")
        with self.adapter() as adapter, self.assertRaises(LDAPException) as error:
            adapter.change_password("wrong-old", self.password(), self.password())
        self.assertEqual(error.exception.code, LDAPErrorCode.INVALID_CREDENTIALS)
        self.assertEqual(self.lab.attribute(dn, "userPassword"), before)
        self.assertTrue(self.binds(dn, old))

    def test_reset_works_with_delegated_password_access(self):
        dn, old = self.person("delegated-reset")
        new = self.password()
        with self.adapter() as adapter:
            self.assertTrue(adapter.reset_password("delegated-reset", new)[0])
        self.assertTrue(self.binds(dn, new))
        self.assertFalse(self.binds(dn, old))

    def test_reset_denied_by_directory_does_not_change_password(self):
        dn, old = self.person("denied-reset")
        before = self.lab.attribute(dn, "userPassword")
        with self.adapter(READER) as adapter, self.assertRaises(LDAPException):
            adapter.reset_password("denied-reset", self.password())
        self.assertEqual(self.lab.attribute(dn, "userPassword"), before)
        self.assertTrue(self.binds(dn, old))

    def test_missing_id_disabled_protected_and_duplicate_entries_are_rejected(self):
        entries = [
            ("hidden-id", self.person("hidden-id")[0], LDAPErrorCode.SEARCH_FAILED),
            ("disabled", self.person("disabled", description="disabled")[0], LDAPErrorCode.ACCOUNT_DISABLED),
            ("protected", self.person("protected")[0], LDAPErrorCode.INSUFFICIENT_PERMISSION),
            ("duplicate", self.person("duplicate")[0], LDAPErrorCode.SEARCH_FAILED),
            ("duplicate", self.person("duplicate", dn=f"cn=duplicate,{PEOPLE}")[0], LDAPErrorCode.SEARCH_FAILED),
        ]
        for username, dn, code in entries:
            with self.subTest(dn=dn):
                before = self.lab.attribute(dn, "userPassword")
                with self.adapter(**{"ldap.security.protected_users": ["protected"]}) as adapter:
                    for action in (adapter.resolve_identity, lambda name: adapter.reset_password(name, self.password())):
                        with self.assertRaises(LDAPException) as error:
                            action(username)
                        self.assertEqual(error.exception.code, code)
                self.assertEqual(self.lab.attribute(dn, "userPassword"), before)

    def test_reset_rejects_entry_replaced_after_resolution(self):
        name = "changed-target"
        dn, _ = self.person(name)
        with self.adapter() as adapter:
            adapter.resolve_identity(name)
            self.delete_entry(dn)
            _, replacement_password = self.person(name)
            with self.assertRaises(LDAPException):
                adapter.reset_password(name, self.password())
        self.assertTrue(self.binds(dn, replacement_password))

    def test_atomic_reset_assertion_rejects_entry_replaced_before_ldap_modify(self):
        name = "changed-at-write"
        dn, _ = self.person(name)
        replacement_password = self.password()
        with self.adapter() as adapter:
            modify = adapter.conn.modify

            def replace_before_modify(*args, **kwargs):
                self.delete_entry(dn)
                with self.lab.connection(ADMIN) as conn:
                    self.lab.add_person(conn, name, replacement_password)
                return modify(*args, **kwargs)

            with patch.object(adapter.conn, "modify", side_effect=replace_before_modify) as sent:
                with self.assertRaises(LDAPException):
                    adapter.reset_password(name, self.password())
                sent.assert_called_once()
        self.assertTrue(self.binds(dn, replacement_password))

    def test_unlock_ppolicy_and_distinguish_unlocked_account(self):
        dn, password = self.person("can-unlock")
        self.lock(dn)
        self.assertFalse(self.binds(dn, password))
        with self.adapter() as adapter:
            self.assertEqual(adapter.is_account_locked("can-unlock"), (True, True))
            self.assertTrue(adapter.unlock_account("can-unlock")[0])
            self.assertEqual(adapter.is_account_locked("can-unlock"), (True, False))
            self.assertEqual(adapter.unlock_account("can-unlock"), (True, "账号当前未锁定"))
        self.assertEqual(self.lab.attribute(dn, "pwdAccountLockedTime"), [])
        self.assertTrue(self.binds(dn, password))

    def test_unlock_denied_by_directory_keeps_lock(self):
        dn, password = self.person("no-unlock")
        self.lock(dn)
        before = self.lab.attribute(dn, "pwdAccountLockedTime")
        with self.adapter() as adapter:
            self.assertEqual(adapter.is_account_locked("no-unlock"), (True, True))
            with self.assertRaises(LDAPException):
                adapter.unlock_account("no-unlock")
        self.assertEqual(self.lab.attribute(dn, "pwdAccountLockedTime"), before)
        self.assertFalse(self.binds(dn, password))

    def test_untrusted_ca_rejects_connection(self):
        with self.assertRaises(LDAPException) as error:
            with self.adapter(**{"ldap.openldap.tls.ca_certs_file": ""}):
                self.fail("A connection without the lab CA must be rejected")
        self.assertEqual(error.exception.code, LDAPErrorCode.CONNECTION_FAILED)


class OpenLDAPWithoutPPolicyTests(OpenLDAPLabTestCase):
    ppolicy = False

    def test_unlock_is_reported_as_unsupported(self):
        dn, password = self.person("no-overlay")
        with self.adapter() as adapter, self.assertRaises(LDAPException) as error:
            adapter.unlock_account("no-overlay")
        self.assertEqual(error.exception.code, LDAPErrorCode.OPERATION_NOT_SUPPORTED)
        self.assertTrue(self.binds(dn, password))
