from contextlib import ExitStack, contextmanager
from unittest.mock import patch
from uuid import UUID

from django.test import SimpleTestCase
from ldap3 import BASE
from ldap3.core.exceptions import LDAPSessionTerminatedByServerError

from tests.lab.samba import OPERATORS, OPERATOR, PORTAL_DISTRIBUTION, PORTAL_REVIEWERS, READER, SambaLab, password
from utils.ldap import directory_admin
from utils.ldap.ad_adapter import ADAdapter
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.security_validator import LDAPSecurityValidator


class SambaIntegrationTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.lab = SambaLab(stack)

    @contextmanager
    def adapter(self, account=OPERATOR, authentication="simple", **overrides):
        config = self.lab.adapter_config(account, authentication)
        config.update(overrides)
        with patch("utils.ldap.security_validator.get_config", return_value=config):
            with ADAdapter(config=config) as adapter:
                yield adapter

    def test_identity_has_object_guid_and_user_can_bind(self):
        username = "lab-lookup"
        with self.adapter() as adapter:
            identity = adapter.resolve_identity(username, mail=f"{username}@sspp.invalid")
            dn = self.lab.accounts[username]
            self.assertEqual(identity["username"], username)
            self.assertEqual(identity["dn"], dn)
            self.assertTrue(adapter.conn.search(dn, "(objectClass=user)", BASE, attributes=["objectGUID"]))
            raw_guid = adapter.conn.response[0]["raw_attributes"]["objectGUID"][0]
            self.assertEqual(identity["stable_id"], str(UUID(bytes_le=raw_guid)))
            self.assertTrue(adapter.authenticate(username, self.lab.secrets[username])[0])

    def test_administrator_grant_resolves_only_direct_security_group_membership(self):
        config = self.lab.adapter_config(READER, "simple")
        with patch.object(directory_admin.LDAPFactory, "create_adapter", side_effect=lambda: ADAdapter(config=config)):
            group = directory_admin.resolve_group("default", "lab-portal-reviewers")
            self.assertEqual(group["dn"], PORTAL_REVIEWERS)
            self.assertEqual(directory_admin.resolve_group("default", group["dn"]), group)
            with self.assertRaises(LDAPException) as denied:
                directory_admin.resolve_group("default", PORTAL_DISTRIBUTION)
            self.assertEqual(denied.exception.code, LDAPErrorCode.INSUFFICIENT_PERMISSION)

            member = directory_admin.resolve_user("default", "lab-lookup")
            nonmember = directory_admin.resolve_user("default", "lab-self")
            self.assertEqual(directory_admin.check_membership("default", **member, groups=[group]), {group["stable_id"]})
            self.assertEqual(directory_admin.check_membership("default", **nonmember, groups=[group]), set())

    def test_strict_service_account_validation_for_outside_ou_account(self):
        options = {"ldap.security": {
            "validate_permissions_on_startup": True,
            "validation_mode": "strict",
            "recommended_groups": [{"dn": OPERATORS}],
            "require_recommended_group": True,
        }}
        with self.adapter(**options) as adapter:
            self.assertTrue(LDAPSecurityValidator(adapter).validate_service_account()[0])
        with self.adapter(READER, **options) as adapter:
            self.assertFalse(LDAPSecurityValidator(adapter).validate_service_account()[0])

    def test_ntlm_binding_stops_when_samba_terminates_sicily_session(self):
        with self.assertRaises(LDAPException) as error:
            with self.adapter(authentication="ntlm"):
                self.fail("The Ubuntu 24.04 Samba DC accepted the ldap3 Sicily bind")
        self.assertEqual(error.exception.code, LDAPErrorCode.CONNECTION_FAILED)
        self.assertIsInstance(error.exception.__cause__, LDAPSessionTerminatedByServerError)

    def test_self_change_uses_user_binding_and_binary_password(self):
        username = "lab-self"
        old = self.lab.secrets[username]
        new = password()
        with self.adapter(READER) as adapter:
            self.assertTrue(adapter.change_password(username, old, new)[0])
        self.assertTrue(self.lab.binds(username, new))
        self.assertFalse(self.lab.binds(username, old))

    def test_wrong_old_password_leaves_password_unchanged(self):
        username = "lab-wrong"
        with self.adapter(READER) as adapter, self.assertRaises(LDAPException) as error:
            adapter.change_password(username, password(), password())
        self.assertEqual(error.exception.code, LDAPErrorCode.INVALID_CREDENTIALS)
        self.assertTrue(self.lab.binds(username, self.lab.secrets[username]))

    def test_reset_is_only_allowed_with_delegated_permission(self):
        username = "lab-reset"
        old = self.lab.secrets[username]
        new = password()
        with self.adapter(READER) as adapter, self.assertRaises(LDAPException) as error:
            adapter.reset_password(username, new)
        self.assertEqual(error.exception.code, LDAPErrorCode.INSUFFICIENT_PERMISSION)
        self.assertTrue(self.lab.binds(username, old))
        with self.adapter() as adapter:
            self.assertTrue(adapter.reset_password(username, new)[0])
        self.assertTrue(self.lab.binds(username, new))
        self.assertFalse(self.lab.binds(username, old))

    def test_unlock_only_allowed_with_delegated_lockout_attribute_write(self):
        username = "lab-locked"
        secret = self.lab.secrets[username]
        for _ in range(3):
            self.assertFalse(self.lab.binds(username, password()))
        self.assertFalse(self.lab.binds(username, secret))
        with self.adapter(READER) as adapter:
            self.assertEqual(adapter.is_account_locked(username), (True, True))
            with self.assertRaises(LDAPException) as error:
                adapter.unlock_account(username)
            self.assertEqual(error.exception.code, LDAPErrorCode.INSUFFICIENT_PERMISSION)
            self.assertEqual(adapter.is_account_locked(username), (True, True))
        with self.adapter() as adapter:
            self.assertTrue(adapter.unlock_account(username)[0])
            self.assertEqual(adapter.is_account_locked(username), (True, False))
            self.assertEqual(adapter.unlock_account(username), (True, "账号当前未锁定"))
        self.assertTrue(self.lab.binds(username, secret))

    def test_scope_and_account_protection_reject_directory_writes(self):
        for username, code in (
            ("lab-disabled", LDAPErrorCode.ACCOUNT_DISABLED),
            ("lab-protected", LDAPErrorCode.INSUFFICIENT_PERMISSION),
            ("lab-outside", LDAPErrorCode.ACCOUNT_NOT_FOUND),
        ):
            with self.subTest(username=username), self.adapter() as adapter:
                with patch.object(adapter.conn, "modify", wraps=adapter.conn.modify) as modify:
                    with self.assertRaises(LDAPException) as error:
                        adapter.reset_password(username, password())
                    self.assertEqual(error.exception.code, code)
                    modify.assert_not_called()

    def test_tls_rejects_untrusted_ca_and_hostname_mismatch(self):
        for overrides in ({"ldap.ad.tls.ca_certs_file": ""}, {"ldap.host": "127.0.0.1"}):
            with self.subTest(overrides=overrides), self.assertRaises(LDAPException) as error:
                with self.adapter(**overrides):
                    self.fail("LDAP accepted a certificate that does not match the trust configuration")
            self.assertEqual(error.exception.code, LDAPErrorCode.CONNECTION_FAILED)
