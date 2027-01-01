from dataclasses import replace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from tests import test_directory as directory
from utils.ldap.ad_adapter import ADAdapter
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.openldap_adapter import OpenLDAPAdapter
from utils.oauth.factory import OAuthFactory
from utils.oauth.login import LoginDeclarationError
from utils.oauth.providers.entra_provider import EntraProvider


_ATTRIBUTE = 'officeEntraIdentity'
_EXTERNAL_ID = 'a87b0869-886e-48df-9967-a614f9173a60:188055ad-2a43-4ec0-80f0-00cd82a07018'
_OTHER_ID = _EXTERNAL_ID[:-1] + '9'
_OTHER_DN = f'uid=Alice,ou=Other,{directory.BASE_DN}'


class FederatedDirectoryTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected directory connection')))

    @staticmethod
    def adapter(adapter_type=OpenLDAPAdapter, *, read_only=False, options=None):
        adapter = adapter_type(read_only=read_only, config={
            'ldap.type': 'ad' if adapter_type is ADAdapter else 'openldap',
            'ldap.host': 'directory.invalid',
            'ldap.domain': 'example.invalid',
            'ldap.base_dn': directory.BASE_DN,
            'ldap.login_user': 'offline-service',
            'ldap.login_password': 'offline-service-password',
            **(options or {}),
        })
        adapter.conn = directory.DirectoryTests.make_connection()
        adapter.server = Mock()
        return adapter

    @staticmethod
    def search_results(adapter, *results):
        pending = iter(results)

        def search(*args, **kwargs):
            adapter.conn.entries = next(pending)
            return bool(adapter.conn.entries)

        adapter.conn.search.side_effect = search

    def assert_rejected(self, adapter, code, *, attribute=_ATTRIBUTE, external_id=_EXTERNAL_ID, namespace=None):
        with self.assertRaises(LDAPException) as error:
            adapter.resolve_federated_identity(attribute, external_id, namespace=namespace)
        self.assertEqual(error.exception.code, code)
        self.assertIsNone(adapter._identity)
        adapter.conn.modify.assert_not_called()

    def test_binds_verified_ad_and_openldap_identity(self):
        for adapter_type, make_entry in (
            (ADAdapter, directory.DirectoryTests.ad_entry),
            (OpenLDAPAdapter, directory.DirectoryTests.openldap_entry),
        ):
            with self.subTest(adapter=adapter_type):
                adapter = self.adapter(adapter_type)
                entry = make_entry(**{_ATTRIBUTE: [_EXTERNAL_ID]})
                self.search_results(adapter, [entry], [entry])
                identity = adapter.resolve_federated_identity(_ATTRIBUTE, _EXTERNAL_ID)
                self.assertEqual(identity, {
                    'username': 'Alice', 'dn': entry.entry_dn, 'stable_id': str(directory.STABLE_ID),
                })
                self.assertEqual(adapter._identity, identity)
                self.assertIsNot(adapter._identity, identity)
                lookup, verify = adapter.conn.search.call_args_list
                self.assertEqual(lookup.args, (directory.BASE_DN, f'({_ATTRIBUTE}={_EXTERNAL_ID})'))
                self.assertEqual(lookup.kwargs['size_limit'], 2)
                self.assertEqual(lookup.kwargs['attributes'], [adapter.username_attr, adapter.stable_id_attr, _ATTRIBUTE])
                self.assertIn(f'({adapter.username_attr}=Alice)', verify.args[1])
                self.assertIn(_ATTRIBUTE, verify.kwargs['attributes'])
                adapter.conn.modify.assert_not_called()

    def test_malformed_input_and_non_primary_connection_are_rejected_before_search(self):
        adapter = self.adapter()
        for attribute in (None, '1.2.3', 'extensionAttribute1;binary', 'c*)(uid=*', 'extensionAttribute1\n'):
            with self.subTest(attribute=attribute):
                self.assert_rejected(adapter, LDAPErrorCode.CONFIGURATION_ERROR, attribute=attribute)
        for external in (_EXTERNAL_ID.upper(), _EXTERNAL_ID + '\n', _EXTERNAL_ID.split(':')[1], 'alice@example.invalid'):
            with self.subTest(external=external):
                self.assert_rejected(adapter, LDAPErrorCode.INVALID_PARAMETER, external_id=external)
        adapter.conn.search.assert_not_called()

        read_adapter = self.adapter(read_only=True)
        self.assert_rejected(read_adapter, LDAPErrorCode.OPERATION_NOT_SUPPORTED)
        read_adapter.conn.search.assert_not_called()
        adapter._endpoint_index = 1
        self.assert_rejected(adapter, LDAPErrorCode.OPERATION_NOT_SUPPORTED)
        adapter.conn.search.assert_not_called()

    def test_missing_map_never_looks_up_a_username_or_email(self):
        adapter = self.adapter()
        self.search_results(adapter, [])
        self.assert_rejected(adapter, LDAPErrorCode.ACCOUNT_NOT_FOUND)
        adapter.conn.search.assert_called_once()
        self.assertEqual(adapter.conn.search.call_args.args[1], f'({_ATTRIBUTE}={_EXTERNAL_ID})')

    def test_namespaced_identity_is_exact_and_rechecked_on_the_same_object(self):
        external_id = 'slack:TStaff123:UAccount456'
        mapping = 'officeSlackIdentity'
        entry = directory.DirectoryTests.openldap_entry(**{mapping: [external_id]})
        alternate = directory.DirectoryTests.openldap_entry(**{mapping: [external_id.lower()]})
        adapter = self.adapter()
        self.search_results(adapter, [entry], [alternate])
        self.assert_rejected(adapter, LDAPErrorCode.SEARCH_FAILED,
                             attribute=mapping, external_id=external_id, namespace='slack')

        self.search_results(adapter, [entry], [entry])
        result = adapter.resolve_federated_identity(mapping, external_id, namespace='slack')
        self.assertEqual(result['stable_id'], str(directory.STABLE_ID))
        self.assertEqual(adapter.conn.search.call_args_list[-2].args[1], f'({mapping}={external_id})')

    def test_namespace_and_length_are_enforced_before_search(self):
        adapter = self.adapter()
        for external_id, namespace in (
            ('slack:T123:U456', None), ('slack:T123:U456', 'saml'), ('Slack:T123:U456', 'slack'),
            (_EXTERNAL_ID, 'slack'), ('entra:T123:U456', 'entra'),
            ('slack:T123:', 'slack'), ('slack:T123:U456:extra', 'slack'),
            ('slack:T123:U４５６', 'slack'), ('saml:scope:' + 'x' * 246, 'saml'),
        ):
            with self.subTest(external_id=external_id, namespace=namespace):
                self.assert_rejected(adapter, LDAPErrorCode.INVALID_PARAMETER,
                                     external_id=external_id, namespace=namespace)
        adapter.conn.search.assert_not_called()

    def test_oauth_binding_namespace_must_belong_to_its_provider(self):
        class ForeignNamespaceProvider(EntraProvider):
            login = replace(EntraProvider.login, directory_binding_namespace='slack')

        with self.assertRaises(LoginDeclarationError):
            OAuthFactory.register_provider('foreign_fixture', ForeignNamespaceProvider)
        with self.assertRaises(LoginDeclarationError):
            OAuthFactory.register_provider('entra', ForeignNamespaceProvider)
        with self.assertRaises(LoginDeclarationError):
            OAuthFactory.register_provider('legacy_fixture', EntraProvider)

    def test_rejects_a_noncanonical_or_multivalued_directory_mapping(self):
        for values in ([], [_OTHER_ID], [_EXTERNAL_ID.upper()], [_EXTERNAL_ID, _OTHER_ID]):
            with self.subTest(values=values):
                adapter = self.adapter()
                entry = directory.DirectoryTests.openldap_entry(**{_ATTRIBUTE: values})
                self.search_results(adapter, [entry])
                self.assert_rejected(adapter, LDAPErrorCode.SEARCH_FAILED)
                adapter.conn.search.assert_called_once()

    def test_rejects_a_duplicate_mapping_even_outside_the_allowed_employee_ou(self):
        adapter = self.adapter(options={'ldap.scope': {'allowed_ous': [f'ou=People,{directory.BASE_DN}']}})
        first = directory.DirectoryTests.openldap_entry(**{_ATTRIBUTE: [_EXTERNAL_ID]})
        second = directory.DirectoryTests.openldap_entry(dn=_OTHER_DN, **{_ATTRIBUTE: [_EXTERNAL_ID]})
        self.search_results(adapter, [first, second])
        self.assert_rejected(adapter, LDAPErrorCode.SEARCH_FAILED)
        adapter.conn.search.assert_called_once()
        self.assertEqual(adapter.conn.search.call_args.args[0], directory.BASE_DN)

    def test_rejects_the_foreign_directory_and_excluded_employee_ou(self):
        outside = directory.DirectoryTests.openldap_entry(
            dn='uid=Alice,ou=People,dc=other,dc=invalid', **{_ATTRIBUTE: [_EXTERNAL_ID]},
        )
        excluded = directory.DirectoryTests.openldap_entry(dn=_OTHER_DN, **{_ATTRIBUTE: [_EXTERNAL_ID]})
        adapter = self.adapter(options={'ldap.scope': {'excluded_ous': [f'ou=Other,{directory.BASE_DN}']}})
        self.search_results(adapter, [outside])
        self.assert_rejected(adapter, LDAPErrorCode.SEARCH_FAILED)
        self.search_results(adapter, [excluded], [excluded])
        self.assert_rejected(adapter, LDAPErrorCode.ACCOUNT_NOT_FOUND)

    def test_rejects_a_required_group_mismatch_and_ad_account_ineligibility(self):
        entry = directory.DirectoryTests.openldap_entry(**{_ATTRIBUTE: [_EXTERNAL_ID]})
        adapter = self.adapter(options={'ldap.scope': {'allowed_groups': [directory.GROUP_DN]}})
        self.search_results(adapter, [entry], [entry])
        self.assert_rejected(adapter, LDAPErrorCode.ACCOUNT_NOT_FOUND)

        mapped = directory.DirectoryTests.ad_entry(**{_ATTRIBUTE: [_EXTERNAL_ID]})
        for update, code in (
            ({'userAccountControl': [514]}, LDAPErrorCode.ACCOUNT_DISABLED),
            ({'accountExpires': [1]}, LDAPErrorCode.ACCOUNT_EXPIRED),
            ({'adminCount': [1]}, LDAPErrorCode.INSUFFICIENT_PERMISSION),
        ):
            with self.subTest(code=code):
                adapter = self.adapter(ADAdapter)
                verified = directory.DirectoryTests.ad_entry(**{_ATTRIBUTE: [_EXTERNAL_ID], **update})
                self.search_results(adapter, [mapped], [verified])
                self.assert_rejected(adapter, code)

    def test_rejects_an_ambiguous_username_or_a_changed_mapping_or_directory_object(self):
        first = directory.DirectoryTests.openldap_entry(**{_ATTRIBUTE: [_EXTERNAL_ID]})
        for second in (
            [first, directory.DirectoryTests.openldap_entry(dn=_OTHER_DN)],
            [directory.DirectoryTests.openldap_entry(**{_ATTRIBUTE: [_OTHER_ID]})],
            [directory.DirectoryTests.openldap_entry(**{_ATTRIBUTE: [_EXTERNAL_ID, _OTHER_ID]})],
            [directory.DirectoryTests.openldap_entry(**{
                _ATTRIBUTE: [_EXTERNAL_ID], 'entryUUID': [str(directory.REPLACEMENT_ID)],
            })],
            [directory.DirectoryTests.openldap_entry(dn=_OTHER_DN, **{_ATTRIBUTE: [_EXTERNAL_ID]})],
        ):
            with self.subTest(second=second):
                adapter = self.adapter()
                self.search_results(adapter, [first], second)
                self.assert_rejected(adapter, LDAPErrorCode.SEARCH_FAILED)

    def test_partial_or_referred_search_does_not_bind_identity(self):
        entry = directory.DirectoryTests.openldap_entry(**{_ATTRIBUTE: [_EXTERNAL_ID]})
        for metadata in ({'result': {'result': 4}}, {'response': [{'type': 'searchResRef'}]}):
            adapter = self.adapter()
            adapter.conn.configure_mock(**metadata)
            self.search_results(adapter, [entry])
            self.assert_rejected(adapter, LDAPErrorCode.SEARCH_FAILED)
            adapter.conn.search.assert_called_once()
