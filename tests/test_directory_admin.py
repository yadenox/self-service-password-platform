from unittest.mock import Mock, patch

from django.test import SimpleTestCase
from ldap3 import BASE, SUBTREE

from tests import test_directory as fixture
from utils.config.config_manager import ConfigurationError
from utils.ldap import directory_admin
from utils.ldap.ad_adapter import ADAdapter
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.openldap_adapter import OpenLDAPAdapter


DOMAIN = 'dc=example,dc=invalid'
PEOPLE = f'ou=people,{DOMAIN}'
GROUPS = f'ou=groups,{DOMAIN}'
USER_DN = f'uid=Alice,{PEOPLE}'
GROUP_DN = f'cn=Delegated,{GROUPS}'
GROUP_ID = fixture.REPLACEMENT_ID
USER_ID = fixture.STABLE_ID


class DirectoryAdministratorTests(SimpleTestCase):
    @staticmethod
    def adapter(kind, **overrides):
        config = {
            'ldap.type': 'ad' if kind is ADAdapter else 'openldap',
            'ldap.host': 'directory.example.invalid', 'ldap.domain': 'example.invalid',
            'ldap.base_dn': PEOPLE, 'ldap.groups_base_dn': GROUPS,
            'ldap.login_user': f'cn=service,{DOMAIN}', 'ldap.login_password': 'offline-fixture',
            **overrides,
        }
        adapter = kind(config=config)
        connection = fixture.DirectoryTests.make_connection()
        adapter.conn = connection
        adapter.server = Mock()
        return adapter, connection

    @staticmethod
    def ad_employee(**attrs):
        sample = fixture.DirectoryTests.ad_entry(**attrs)
        return fixture.Entry(USER_DN, **sample.entry_attributes_as_dict)

    @staticmethod
    def ad_group(dn=GROUP_DN, *, name='Delegated', group_type=-2147483646, stable_id=GROUP_ID):
        return fixture.Entry(dn, cn=[name], sAMAccountName=['ops-role'], objectClass=['top', 'group'],
                             objectGUID=[stable_id.bytes_le], groupType=[group_type])

    @staticmethod
    def ldap_group(dn=GROUP_DN, *, name='Delegated', object_class='groupOfNames'):
        return fixture.Entry(dn, cn=[name], objectClass=['top', object_class], entryUUID=[str(GROUP_ID)])

    def invoke(self, adapter, method, *args):
        with patch.object(directory_admin.LDAPFactory, 'create_adapter', return_value=adapter) as factory:
            result = method('default', *args)
        factory.assert_called_once_with()
        return result

    def assert_denied(self, code, adapter, method, *args):
        with self.assertRaises(LDAPException) as raised:
            self.invoke(adapter, method, *args)
        self.assertEqual(raised.exception.code, code)

    def test_resolves_only_a_live_unlocked_subject_in_employee_scope(self):
        adapter, connection = self.adapter(ADAdapter)
        connection.entries = [self.ad_employee()]
        self.assertEqual(self.invoke(adapter, directory_admin.resolve_user, 'alice'), {
            'username': 'Alice', 'stable_id': str(USER_ID),
        })
        self.assertEqual(connection.search.call_args.args[0], PEOPLE)
        connection.modify.assert_not_called()

    def test_locked_disabled_outside_scope_and_unknown_lock_state_are_denied(self):
        for kind, settings, employee, code in (
            (ADAdapter, {}, self.ad_employee(**{'msDS-User-Account-Control-Computed': [16]}), LDAPErrorCode.ACCOUNT_LOCKED),
            (ADAdapter, {}, self.ad_employee(userAccountControl=[514]), LDAPErrorCode.ACCOUNT_DISABLED),
            (ADAdapter, {'ldap.scope': {'excluded_ous': [PEOPLE]}}, self.ad_employee(), LDAPErrorCode.ACCOUNT_NOT_FOUND),
            (OpenLDAPAdapter, {'ldap.openldap.account_status': {'lock_detection': []}},
             fixture.DirectoryTests.openldap_entry(dn=USER_DN), LDAPErrorCode.SEARCH_FAILED),
        ):
            with self.subTest(code=code, directory=kind):
                adapter, connection = self.adapter(kind, **settings)
                connection.entries = [employee]
                self.assert_denied(code, adapter, directory_admin.check_membership, 'alice', str(USER_ID), [])
                connection.modify.assert_not_called()

    def test_explicit_user_grant_still_checks_stable_id_with_no_groups(self):
        adapter, connection = self.adapter(ADAdapter)
        connection.entries = [self.ad_employee()]
        self.assert_denied(LDAPErrorCode.SEARCH_FAILED, adapter, directory_admin.check_membership,
                           'alice', str(GROUP_ID), [])
        connection.search.assert_called_once()

    def test_ad_group_name_and_dn_are_bounded_and_validate_security_type(self):
        for reference, expected_scope, expected_base in (
            ('OPS-Role', SUBTREE, DOMAIN), (GROUP_DN.upper(), BASE, GROUP_DN.upper()),
        ):
            adapter, connection = self.adapter(ADAdapter)
            connection.entries = [self.ad_group()]
            group = self.invoke(adapter, directory_admin.resolve_group, reference)
            self.assertEqual(group, {'name': 'Delegated', 'dn': GROUP_DN, 'stable_id': str(GROUP_ID)})
            self.assertEqual(connection.search.call_args.args[0], expected_base)
            self.assertEqual(connection.search.call_args.kwargs['search_scope'], expected_scope)

        adapter, connection = self.adapter(ADAdapter)
        connection.entries = [self.ad_group(group_type=2)]
        self.assert_denied(LDAPErrorCode.INSUFFICIENT_PERMISSION, adapter, directory_admin.resolve_group, 'Delegated')

    def test_ambiguous_or_child_domain_group_does_not_resolve(self):
        adapter, connection = self.adapter(ADAdapter)
        connection.entries = [self.ad_group(), self.ad_group(f'cn=Delegated,ou=Other,{DOMAIN}')]
        self.assert_denied(LDAPErrorCode.SEARCH_FAILED, adapter, directory_admin.resolve_group, 'Delegated')

        adapter, connection = self.adapter(ADAdapter)
        foreign = f'cn=Delegated,ou=groups,dc=child,{DOMAIN}'
        self.assert_denied(LDAPErrorCode.INSUFFICIENT_PERMISSION, adapter, directory_admin.resolve_group, foreign)
        connection.search.assert_not_called()

    def test_openldap_group_escapes_exact_names_and_rejects_name_only_members(self):
        adapter, connection = self.adapter(OpenLDAPAdapter)
        name = 'Ops*(blue)'
        dn = f'cn={name},{GROUPS}'
        connection.entries = [self.ldap_group(dn, name=name)]
        result = self.invoke(adapter, directory_admin.resolve_group, name)
        self.assertEqual(result['dn'], dn)
        self.assertEqual(connection.search.call_args.args[0], GROUPS)
        self.assertIn(r'(cn=Ops\2a\28blue\29)', connection.search.call_args.args[1])

        adapter, connection = self.adapter(OpenLDAPAdapter)
        connection.entries = [self.ldap_group(object_class='posixGroup')]
        self.assert_denied(LDAPErrorCode.INSUFFICIENT_PERMISSION, adapter, directory_admin.resolve_group, GROUP_DN)

    def test_membership_follows_group_stable_id_across_rename(self):
        adapter, connection = self.adapter(ADAdapter)
        moved = f'cn=Renamed,ou=other,{DOMAIN}'

        def search(base, query, **kwargs):
            connection.entries = [self.ad_employee()] if base == PEOPLE else [self.ad_group(moved, name='Renamed')]

        connection.search.side_effect = search
        matches = self.invoke(adapter, directory_admin.check_membership, 'alice', str(USER_ID), [
            {'name': 'Delegated', 'dn': GROUP_DN, 'stable_id': str(GROUP_ID)},
        ])
        self.assertEqual(matches, {str(GROUP_ID)})
        group_query = connection.search.call_args_list[1]
        self.assertIn(f'(member={USER_DN})', group_query.args[1])
        binary_guid = ''.join(f'\\{byte:02x}' for byte in GROUP_ID.bytes_le)
        self.assertIn(f'(objectGUID={binary_guid})', group_query.args[1])
        self.assertNotIn('memberOf', group_query.kwargs['attributes'])
        self.assertEqual(connection.search.call_count, 3)

    def test_member_change_replacement_and_unsafe_relationships_are_rejected(self):
        for scenario in ('not_direct', 'replaced_group', 'replaced_user'):
            with self.subTest(scenario=scenario):
                adapter, connection = self.adapter(ADAdapter)
                calls = []

                def search(base, query, **kwargs):
                    if base == PEOPLE:
                        attrs = {'objectGUID': [GROUP_ID.bytes_le]} if scenario == 'replaced_user' and calls else {}
                        connection.entries = [self.ad_employee(**attrs)]
                        calls.append(base)
                    elif scenario == 'not_direct':
                        connection.entries = []
                    else:
                        connection.entries = [self.ad_group(stable_id=USER_ID if scenario == 'replaced_group' else GROUP_ID)]

                connection.search.side_effect = search
                group = {'stable_id': str(GROUP_ID)}
                if scenario == 'not_direct':
                    self.assertEqual(self.invoke(adapter, directory_admin.check_membership, 'alice', str(USER_ID), [group]), set())
                else:
                    self.assert_denied(LDAPErrorCode.SEARCH_FAILED, adapter, directory_admin.check_membership,
                                       'alice', str(USER_ID), [group])

    def test_openldap_membership_only_uses_member_dn_attributes(self):
        adapter, connection = self.adapter(OpenLDAPAdapter)

        def search(base, query, **kwargs):
            if base == PEOPLE:
                connection.entries = [fixture.DirectoryTests.openldap_entry(dn=USER_DN)]
            else:
                self.assertEqual(base, GROUPS)
                self.assertIn(f'(|(member={USER_DN})(uniqueMember={USER_DN}))', query)
                self.assertIn(f'(entryUUID={GROUP_ID})', query)
                self.assertNotIn('memberUid', query)
                connection.entries = [self.ldap_group(object_class='groupOfUniqueNames')]

        connection.search.side_effect = search
        self.assertEqual(self.invoke(adapter, directory_admin.check_membership, 'alice', str(USER_ID), [
            {'stable_id': str(GROUP_ID)},
        ]), {str(GROUP_ID)})

    def test_invalid_realm_or_cross_realm_group_never_opens_a_connection(self):
        with patch.object(directory_admin.LDAPFactory, 'create_adapter') as factory:
            with self.assertRaises(ConfigurationError):
                directory_admin.resolve_user('different', 'alice')
            with self.assertRaises(LDAPException):
                directory_admin.check_membership('default', 'alice', str(USER_ID), [
                    {'realm': 'different', 'stable_id': str(GROUP_ID)},
                ])
        factory.assert_not_called()
