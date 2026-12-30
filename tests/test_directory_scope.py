from unittest.mock import Mock, patch

from django.test import SimpleTestCase
from ldap3 import BASE

from tests import test_directory as directory
from utils.ldap.ad_adapter import ADAdapter
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.openldap_adapter import OpenLDAPAdapter


DOMAIN = 'dc=example,dc=invalid'
PEOPLE = f'ou=people,{DOMAIN}'
FIRST = f'ou=first,{PEOPLE}'
SECOND = f'ou=second,{PEOPLE}'
EXCLUDED = f'ou=excluded,{SECOND}'
GROUP = rf'cn=Reset\, Staff,ou=groups,{DOMAIN}'
GROUP_VARIANT = rf'CN=RESET\2c STAFF,OU=GROUPS,{DOMAIN.upper()}'
OTHER_GROUP = f'cn=Other,ou=groups,{DOMAIN}'
SERVICE = f'cn=service,ou=operators,{DOMAIN}'


class AccountScopeTests(SimpleTestCase):
    def adapter(self, scope, *, kind=OpenLDAPAdapter, read_only=False, options=None):
        config = {
            'ldap.host': 'directory.invalid', 'ldap.domain': 'example.invalid',
            'ldap.base_dn': PEOPLE, 'ldap.login_user': SERVICE, 'ldap.login_password': 'fixture-only',
            'ldap.scope': scope, **(options or {}),
        }
        adapter = kind(config=config, read_only=read_only)
        adapter.server = Mock()
        adapter.conn = directory.DirectoryTests.make_connection()
        results = {}

        def search(base, *args, **kwargs):
            adapter.conn.entries = list(results.get(adapter._dn_key(base), ()))
            return bool(adapter.conn.entries)

        adapter.conn.search.side_effect = search

        def entries(base, *values):
            results[adapter._dn_key(base)] = values

        return adapter, entries

    @staticmethod
    def alice(ou, **attributes):
        return directory.DirectoryTests.openldap_entry(dn=f'uid=Alice,{ou}', **attributes)

    def assert_error(self, code, function, *args):
        with self.assertRaises(LDAPException) as raised:
            function(*args)
        self.assertEqual(raised.exception.code, code)

    def test_searches_all_allowed_branches_and_counts_nested_ous_once(self):
        adapter, entries = self.adapter({'allowed_ous': [FIRST, EXCLUDED, SECOND]})
        entries(SECOND, self.alice(EXCLUDED, mail=['alice@example.invalid']))
        identity = adapter.resolve_identity('alice', mail='alice@example.invalid')
        self.assertEqual(identity['dn'], f'uid=Alice,{EXCLUDED}')
        self.assertEqual([call.args[0] for call in adapter.conn.search.call_args_list], [FIRST, SECOND])

    def test_duplicate_inside_exclusion_prevents_a_write_in_any_allowed_branch(self):
        adapter, entries = self.adapter({'allowed_ous': [FIRST, SECOND], 'excluded_ous': [EXCLUDED]})
        entries(FIRST, self.alice(FIRST))
        entries(SECOND, self.alice(EXCLUDED, entryUUID=[str(directory.REPLACEMENT_ID)]))
        self.assert_error(LDAPErrorCode.SEARCH_FAILED, adapter.reset_password, 'alice', 'new-fixture-password')
        self.assertEqual([call.args[0] for call in adapter.conn.search.call_args_list], [FIRST, SECOND])
        adapter.conn.modify.assert_not_called()

    def test_branch_search_error_after_a_match_prevents_a_write(self):
        adapter, entries = self.adapter({'allowed_ous': [FIRST, SECOND]})
        entries(FIRST, self.alice(FIRST))
        search = adapter.conn.search.side_effect

        def query(base, *args, **kwargs):
            if base == SECOND:
                adapter.conn.result = {'result': 50}
            return search(base, *args, **kwargs)

        adapter.conn.search.side_effect = query
        self.assert_error(LDAPErrorCode.SEARCH_FAILED, adapter.reset_password, 'alice', 'new-fixture-password')
        adapter.conn.modify.assert_not_called()

    def test_exclusion_applies_before_allowed_group_to_account_reads_and_writes(self):
        adapter, entries = self.adapter({'excluded_ous': [EXCLUDED], 'allowed_groups': [GROUP]})
        entries(PEOPLE, self.alice(EXCLUDED, memberOf=[GROUP_VARIANT]))
        for function, arguments in (
            (adapter.search_user, ('alice', ['mail'])), (adapter.get_user_groups, ('alice',)),
            (adapter.get_account_status, ('alice',)), (adapter.unlock_account, ('alice',)),
        ):
            with self.subTest(operation=function.__name__):
                self.assert_error(LDAPErrorCode.ACCOUNT_NOT_FOUND, function, *arguments)
        with patch('utils.ldap.openldap_adapter.Connection') as employee_bind:
            self.assert_error(LDAPErrorCode.ACCOUNT_NOT_FOUND, adapter.authenticate, 'alice', 'fixture-password')
        employee_bind.assert_not_called()
        adapter.conn.modify.assert_not_called()

    def test_accounts_returned_from_an_unexpected_branch_or_domain_are_rejected(self):
        adapter, entries = self.adapter({'allowed_ous': [FIRST, SECOND]})
        for ou in (SECOND, 'ou=first,ou=people,dc=other,dc=invalid'):
            with self.subTest(ou=ou):
                entries(FIRST, self.alice(ou))
                self.assert_error(LDAPErrorCode.SEARCH_FAILED, adapter.resolve_identity, 'alice')
        adapter.conn.modify.assert_not_called()

    def test_any_direct_group_dn_matches_and_revocation_blocks_the_write(self):
        adapter, entries = self.adapter({'allowed_ous': [FIRST], 'allowed_groups': [OTHER_GROUP, GROUP]})
        entries(FIRST, self.alice(FIRST, memberOf=[GROUP_VARIANT]))
        adapter.resolve_identity('alice')
        self.assertIn('memberOf', adapter.conn.search.call_args.kwargs['attributes'])
        entries(FIRST, self.alice(FIRST, memberOf=[f'cn=Reset\\, Staff,ou=groups,dc=other,dc=invalid']))
        self.assert_error(LDAPErrorCode.ACCOUNT_NOT_FOUND, adapter.reset_password, 'alice', 'new-fixture-password')
        adapter.conn.modify.assert_not_called()

    def test_ad_rechecks_group_after_user_bind_before_change(self):
        adapter, entries = self.adapter({'allowed_groups': [GROUP]}, kind=ADAdapter)
        dn = f'cn=Alice,{FIRST}'

        def ad_entry(groups):
            sample = directory.DirectoryTests.ad_entry(memberOf=groups)
            return directory.Entry(dn, **sample.entry_attributes_as_dict)

        entries(PEOPLE, ad_entry([GROUP_VARIANT]))
        connection = directory.DirectoryTests.make_connection()

        def bind(**kwargs):
            entries(PEOPLE, ad_entry([OTHER_GROUP]))
            return True

        connection.bind.side_effect = bind
        with patch('utils.ldap.ad_adapter.Connection', return_value=connection):
            self.assert_error(LDAPErrorCode.ACCOUNT_NOT_FOUND, adapter.change_password, 'alice', 'old', 'new')
        connection.modify.assert_not_called()
        adapter.conn.modify.assert_not_called()

    def test_openldap_without_overlay_proves_dn_membership_in_the_configured_group(self):
        adapter, entries = self.adapter(
            {'allowed_groups': [OTHER_GROUP, GROUP]}, options={'ldap.openldap.memberof_overlay': False},
        )
        entries(PEOPLE, self.alice(FIRST))
        entries(GROUP, directory.Entry(GROUP_VARIANT))
        adapter.resolve_identity('alice')
        query = adapter.conn.search.call_args
        self.assertEqual(query.args[0], GROUP)
        self.assertEqual(query.kwargs['search_scope'], BASE)
        self.assertEqual(query.kwargs['attributes'], ['1.1'])
        self.assertIn(f'(member=uid=Alice,{FIRST})', query.args[1])
        self.assertNotIn('memberUid', query.args[1])
        entries(GROUP, directory.Entry(OTHER_GROUP))
        self.assert_error(LDAPErrorCode.SEARCH_FAILED, adapter.resolve_identity, 'alice')

    def test_service_account_groups_can_be_read_outside_the_employee_scope(self):
        adapter, entries = self.adapter({'allowed_ous': [FIRST], 'allowed_groups': [GROUP]})
        entries(SERVICE, directory.Entry(SERVICE, memberOf=[OTHER_GROUP]))
        self.assertEqual(adapter.get_service_account_groups(), (True, [OTHER_GROUP]))
        adapter.conn.search.assert_called_once()
        self.assertEqual(adapter.conn.search.call_args.args[0], SERVICE)
        self.assertEqual(adapter.conn.search.call_args.kwargs['search_scope'], BASE)

    def test_read_only_diagnosis_distinguishes_outside_and_excludes_details(self):
        adapter, entries = self.adapter({'allowed_ous': [FIRST], 'allowed_groups': [GROUP]}, read_only=True)
        entries(PEOPLE, self.alice(SECOND, memberOf=[GROUP], mail=['alice@example.invalid']))
        report = adapter.diagnose_scope('alice')
        self.assertEqual(report, {
            'eligible': False, 'reason': 'outside_ou', 'match': 'unique', 'ou': 'outside', 'group': 'unknown',
            'disabled': None, 'expired': None, 'protected': None, 'locked': None,
        })
        self.assertEqual(adapter.conn.search.call_args.kwargs['attributes'], ['uid'])
        adapter.conn.modify.assert_not_called()
        adapter.conn.extend.standard.modify_password.assert_not_called()

    def test_diagnosis_combines_scope_and_state_from_the_same_entry(self):
        adapter, entries = self.adapter({'allowed_ous': [FIRST, SECOND], 'allowed_groups': [GROUP]}, read_only=True)
        entries(SECOND, self.alice(SECOND, memberOf=[GROUP], pwdAccountLockedTime=['20200101000000Z']))
        report = adapter.diagnose_scope('alice')
        self.assertEqual((report['reason'], report['locked'], report['group']), ('locked', True, 'allowed'))
        self.assertEqual(adapter.conn.search.call_count, 2)
        entries(FIRST, self.alice(FIRST))
        report = adapter.diagnose_scope('alice')
        self.assertEqual((report['reason'], report['match'], report['locked']), ('ambiguous', 'ambiguous', None))
        adapter.conn.modify.assert_not_called()
