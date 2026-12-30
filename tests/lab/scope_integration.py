import json
import sys
from copy import deepcopy

from ldap3 import MODIFY_REPLACE

from tests.lab.openldap import ADMIN, GROUPS, HOST, OPERATOR, PEOPLE, OpenLDAPLab
from tests.lab.openldap_integration import OpenLDAPLabTestCase, post_form
from utils.ldap.errors import LDAPErrorCode, LDAPException


EAST = f"ou=east,{PEOPLE}"
WEST = f"ou=west,{PEOPLE}"
TEAM = f"ou=team,{EAST}"
EXCLUDED = f"ou=restricted,{EAST}"
OUTSIDE = f"ou=outside,{PEOPLE}"


def child_dn(username, base):
    return f"uid={username},{base}"


def verify_realm_scope():
    from config.wsgi import application
    from django.test import Client
    from django.urls import reverse

    from utils.config.realms import use_realm
    from utils.ldap.factory import LDAPFactory

    assert callable(application)
    inputs = json.load(sys.stdin)
    username = inputs["username"]
    with use_realm("alpha"), LDAPFactory.create_adapter() as directory:
        assert directory.resolve_identity(username)["stable_id"] == inputs["stable_id"]
    with use_realm("beta"), LDAPFactory.create_adapter() as directory:
        try:
            directory.resolve_identity(username)
        except LDAPException as error:
            assert error.code == LDAPErrorCode.ACCOUNT_NOT_FOUND, error.code
        else:
            raise AssertionError("Beta accepted a member only enrolled in Alpha")

    for realm, expected in (("beta", False), ("alpha", True)):
        browser = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
        page = browser.get(reverse("changePassword"), {"realm": realm}, secure=True)
        assert page.status_code == 200, page.status_code
        result = post_form(browser, "api_change_password", {
            "realm": realm, "username": username, "old_password": inputs["old_password"],
            "new_password": inputs["new_password"], "confirm_password": inputs["new_password"],
        })
        assert result["success"] is expected, (realm, result.get("error_code"))


class OpenLDAPEmployeeScopeTests(OpenLDAPLabTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with cls.lab.connection(ADMIN) as conn:
            for dn, name in ((EAST, "east"), (WEST, "west"), (TEAM, "team"),
                             (EXCLUDED, "restricted"), (OUTSIDE, "outside")):
                cls.lab.add(conn, dn, ["organizationalUnit"], ou=name)

    def group(self, name, members):
        dn = f"cn={name},{GROUPS}"
        with self.lab.connection(ADMIN) as conn:
            self.lab.add(conn, dn, ["groupOfNames"], cn=name, member=members)
        self.addCleanup(self.delete_entry, dn)
        return dn

    @staticmethod
    def policy(*groups):
        return {
            "allowed_ous": [EAST, WEST, TEAM],
            "excluded_ous": [EXCLUDED],
            "allowed_groups": list(groups),
        }

    def scoped_directory(self, *groups):
        return self.adapter(**{
            "ldap.scope": self.policy(*groups),
            "ldap.openldap.memberof_overlay": False,
            "ldap.groups_base_dn": GROUPS,
        })

    def assert_directory_error(self, code, function, *args):
        with self.assertRaises(LDAPException) as error:
            function(*args)
        self.assertEqual(error.exception.code, code)

    def test_union_of_ous_and_direct_group_membership_with_exclusion(self):
        east, east_old = self.person("eligible-east", dn=child_dn("eligible-east", TEAM))
        west, _ = self.person("eligible-west", dn=child_dn("eligible-west", WEST))
        excluded, _ = self.person("excluded-employee", dn=child_dn("excluded-employee", EXCLUDED))
        outside, _ = self.person("outside-employee", dn=child_dn("outside-employee", OUTSIDE))
        self.person("no-group", dn=child_dn("no-group", EAST))
        nested, _ = self.person("nested-member", dn=child_dn("nested-member", EAST))
        inner_group = self.group("scope-nested", [nested])
        east_group = self.group("scope-east", [east, excluded, outside, inner_group])
        west_group = self.group("scope-west", [west])

        with self.scoped_directory(east_group, west_group) as directory:
            identity = directory.resolve_identity("eligible-east")
            self.assertEqual(identity["dn"], east)
            self.assertEqual(identity["stable_id"], self.lab.attribute(east, "entryUUID")[0].decode())
            new_password = self.form_password()
            self.assertTrue(directory.change_password("eligible-east", east_old, new_password)[0])
        self.assertTrue(self.binds(east, new_password))
        self.assertFalse(self.binds(east, east_old))

        with self.scoped_directory(east_group, west_group) as directory:
            self.assertEqual(directory.resolve_identity("eligible-west")["dn"], west)
        for username in ("excluded-employee", "outside-employee", "no-group", "nested-member"):
            with self.subTest(username=username), self.scoped_directory(east_group, west_group) as directory:
                self.assert_directory_error(LDAPErrorCode.ACCOUNT_NOT_FOUND, directory.resolve_identity, username)

        with self.adapter() as legacy:
            self.assertEqual(legacy.resolve_identity("outside-employee")["dn"], outside)

    def test_duplicate_account_across_allowed_ous_is_rejected(self):
        east, _ = self.person("duplicate", dn=child_dn("duplicate", EAST))
        west, _ = self.person("duplicate", dn=child_dn("duplicate", WEST))
        group = self.group("scope-duplicates", [east, west])
        with self.scoped_directory(group) as directory:
            self.assert_directory_error(LDAPErrorCode.SEARCH_FAILED, directory.resolve_identity, "duplicate")

    def test_membership_removed_after_resolution_blocks_writes(self):
        username = "departing-employee"
        dn, old = self.person(username, dn=child_dn(username, EAST))
        group = self.group("scope-revocable", [dn, OPERATOR])
        self.lock(dn)
        password_before = self.lab.attribute(dn, "userPassword")
        lock_before = self.lab.attribute(dn, "pwdAccountLockedTime")

        with self.scoped_directory(group) as directory:
            self.assertEqual(directory.resolve_identity(username)["dn"], dn)
            with self.lab.connection(ADMIN) as conn:
                self.assertTrue(conn.modify(group, {"member": [(MODIFY_REPLACE, [OPERATOR])]}), conn.result)
            offset = self.lab.access_log.stat().st_size
            for method, args in (
                (directory.change_password, (username, old, self.form_password())),
                (directory.reset_password, (username, self.form_password())),
                (directory.unlock_account, (username,)),
            ):
                with self.subTest(method=method.__name__):
                    self.assert_directory_error(LDAPErrorCode.ACCOUNT_NOT_FOUND, method, *args)

        with self.lab.access_log.open("rb") as log:
            log.seek(offset)
            self.assertNotRegex(log.read().decode(), r" op=\d+ (?:MOD|EXT)\b")
        self.assertEqual(self.lab.attribute(dn, "userPassword"), password_before)
        self.assertEqual(self.lab.attribute(dn, "pwdAccountLockedTime"), lock_before)

    def test_shared_account_and_group_dns_across_realms_do_not_share_membership(self):
        username = "same-scope-employee"
        old = self.form_password()
        new = self.form_password()
        dn = child_dn(username, EAST)
        self.addCleanup(self.delete_entry, dn)
        other = OpenLDAPLab(self.stack, self.prefix)
        name = "scope-shared"
        group = f"cn={name},{GROUPS}"
        self.addCleanup(self.delete_entry, group)
        with other.connection(ADMIN) as conn:
            other.add(conn, EAST, ["organizationalUnit"], ou="east")
        for lab, member in ((self.lab, dn), (other, OPERATOR)):
            with lab.connection(ADMIN) as conn:
                lab.add_person(conn, username, old, dn=dn)
                lab.add(conn, group, ["groupOfNames"], cn=name, member=[member])
        stable_id = self.lab.attribute(dn, "entryUUID")[0].decode()
        self.assertNotEqual(other.attribute(dn, "entryUUID")[0].decode(), stable_id)
        self.assertTrue(self.binds(dn, old))
        self.assertTrue(self.binds(dn, old, lab=other))

        def configure(config):
            template = config.pop("ldap")
            config["auth"].update(provider="", providers=[])
            config["realms"] = {}
            for realm, lab in (("alpha", self.lab), ("beta", other)):
                ldap = self.production_ldap(lab, deepcopy(template))
                ldap["scope"] = {"allowed_ous": [EAST], "allowed_groups": [group]}
                config["realms"][realm] = {"label": realm.title(), "ldap": ldap, "providers": []}

        env = self.production_environment(configure)
        self.run_production(
            env, "-c", "from tests.lab.scope_integration import verify_realm_scope\nverify_realm_scope()",
            input=json.dumps({"username": username, "stable_id": stable_id, "old_password": old, "new_password": new}),
        )
        self.assertTrue(self.binds(dn, new))
        self.assertFalse(self.binds(dn, old))
        self.assertTrue(self.binds(dn, old, lab=other))
        self.assertFalse(self.binds(dn, new, lab=other))
