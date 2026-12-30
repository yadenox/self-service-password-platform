from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
from uuid import UUID

from django.test import SimpleTestCase
from ldap3 import BASE, MODIFY_ADD, MODIFY_DELETE, MODIFY_REPLACE, NTLM, SIMPLE
from ldap3.core.exceptions import LDAPInvalidCredentialsResult, LDAPSocketReceiveError

from utils.ldap.ad_adapter import ADAdapter
from utils.ldap.channel_binding import channel_binding_supported
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.factory import LDAPFactory
from utils.ldap.openldap_adapter import OpenLDAPAdapter
from utils.ldap.security_validator import LDAPSecurityValidator


BASE_DN = 'dc=example,dc=invalid'
USER_DN = f'uid=Alice,ou=People,{BASE_DN}'
GROUP_DN = f'cn=admins,ou=Groups,{BASE_DN}'
STABLE_ID = UUID('c35aa8a0-8c3e-11ee-992e-0242ac120002')
REPLACEMENT_ID = UUID('c35aa8a0-8c3e-11ee-992e-0242ac120003')


class Entry:
    def __init__(self, dn, **attributes):
        self.entry_dn = dn
        self.entry_attributes_as_dict = {key: value for key, value in attributes.items() if value is not None}
        self.entry_raw_attributes = {
            key: [value if isinstance(value, bytes) else str(value).encode('utf-8') for value in values]
            for key, values in self.entry_attributes_as_dict.items()
        }

    def __getitem__(self, key):
        return self.entry_attributes_as_dict[key][0]


class DirectoryTests(SimpleTestCase):
    def make_adapter(self, adapter_type, options=None, *, read_only=False):
        options = {
            'ldap.host': 'directory.invalid',
            'ldap.domain': 'example.invalid',
            'ldap.base_dn': BASE_DN,
            'ldap.login_user': 'offline-service',
            'ldap.login_password': 'offline-service-password',
            **(options or {}),
        }
        module = 'ad_adapter' if adapter_type is ADAdapter else 'openldap_adapter'
        with patch(f'utils.ldap.{module}.get_config', return_value=options):
            adapter = adapter_type(read_only=read_only)
        adapter.conn = self.make_connection()
        adapter.server = Mock()
        return adapter

    @staticmethod
    def make_connection():
        connection = Mock()
        connection.bound = True
        connection.bind.return_value = True
        connection.result = {'result': 0}
        connection.response = []
        connection.modify.return_value = True
        connection.extend.standard.modify_password.return_value = True
        return connection

    @staticmethod
    def ad_entry(**extra):
        return Entry(USER_DN, **{
            'sAMAccountName': ['Alice'],
            'objectGUID': [STABLE_ID.bytes_le],
            'userAccountControl': [512],
            'msDS-User-Account-Control-Computed': [0],
            'lockoutTime': [0],
            **extra,
        })

    @staticmethod
    def openldap_entry(*, dn=USER_DN, **extra):
        return Entry(dn, **{'uid': ['Alice'], 'entryUUID': [str(STABLE_ID)], **extra})

    def assert_directory_error(self, code, action, *args, **kwargs):
        with self.assertRaises(LDAPException) as raised:
            action(*args, **kwargs)
        self.assertEqual(raised.exception.code, code)

    def test_supported_authentication_methods_keep_defaults_and_accept_mixed_case(self):
        for adapter_type, options, expected in (
            (ADAdapter, {}, NTLM),
            (ADAdapter, {'ldap.ad.authentication': 'NtLm'}, NTLM),
            (ADAdapter, {'ldap.ad.authentication': 'SiMpLe'}, SIMPLE),
            (OpenLDAPAdapter, {}, SIMPLE),
            (OpenLDAPAdapter, {'ldap.openldap.authentication': 'SiMpLe'}, SIMPLE),
        ):
            with self.subTest(adapter_type=adapter_type, options=options):
                self.assertEqual(self.make_adapter(adapter_type, options).authentication, expected)

    def test_invalid_authentication_configuration_prevents_binding(self):
        for ldap_type, unsupported in (('ad', 'sasl'), ('openldap', 'ntlm')):
            with patch(f'utils.ldap.{ldap_type}_adapter.Connection') as connection:
                for method in (unsupported, '', None, 1, ['simple'], ' simple '):
                    with self.subTest(ldap_type=ldap_type, method=method):
                        field = f'ldap.{ldap_type}.authentication'
                        config = {
                            'ldap.type': ldap_type,
                            'ldap.host': 'directory.invalid',
                            'ldap.domain': 'example.invalid',
                            'ldap.base_dn': BASE_DN,
                            'ldap.login_user': 'offline-service',
                            'ldap.login_password': 'offline-service-password',
                            field: method,
                        }
                        with self.assertRaises(LDAPException) as error:
                            with LDAPFactory.create_adapter(config=config):
                                self.fail("Invalid authentication configuration opened a connection")
                        self.assertEqual(error.exception.code, LDAPErrorCode.CONFIGURATION_ERROR)
                        self.assertIn(field, str(error.exception))
                connection.assert_not_called()

    def test_unique_lookup_escapes_both_filters_and_checks_template(self):
        adapter = self.make_adapter(OpenLDAPAdapter, {
            'ldap.search_filter': '(&(uid={username})(objectClass=inetOrgPerson))',
            'ldap.user_dn_template': f'uid={{username}},ou=People,{BASE_DN}',
        })
        username = 'ali*(ce)'
        adapter.conn.entries = [self.openldap_entry(
            dn=f'uid={username},ou=People,{BASE_DN}', uid=[username],
        )]
        identity = adapter.resolve_identity(username)
        self.assertEqual(identity['stable_id'], str(STABLE_ID))
        self.assertEqual(
            adapter.conn.search.call_args.args[1],
            r'(&(uid=ali\2a\28ce\29)(&(uid=ali\2a\28ce\29)(objectClass=inetOrgPerson)))',
        )
        adapter.conn.entries = [self.openldap_entry(
            dn=f'uid={username},ou=Other,{BASE_DN}', uid=[username],
        )]
        self.assert_directory_error(LDAPErrorCode.ACCOUNT_NOT_FOUND, adapter.resolve_identity, username)

    def test_duplicate_and_incomplete_lookup_block_writes(self):
        adapter = self.make_adapter(OpenLDAPAdapter)
        adapter.conn.entries = [self.openldap_entry(), self.openldap_entry()]
        self.assert_directory_error(LDAPErrorCode.SEARCH_FAILED, adapter.reset_password, 'Alice', 'new')
        adapter.conn.entries = [self.openldap_entry()]
        adapter.conn.result = {'result': 4}
        self.assert_directory_error(LDAPErrorCode.SEARCH_FAILED, adapter.reset_password, 'Alice', 'new')
        adapter.conn.result = {'result': 0}
        adapter.conn.response = [{'type': 'searchResRef'}]
        self.assert_directory_error(LDAPErrorCode.SEARCH_FAILED, adapter.reset_password, 'Alice', 'new')
        adapter.conn.modify.assert_not_called()

    def test_identity_keeps_directory_name_and_checks_complete_mail_in_one_search(self):
        adapter = self.make_adapter(OpenLDAPAdapter)
        adapter.conn.entries = [self.openldap_entry(mail=['alice@example.invalid'])]
        identity = adapter.resolve_identity('alice', mail='ALICE@example.invalid')
        self.assertEqual(identity, {'username': 'Alice', 'dn': USER_DN, 'stable_id': str(STABLE_ID)})
        adapter.conn.search.assert_called_once()
        self.assert_directory_error(
            LDAPErrorCode.ACCOUNT_NOT_FOUND, adapter.resolve_identity, 'alice', mail='alice@other.invalid',
        )

    def test_missing_stable_id_and_unreadable_status_block_writes(self):
        adapter = self.make_adapter(ADAdapter)
        for values in ({'objectGUID': None}, {'objectGUID': [b'bad']}, {'userAccountControl': None}):
            with self.subTest(values=values):
                adapter.conn.entries = [self.ad_entry(**values)]
                self.assert_directory_error(LDAPErrorCode.SEARCH_FAILED, adapter.reset_password, 'Alice', 'new')
        adapter.conn.modify.assert_not_called()

    def test_cached_target_detects_replacement_for_every_write_and_for_attribute_reads(self):
        adapter = self.make_adapter(OpenLDAPAdapter)
        adapter.conn.entries = [self.openldap_entry()]
        identity = adapter.resolve_identity('Alice')
        identity['stable_id'] = str(REPLACEMENT_ID)
        adapter.conn.entries = [self.openldap_entry(entryUUID=[str(REPLACEMENT_ID)])]
        for action, args in (
            (adapter.reset_password, ('Alice', 'new')),
            (adapter.change_password, ('Alice', 'old', 'new')),
            (adapter.unlock_account, ('Alice',)),
            (adapter.search_user, ('Alice', ['mail'])),
        ):
            with self.subTest(action=action.__name__):
                self.assert_directory_error(LDAPErrorCode.SEARCH_FAILED, action, *args)
        adapter.conn.modify.assert_not_called()

    def test_cached_target_detects_move_even_when_uuid_is_unchanged(self):
        adapter = self.make_adapter(OpenLDAPAdapter)
        adapter.conn.entries = [self.openldap_entry()]
        adapter.resolve_identity('Alice')
        adapter.conn.entries = [self.openldap_entry(dn=f'uid=Alice,ou=Other,{BASE_DN}')]
        self.assert_directory_error(LDAPErrorCode.SEARCH_FAILED, adapter.unlock_account, 'Alice')
        adapter.conn.modify.assert_not_called()

    def test_protected_service_user_configured_user_group_and_ad_admincount(self):
        examples = [
            ({'ldap.login_user': 'EXAMPLE\\alice'}, self.ad_entry()),
            ({'ldap.security.protected_users': ['ALICE']}, self.ad_entry()),
            ({'ldap.security.protected_users': [USER_DN.upper()]}, self.ad_entry()),
            ({'ldap.security.protected_groups': [GROUP_DN.upper()]}, self.ad_entry(memberOf=[GROUP_DN])),
            ({}, self.ad_entry(adminCount=[1])),
        ]
        for options, entry in examples:
            with self.subTest(options=options):
                adapter = self.make_adapter(ADAdapter, options)
                adapter.conn.entries = [entry]
                self.assert_directory_error(LDAPErrorCode.INSUFFICIENT_PERMISSION, adapter.unlock_account, 'Alice')
                adapter.conn.modify.assert_not_called()

    def test_disabled_bitmask_and_openldap_status_errors_block_writes(self):
        ad = self.make_adapter(ADAdapter)
        ad.conn.entries = [self.ad_entry(userAccountControl=[0x10202])]
        self.assert_directory_error(LDAPErrorCode.ACCOUNT_DISABLED, ad.reset_password, 'Alice', 'new')
        ad.conn.modify.assert_not_called()

        ldap = self.make_adapter(OpenLDAPAdapter, {
            'ldap.openldap.account_status': {
                'disable_detection': [{'attribute': 'shadowExpire', 'check': 'expire_date'}],
            },
        })
        ldap.conn.entries = [self.openldap_entry(shadowExpire=['bad'])]
        self.assert_directory_error(LDAPErrorCode.SEARCH_FAILED, ldap.reset_password, 'Alice', 'new')
        ldap.conn.entries = [self.openldap_entry(shadowExpire=['15000'])]
        self.assert_directory_error(LDAPErrorCode.ACCOUNT_DISABLED, ldap.reset_password, 'Alice', 'new')
        ldap.conn.modify.assert_not_called()

    def test_ad_change_uses_user_connection_delete_add_and_exact_password(self):
        adapter = self.make_adapter(ADAdapter)
        adapter.conn.entries = [self.ad_entry()]
        user = self.make_connection()
        with patch('utils.ldap.ad_adapter.Connection', return_value=user) as connection:
            self.assertEqual(adapter.change_password('alice', ' old ', ' 新 '), (True, '密码修改成功'))
        self.assertEqual(connection.call_args.kwargs['user'], 'example\\Alice')
        self.assertEqual(connection.call_args.kwargs['password'], ' old ')
        self.assertFalse(connection.call_args.kwargs['auto_referrals'])
        if channel_binding_supported():
            from ldap3 import TLS_CHANNEL_BINDING

            self.assertEqual(connection.call_args.kwargs['channel_binding'], TLS_CHANNEL_BINDING)
        else:
            self.assertNotIn('channel_binding', connection.call_args.kwargs)
        user.modify.assert_called_once_with(
            dn=f'<GUID={STABLE_ID}>',
            changes={'unicodePwd': [
                (MODIFY_DELETE, ['" old "'.encode('utf-16-le')]),
                (MODIFY_ADD, ['" 新 "'.encode('utf-16-le')]),
            ]},
        )
        user.unbind.assert_called_once()
        adapter.conn.modify.assert_not_called()

    def test_ad_simple_bind_does_not_normalize_user_password(self):
        adapter = self.make_adapter(ADAdapter, {'ldap.ad.authentication': 'simple'})
        adapter.conn.entries = [self.ad_entry()]
        user = self.make_connection()
        password = 'old\u00a0password'
        with patch('utils.ldap.ad_adapter.Connection', return_value=user) as connection:
            self.assertTrue(adapter.change_password('Alice', password, 'new')[0])
        self.assertEqual(connection.call_args.kwargs['user'], USER_DN)
        self.assertEqual(connection.call_args.kwargs['password'], password.encode('utf-8'))

    def test_openldap_change_uses_bound_identity_and_exact_password(self):
        adapter = self.make_adapter(OpenLDAPAdapter)
        adapter.conn.entries = [self.openldap_entry()]
        user = self.make_connection()
        with patch('utils.ldap.openldap_adapter.Connection', return_value=user) as connection:
            self.assertEqual(adapter.change_password('Alice', ' old ', ' 新 '), (True, '密码修改成功'))
        self.assertEqual(connection.call_args.kwargs['user'], USER_DN)
        self.assertEqual(connection.call_args.kwargs['password'], b' old ')
        user.extend.standard.modify_password.assert_called_once_with(
            old_password=b' old ', new_password=' 新 '.encode('utf-8'),
        )
        user.unbind.assert_called_once()
        adapter.conn.modify.assert_not_called()

    def test_ad_and_openldap_resets_use_immutable_object_guard(self):
        ad = self.make_adapter(ADAdapter)
        ad.conn.entries = [self.ad_entry()]
        self.assertTrue(ad.reset_password('Alice', 'new')[0])
        ad.conn.modify.assert_called_once_with(
            dn=f'<GUID={STABLE_ID}>',
            changes={'unicodePwd': [(MODIFY_REPLACE, ['"new"'.encode('utf-16-le')])]},
        )
        ldap = self.make_adapter(OpenLDAPAdapter)
        ldap.conn.entries = [self.openldap_entry()]
        self.assertTrue(ldap.reset_password('Alice', 'new')[0])
        request = ldap.conn.modify.call_args.kwargs
        self.assertEqual(request['dn'], USER_DN)
        self.assertEqual(request['changes']['userPassword'][0][0], MODIFY_REPLACE)
        self.assertNotEqual(request['changes']['userPassword'][0][1], ['new'])
        control = request['controls'][0]
        self.assertEqual(str(control['controlType']), '1.3.6.1.1.12')
        self.assertTrue(control['criticality'])
        self.assertIn(str(STABLE_ID).encode(), control['controlValue'].asOctets())

    def test_openldap_rechecks_target_after_user_bind(self):
        adapter = self.make_adapter(OpenLDAPAdapter)
        adapter.conn.entries = [self.openldap_entry()]
        user = self.make_connection()
        service = adapter.conn

        def swap_entry(**kwargs):
            service.entries = [self.openldap_entry(entryUUID=[str(REPLACEMENT_ID)])]
            return True

        user.bind.side_effect = swap_entry
        with patch('utils.ldap.openldap_adapter.Connection', return_value=user):
            self.assert_directory_error(LDAPErrorCode.SEARCH_FAILED, adapter.change_password, 'Alice', 'old', 'new')
        user.extend.standard.modify_password.assert_not_called()
        user.unbind.assert_called_once()
        service.modify.assert_not_called()

    def test_bind_and_context_failures_close_connections(self):
        adapter = self.make_adapter(OpenLDAPAdapter)
        adapter.conn.entries = [self.openldap_entry()]
        service = adapter.conn
        user = self.make_connection()
        user.bind.side_effect = LDAPInvalidCredentialsResult()
        with patch('utils.ldap.openldap_adapter.Connection', return_value=user):
            with adapter:
                self.assert_directory_error(
                    LDAPErrorCode.INVALID_CREDENTIALS, adapter.change_password, 'Alice', 'wrong', 'new',
                )
        user.unbind.assert_called_once()
        service.unbind.assert_called_once()
        self.assertIsNone(adapter.conn)

    def test_ad_observes_computed_lockout_and_checks_unlock_result(self):
        adapter = self.make_adapter(ADAdapter)
        adapter.conn.entries = [self.ad_entry(lockoutTime=[123456])]
        self.assertEqual(adapter.unlock_account('Alice'), (True, '账号当前未锁定'))
        adapter.conn.modify.assert_not_called()
        adapter.conn.entries = [self.ad_entry(**{'msDS-User-Account-Control-Computed': [16]})]
        adapter.conn.modify.return_value = False

        def reject_unlock(**kwargs):
            adapter.conn.result = {'result': 50}
            return False

        adapter.conn.modify.side_effect = reject_unlock
        self.assert_directory_error(LDAPErrorCode.INSUFFICIENT_PERMISSION, adapter.unlock_account, 'Alice')
        adapter.conn.modify.assert_called_once()

    def test_openldap_unknown_unlock_and_write_result_are_distinct_and_never_retry(self):
        adapter = self.make_adapter(OpenLDAPAdapter, {
            'ldap.openldap.account_status': {'lock_detection': []},
        })
        adapter.conn.entries = [self.openldap_entry()]
        self.assert_directory_error(LDAPErrorCode.OPERATION_NOT_SUPPORTED, adapter.unlock_account, 'Alice')
        adapter.conn.modify.assert_not_called()
        adapter.conn.modify.side_effect = LDAPSocketReceiveError('test connection interruptions')
        self.assert_directory_error(LDAPErrorCode.WRITE_RESULT_UNKNOWN, adapter.reset_password, 'Alice', 'new')
        adapter.conn.modify.assert_called_once()

    def test_ad_password_expiry_is_timezone_aware(self):
        adapter = self.make_adapter(ADAdapter)
        expected = datetime(2037, 1, 1, tzinfo=timezone.utc)
        base = datetime(1601, 1, 1, tzinfo=timezone.utc)
        adapter.conn.entries = [
            self.ad_entry(**{
                'msDS-UserPasswordExpiryTimeComputed': [(expected - base) // timedelta(microseconds=1) * 10],
            }),
        ]
        _, status = adapter.get_account_status('Alice')
        self.assertTrue(status['password_expiry_known'])
        self.assertEqual(status['password_expires_at'], expected)

    def test_openldap_password_expiry_uses_the_bound_entries_specific_policy(self):
        adapter = self.make_adapter(OpenLDAPAdapter, {
            'ldap.openldap.ppolicy': {'policy_dn': f'cn=Default,ou=Policies,{BASE_DN}'},
        })
        user_policy = f'cn=Specific,ou=Policies,{BASE_DN}'

        def search(base, query, **kwargs):
            if base == BASE_DN:
                adapter.conn.entries = [self.openldap_entry(
                    pwdChangedTime=['20370101000000Z'], pwdPolicySubentry=[user_policy],
                )]
            else:
                self.assertEqual(base, user_policy)
                self.assertEqual(kwargs['search_scope'], BASE)
                adapter.conn.entries = [Entry(user_policy, pwdMaxAge=[86400])]

        adapter.conn.search.side_effect = search
        adapter.resolve_identity('Alice')
        _, status = adapter.get_account_status('Alice')
        self.assertTrue(status['password_expiry_known'])
        self.assertEqual(status['password_expires_at'], datetime(2037, 1, 2, tzinfo=timezone.utc))

    def test_profile_projection_requests_only_bound_read_only_fields_for_each_directory(self):
        for adapter_type, entry in (
            (ADAdapter, self.ad_entry(displayName=['Directory Name'], userPrincipalName=['Alice@domain.invalid'])),
            (OpenLDAPAdapter, self.openldap_entry(displayName=['Directory Name'], userPrincipalName=['Alice@domain.invalid'])),
        ):
            with self.subTest(adapter=adapter_type):
                adapter = self.make_adapter(adapter_type, read_only=True)
                adapter.conn.entries = [entry]
                _, status = adapter.get_account_status('Alice', include_display_name=True, include_upn=True)
                self.assertNotIn('display_name', status)
                self.assertNotIn('user_principal_name', status)
                self.assertNotIn('displayName', adapter.conn.search.call_args.kwargs['attributes'])

                adapter.resolve_identity('Alice')
                _, status = adapter.get_account_status('Alice', include_display_name=True, include_upn=True)
                attributes = adapter.conn.search.call_args.kwargs['attributes']
                self.assertIn('displayName', attributes)
                self.assertNotIn('mail', attributes)
                self.assertEqual(status['display_name'], 'Directory Name')
                if adapter_type is ADAdapter:
                    self.assertIn('userPrincipalName', attributes)
                    self.assertEqual(status['user_principal_name'], 'Alice@domain.invalid')
                else:
                    self.assertNotIn('userPrincipalName', attributes)
                    self.assertNotIn('user_principal_name', status)

    def test_missing_or_malformed_profile_attributes_do_not_hide_account_state(self):
        adapter = self.make_adapter(ADAdapter, read_only=True)
        adapter.conn.entries = [self.ad_entry(displayName=['Two', 'Names'], userPrincipalName=[b'\xff'])]
        adapter.resolve_identity('alice')
        _, status = adapter.get_account_status('alice', include_display_name=True, include_upn=True)
        self.assertIs(status['disabled'], False)
        self.assertNotIn('display_name', status)
        self.assertNotIn('user_principal_name', status)

    def test_profile_search_rejected_by_directory_falls_back_to_bound_status(self):
        adapter = self.make_adapter(OpenLDAPAdapter, read_only=True)
        adapter.conn.entries = [self.openldap_entry()]
        adapter.resolve_identity('Alice')

        def search(base, query, *, attributes, **kwargs):
            adapter.conn.result = {'result': 50 if 'displayName' in attributes else 0}

        adapter.conn.search.side_effect = search
        _, status = adapter.get_account_status('alice', include_display_name=True)
        self.assertIs(status['locked'], False)
        self.assertNotIn('display_name', status)
        self.assertNotIn('displayName', adapter.conn.search.call_args.kwargs['attributes'])

        adapter.conn.entries = [self.openldap_entry(entryUUID=[str(REPLACEMENT_ID)])]
        with self.assertRaises(LDAPException) as raised:
            adapter.get_account_status('alice', include_display_name=True)
        self.assertEqual(raised.exception.code, LDAPErrorCode.SEARCH_FAILED)

    def test_openldap_validates_service_dn_outside_employee_scope(self):
        service_dn = f'cn=Service,ou=System,{BASE_DN}'
        adapter = self.make_adapter(OpenLDAPAdapter, {
            'ldap.base_dn': f'ou=People,{BASE_DN}',
            'ldap.login_user': service_dn,
            'ldap.openldap.memberof_overlay': False,
            'ldap.groups_base_dn': f'ou=Groups,{BASE_DN}',
        })

        def search(base, query, **kwargs):
            if base == service_dn:
                self.assertEqual(kwargs['search_scope'], BASE)
                adapter.conn.entries = [Entry(service_dn)]
            else:
                self.assertEqual(base, f'ou=Groups,{BASE_DN}')
                self.assertIn(f'(member={service_dn})', query)
                adapter.conn.entries = [Entry(GROUP_DN)]

        adapter.conn.search.side_effect = search
        with patch('utils.ldap.security_validator.get_config', return_value={
            'ldap.security': {
                'validation_mode': 'strict',
                'require_recommended_group': True,
                'recommended_groups': [{'dn': GROUP_DN.upper(), 'name': 'Admins'}],
            },
        }):
            self.assertTrue(LDAPSecurityValidator(adapter).validate_service_account()[0])
        self.assertEqual(adapter.base_dn, f'ou=People,{BASE_DN}')
        adapter.conn.modify.assert_not_called()

    def test_ad_service_account_lookup_uses_domain_or_explicit_base(self):
        service_base = f'ou=Service Accounts,{BASE_DN}'
        service_dn = f'cn=Password Service,{service_base}'
        for configured_scope, actual_scope in (('', BASE_DN), (service_base, service_base)):
            with self.subTest(configured_scope=configured_scope):
                adapter = self.make_adapter(ADAdapter, {
                    'ldap.base_dn': f'ou=People,{BASE_DN}',
                    'ldap.login_user': 'EXAMPLE\\PasswordService',
                    'ldap.security.service_account_base_dn': configured_scope,
                })
                service = Entry(service_dn, sAMAccountName=['PasswordService'], memberOf=[GROUP_DN], **{
                    'msDS-PrincipalName': ['EXAMPLE\\PasswordService'],
                })
                bound = Entry('', **{'msDS-PrincipalName': ['example\\passwordservice']})

                def search(base, query, **kwargs):
                    adapter.conn.entries = [service if base else bound]

                adapter.conn.search.side_effect = search
                self.assertEqual(adapter.get_service_account_groups(), (True, [GROUP_DN]))
                scope_search = adapter.conn.search.call_args_list[0]
                self.assertEqual(scope_search.args[0], actual_scope)
                self.assertEqual(
                    scope_search.args[1],
                    '(&(objectClass=user)(sAMAccountName=PasswordService))',
                )
                self.assertEqual(scope_search.kwargs['controls'], adapter.search_controls)
                bound = Entry('', **{'msDS-PrincipalName': ['other\\passwordservice']})
                self.assert_directory_error(LDAPErrorCode.SEARCH_FAILED, adapter.get_service_account_groups)

    def test_strict_system_admin_and_high_risk_group_checks(self):
        admin = self.make_adapter(ADAdapter, {'ldap.login_user': 'example\\ADMINISTRATOR'})
        service = self.make_adapter(ADAdapter)
        service.conn.entries = [Entry(
            f'cn=Service,{BASE_DN}', sAMAccountName=['offline-service'], memberOf=[GROUP_DN],
            **{'msDS-PrincipalName': ['EXAMPLE\\offline-service']},
        )]
        with patch('utils.ldap.security_validator.get_config', return_value={
            'ldap.security': {'validation_mode': 'strict', 'dangerous_groups': [{'dn': GROUP_DN}]},
        }):
            self.assertFalse(LDAPSecurityValidator(admin).validate_service_account()[0])
            admin.conn.search.assert_not_called()
            valid, message = LDAPSecurityValidator(service).validate_service_account()
            self.assertFalse(valid)
            self.assertNotIn(GROUP_DN, message)

    def test_ad_service_account_verifies_sid_bound_identity_against_binary_object_sid(self):
        adapter = self.make_adapter(ADAdapter)
        sid = b'\x01\x05' + (5).to_bytes(6, 'big') + b''.join(
            part.to_bytes(4, 'little') for part in (21, 1, 2, 3, 1100)
        )
        service_dn = f'cn=Service,{BASE_DN}'
        service = Entry(service_dn, sAMAccountName=['offline-service'], memberOf=[GROUP_DN], objectSid=[sid])
        bound = Entry('', **{'msDS-PrincipalName': ['S-1-5-21-1-2-3-1100']})

        def search(base, query, **kwargs):
            adapter.conn.entries = [service if base else bound]

        adapter.conn.search.side_effect = search
        self.assertEqual(adapter.get_service_account_groups(), (True, [GROUP_DN]))
        bound = Entry('', **{'msDS-PrincipalName': ['S-1-5-21-1-2-3-1101']})
        self.assert_directory_error(LDAPErrorCode.SEARCH_FAILED, adapter.get_service_account_groups)
        bound = Entry('', **{'msDS-PrincipalName': ['S-1-5-21-1-2-3-1100']})
        service = Entry(service_dn, sAMAccountName=['offline-service'], objectSid=[sid[:-1]])
        self.assert_directory_error(LDAPErrorCode.SEARCH_FAILED, adapter.get_service_account_groups)
