"""Exercise directory-backed console authorization on loopback OpenLDAP.

Run with SSPP_SLAPD_ROOT pointing to the isolated slapd fixture:
python -m django test tests.lab.directory_console --settings=tests.settings
"""

from copy import deepcopy
from io import StringIO
from time import time
from unittest.mock import patch

import pyotp
from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from ldap3 import MODIFY_REPLACE

from apps.control import mfa
from apps.control.permissions import SESSION_COOKIE, bootstrap_roles
from tests.lab.openldap import ADMIN, GROUPS, HOST, OPERATOR
from tests.lab.openldap_integration import OpenLDAPLabTestCase
from utils.config import get_config


@override_settings(CONTROL_ENABLED=True, CONSOLE_MFA_REQUIRED=True, PUBLIC_ORIGIN=f"https://{HOST}")
class DirectoryConsoleLabTests(OpenLDAPLabTestCase, TestCase):
    realm = "default"

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = deepcopy(get_config().to_dict())
        config["auth"].pop("provider", None)
        config["auth"].update(providers=[], directory_login=True)
        self.production_ldap(self.lab, config["ldap"])
        self.enterContext(patch.object(get_config(), "_config", config))
        self.now = int(time()) // 30 * 30
        self.enterContext(patch.object(mfa, "_now", side_effect=lambda: self.now))
        bootstrap_roles()

    def post(self, browser, name, **fields):
        token = browser.cookies[settings.CSRF_COOKIE_NAME].value
        return browser.post(
            reverse(name), {**fields, "csrfmiddlewaretoken": token},
            secure=True, HTTP_ORIGIN=f"https://{HOST}",
        )

    def employee_login(self, username, password):
        browser = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
        self.assertEqual(browser.get(reverse("login"), secure=True).status_code, 200)
        sign_in = self.post(browser, "login", username=username, password=password, realm=self.realm)
        self.assertRedirects(sign_in, reverse("serviceCenter"), fetch_redirect_response=False)
        self.assertIn(settings.SESSION_COOKIE_NAME, browser.cookies)
        self.assertNotIn(SESSION_COOKIE, browser.cookies)
        return browser

    def grant(self, kind, identifier):
        call_command("console_directory", "grant", kind, identifier, "auditor", realm=self.realm, stdout=StringIO())

    def enroll_console(self, browser, username):
        output = StringIO()
        call_command("console_directory", "activate", username, realm=self.realm, stdout=output, stderr=StringIO())
        activation = output.getvalue().strip()
        self.assertRegex(activation, r"^[A-Za-z0-9_-]{43}$")

        entry = self.post(browser, "console_employee")
        self.assertRedirects(entry, reverse("console_mfa_activate"), fetch_redirect_response=False)
        audit = reverse("console_audit")
        self.assertRedirects(browser.get(audit, secure=True), reverse("console_login"), fetch_redirect_response=False)

        started = self.post(browser, "console_mfa_activate", action="start", activation_code=activation)
        self.assertEqual(started.status_code, 200)
        secret = started.context["provisioning"]["secret"]
        confirmed = self.post(browser, "console_mfa_activate", action="confirm", code=pyotp.TOTP(secret).at(self.now))
        self.assertEqual(confirmed.status_code, 200)
        self.assertEqual(len(confirmed.context["recovery_codes"]), 10)
        self.assertEqual(browser.cookies[SESSION_COOKIE]["path"], reverse("console_home"))
        self.assertEqual(browser.get(audit, secure=True).status_code, 200)
        self.assertEqual(browser.get(reverse("console_roles"), secure=True).status_code, 403)
        return secret

    def assert_console_invalidated(self, browser):
        audit = reverse("console_audit")
        denied = browser.get(audit, secure=True)
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(int(denied.cookies[SESSION_COOKIE]["max-age"]), 0)
        self.assertRedirects(browser.get(audit, secure=True), reverse("console_login"), fetch_redirect_response=False)

    def test_removing_direct_group_membership_ends_both_console_sessions(self):
        username = "directory-auditor"
        employee_dn, password = self.person(username)
        group_dn = f"cn=console-auditors,{GROUPS}"
        with self.lab.connection(ADMIN) as directory:
            self.lab.add(directory, group_dn, ["groupOfNames"], cn="console-auditors", member=[employee_dn, OPERATOR])
        self.addCleanup(self.delete_entry, group_dn)
        self.grant("group", group_dn)

        first = self.employee_login(username, password)
        secret = self.enroll_console(first, username)
        other = self.employee_login(username, password)
        entry = self.post(other, "console_employee")
        self.assertRedirects(entry, reverse("console_mfa_challenge"), fetch_redirect_response=False)
        self.now += 30
        response = self.post(other, "console_mfa_challenge", code=pyotp.TOTP(secret).at(self.now))
        self.assertRedirects(response, reverse("console_home"), fetch_redirect_response=False)
        self.assertEqual(other.get(reverse("console_audit"), secure=True).status_code, 200)

        with self.lab.connection(ADMIN) as directory:
            self.assertTrue(directory.modify(group_dn, {"member": [(MODIFY_REPLACE, [OPERATOR])]}))
        offset = self.lab.access_log.stat().st_size
        self.assert_console_invalidated(first)
        self.assert_console_invalidated(other)
        with self.lab.access_log.open("rb") as log:
            log.seek(offset)
            queries = log.read().decode()
        self.assertIn(f'SRCH base="{GROUPS}"', queries)
        self.assertIn(f"(member={employee_dn})", queries)

        service = first.get(reverse("serviceCenter"), secure=True)
        self.assertEqual(service.status_code, 200)
        self.assertTrue(service.context["authenticated"])
        self.assertEqual(self.post(first, "console_employee").status_code, 403)

    def test_recreated_user_does_not_inherit_direct_console_grant(self):
        username = "direct-directory-auditor"
        employee_dn, password = self.person(username)
        before = self.lab.attribute(employee_dn, "entryUUID")
        self.grant("user", username)
        browser = self.employee_login(username, password)
        self.enroll_console(browser, username)

        self.delete_entry(employee_dn)
        _, replacement_password = self.person(username, dn=employee_dn)
        self.assertNotEqual(self.lab.attribute(employee_dn, "entryUUID"), before)
        self.assert_console_invalidated(browser)

        replacement = self.employee_login(username, replacement_password)
        self.assertEqual(self.post(replacement, "console_employee").status_code, 403)
        self.assertNotIn(SESSION_COOKIE, replacement.cookies)
