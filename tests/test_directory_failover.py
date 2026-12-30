from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.test import SimpleTestCase
from ldap3 import BASE, DEREF_NEVER, NONE
from ldap3.core.exceptions import (
    LDAPInvalidCredentialsResult, LDAPSocketOpenError, LDAPSocketReceiveError,
)
import yaml

from tests.test_directory import BASE_DN, REPLACEMENT_ID, STABLE_ID, USER_DN, Entry
from utils.config.config_manager import ConfigManager
from utils.config.realms import use_realm
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.factory import LDAPFactory


PRIMARY = 'primary.directory.invalid'
REPLICA = 'read.directory.invalid'
SECOND_REPLICA = 'other.directory.invalid'
TCP_UNAVAILABLE = LDAPSocketOpenError('socket connection error while opening: refused')
DNS_UNAVAILABLE = LDAPSocketOpenError('invalid server address')
TLS_FAILURE = LDAPSocketOpenError('socket ssl wrapping error: unexpected certificate')


class DirectoryFailoverTests(SimpleTestCase):
    @staticmethod
    def config(ldap_type='openldap', **overrides):
        return {
            'ldap.type': ldap_type,
            'ldap.host': PRIMARY,
            'ldap.domain': 'example.invalid',
            'ldap.base_dn': BASE_DN,
            'ldap.login_user': f'cn=Directory Service,{BASE_DN}',
            'ldap.login_password': 'synthetic-service-password',
            'ldap.read_hosts': [REPLICA, SECOND_REPLICA],
            **overrides,
        }

    @staticmethod
    def connection(open_failure=None, bind_failure=None, entries=()):
        connection = Mock()
        connection.open.side_effect = open_failure
        connection.bind.side_effect = bind_failure
        connection.bind.return_value = True
        connection.bound = True
        connection.result = {'result': 0}
        connection.response = []
        connection.modify.return_value = True
        connection.entries = list(entries)
        return connection

    def assert_error(self, code, action, *args):
        with self.assertRaises(LDAPException) as error:
            action(*args)
        self.assertEqual(error.exception.code, code)

    def attempts(self, ldap_type, endpoints):
        def connect(server, **kwargs):
            return endpoints[server.host]

        return self.enterContext(patch(f'utils.ldap.{ldap_type}_adapter.Connection', side_effect=connect))

    def test_failed_primary_and_first_replica_fall_back_in_order_before_binding(self):
        primary = self.connection(TCP_UNAVAILABLE)
        first = self.connection(DNS_UNAVAILABLE)
        last = self.connection(entries=[Entry(BASE_DN)])
        attempted = self.attempts('openldap', {PRIMARY: primary, REPLICA: first, SECOND_REPLICA: last})
        adapter = LDAPFactory.create_adapter(read_only=True, config=self.config())
        adapter.read_server_info = False
        with adapter:
            self.assertTrue(adapter.probe_base())
            self.assertEqual(adapter.connection_info(), {'role': 'replica', 'replica_index': 2, 'read_only': True})
        self.assertEqual([call.args[0].host for call in attempted.call_args_list], [PRIMARY, REPLICA, SECOND_REPLICA])
        self.assertTrue(all(call.args[0].ssl and call.kwargs['read_only'] for call in attempted.call_args_list))
        self.assertTrue(all(call.args[0].get_info == NONE for call in attempted.call_args_list))
        primary.bind.assert_not_called()
        first.bind.assert_not_called()
        primary.unbind.assert_called_once()
        first.unbind.assert_called_once()
        primary.socket.close.assert_called_once()
        last.bind.assert_called_once_with(read_server_info=False)
        last.search.assert_called_once_with(
            BASE_DN, '(objectClass=*)', search_scope=BASE, dereference_aliases=DEREF_NEVER,
            attributes=['1.1'], size_limit=1, controls=None,
        )

    def test_default_write_and_employee_bind_can_only_open_primary(self):
        attempts = self.attempts('openldap', {PRIMARY: self.connection(TCP_UNAVAILABLE)})
        for method, args in (
            ('authenticate', ('Alice', 'old')),
            ('change_password', ('Alice', 'old', 'new')),
            ('reset_password', ('Alice', 'new')),
            ('unlock_account', ('Alice',)),
        ):
            with self.subTest(method=method):
                adapter = LDAPFactory.create_adapter(config=self.config())
                self.assert_error(LDAPErrorCode.CONNECTION_FAILED, getattr(adapter, method), *args)
        self.assertEqual([call.args[0].host for call in attempts.call_args_list], [PRIMARY] * 4)

    def test_read_only_adapter_refuses_writes_and_employee_bind_on_both_roles(self):
        active = self.connection()
        attempts = self.attempts('ad', {PRIMARY: active, REPLICA: active})
        for primary_is_down in (False, True):
            attempts.side_effect = lambda server, **kwargs: (
                self.connection(TCP_UNAVAILABLE) if primary_is_down and server.host == PRIMARY else active
            )
            with LDAPFactory.create_adapter(read_only=True, config=self.config('ad')) as adapter:
                for method, args in (
                    ('authenticate', ('Alice', 'old')),
                    ('change_password', ('Alice', 'old', 'new')),
                    ('reset_password', ('Alice', 'new')),
                    ('unlock_account', ('Alice',)),
                ):
                    self.assert_error(LDAPErrorCode.OPERATION_NOT_SUPPORTED, getattr(adapter, method), *args)
        active.search.assert_not_called()
        active.modify.assert_not_called()
        active.extend.standard.modify_password.assert_not_called()

    def test_tls_credential_or_bind_transport_failure_does_not_select_replica(self):
        primary = self.connection()
        attempts = self.attempts('openldap', {PRIMARY: primary})
        for opening, binding, code in (
            (TLS_FAILURE, None, LDAPErrorCode.CONNECTION_FAILED),
            (None, LDAPInvalidCredentialsResult(), LDAPErrorCode.BIND_FAILED),
            (None, LDAPSocketReceiveError('reply timeout'), LDAPErrorCode.CONNECTION_FAILED),
            (None, TCP_UNAVAILABLE, LDAPErrorCode.CONNECTION_FAILED),
        ):
            with self.subTest(opening=opening, binding=binding):
                primary.open.side_effect = opening
                primary.bind.side_effect = binding
                adapter = LDAPFactory.create_adapter(read_only=True, config=self.config())
                self.assert_error(code, adapter.connect)
        self.assertEqual([call.args[0].host for call in attempts.call_args_list], [PRIMARY] * 4)

    def test_tls_failure_in_multiaddress_primary_or_replica_stops_failover(self):
        primary = self.connection(LDAPSocketOpenError('unable to open socket', [
            (TCP_UNAVAILABLE, ('127.0.0.1', 636)), (TLS_FAILURE, ('::1', 636, 0, 0)),
        ]))
        replica = self.connection(TLS_FAILURE)
        attempts = self.attempts('openldap', {PRIMARY: primary, REPLICA: replica})
        adapter = LDAPFactory.create_adapter(read_only=True, config=self.config())
        self.assert_error(LDAPErrorCode.CONNECTION_FAILED, adapter.connect)
        attempts.assert_called_once()
        primary.open.side_effect = TCP_UNAVAILABLE
        adapter = LDAPFactory.create_adapter(read_only=True, config=self.config())
        self.assert_error(LDAPErrorCode.CONNECTION_FAILED, adapter.connect)
        self.assertEqual([call.args[0].host for call in attempts.call_args_list], [PRIMARY, PRIMARY, REPLICA])

    def test_replica_is_pinned_after_selection(self):
        primary = self.connection(TCP_UNAVAILABLE)
        replica = self.connection(entries=[Entry(USER_DN, uid=['Alice'], entryUUID=[str(STABLE_ID)])])
        attempts = self.attempts('openldap', {PRIMARY: primary, REPLICA: replica})
        with LDAPFactory.create_adapter(read_only=True, config=self.config()) as adapter:
            self.assertEqual(adapter.resolve_identity('Alice')['stable_id'], str(STABLE_ID))
            replica.entries = [Entry(USER_DN, uid=['Alice'], entryUUID=[str(REPLACEMENT_ID)])]
            self.assert_error(LDAPErrorCode.SEARCH_FAILED, adapter.get_account_status, 'Alice')
            replica.search.side_effect = LDAPSocketReceiveError('connection lost')
            self.assert_error(LDAPErrorCode.SEARCH_FAILED, adapter.get_account_status, 'Alice')
            adapter.disconnect()
            replica.open.side_effect = TCP_UNAVAILABLE
            self.assert_error(LDAPErrorCode.CONNECTION_FAILED, adapter.connect)
        self.assertEqual([call.args[0].host for call in attempts.call_args_list], [PRIMARY, REPLICA, REPLICA])

    def test_read_hosts_require_distinct_hostnames_with_verified_tls(self):
        for overrides in (
            {'ldap.read_hosts': 'read.directory.invalid'},
            {'ldap.read_hosts': ['ldap://read.directory.invalid']},
            {'ldap.read_hosts': ['read.directory.invalid:636']},
            {'ldap.read_hosts': ['']},
            {'ldap.read_hosts': [PRIMARY.upper() + '.']},
            {'ldap.read_hosts': [REPLICA, REPLICA.upper()]},
            {'ldap.read_hosts': ['::1', '0:0:0:0:0:0:0:1']},
            {'ldap.host': 'ldap://' + PRIMARY},
            {'ldap.host': 'ldaps://' + PRIMARY + '/bad-path'},
            {'ldap.use_ssl': False},
            {'ldap.openldap.tls.validate': 'none'},
            {'ldap.openldap.tls.validate_hostname': False},
        ):
            with self.subTest(overrides=overrides):
                self.assert_error(LDAPErrorCode.CONFIGURATION_ERROR, lambda: LDAPFactory.create_adapter(
                    read_only=True, config=self.config(**overrides)
                ))

    def test_missing_explicit_ca_cannot_fall_back_to_system_trust(self):
        with TemporaryDirectory() as directory:
            ca = str(Path(directory) / 'missing-ca.pem')
            for ldap_type in ('ad', 'openldap'):
                with self.subTest(ldap_type=ldap_type), self.assertRaises(LDAPException) as error:
                    LDAPFactory.create_adapter(read_only=True, config=self.config(ldap_type, **{
                        f'ldap.{ldap_type}.tls.ca_certs_file': ca,
                    }))
                self.assertEqual(error.exception.code, LDAPErrorCode.CONFIGURATION_ERROR)
                self.assertNotIn(ca, str(error.exception))

    def test_factory_isolates_same_named_accounts_by_realm(self):
        data = {'realms': {
            'east': {'ldap': {
                'type': 'openldap', 'host': PRIMARY, 'base_dn': BASE_DN, 'login_user': 'cn=East,' + BASE_DN,
                'login_password': 'east-only', 'read_hosts': [REPLICA],
            }},
            'west': {'ldap': {
                'type': 'openldap', 'host': SECOND_REPLICA, 'base_dn': BASE_DN, 'login_user': 'cn=West,' + BASE_DN,
                'login_password': 'west-only',
            }},
        }}
        config = ConfigManager()
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'realms.yaml'
            path.write_text(yaml.safe_dump(data), encoding='utf-8')
            config.load_config(path, {})
        east = self.connection(entries=[Entry(USER_DN, uid=['Alice'], entryUUID=[str(STABLE_ID)])])
        west = self.connection(entries=[Entry(USER_DN, uid=['Alice'], entryUUID=[str(REPLACEMENT_ID)])])
        attempts = self.attempts('openldap', {PRIMARY: east, SECOND_REPLICA: west})
        with patch('utils.ldap.factory.get_config', return_value=config), patch(
            'utils.ldap.openldap_adapter.get_config', return_value=config
        ):
            with use_realm('east', config=config):
                east_adapter = LDAPFactory.create_adapter()
            with use_realm('west', config=config):
                with LDAPFactory.create_adapter() as west_adapter, east_adapter:
                    self.assertEqual(west_adapter.resolve_identity('Alice')['stable_id'], str(REPLACEMENT_ID))
                    self.assertEqual(east_adapter.resolve_identity('Alice')['stable_id'], str(STABLE_ID))
                    self.assertTrue(east_adapter.reset_password('Alice', 'new')[0])
                    self.assertEqual(east_adapter._read_hosts, (REPLICA,))
                    self.assertEqual(west_adapter._read_hosts, ())
        self.assertEqual(
            [(call.args[0].host, call.kwargs['user'], call.kwargs['password']) for call in attempts.call_args_list],
            [(SECOND_REPLICA, 'cn=West,' + BASE_DN, b'west-only'), (PRIMARY, 'cn=East,' + BASE_DN, b'east-only')],
        )
        east.modify.assert_called_once()
        west.modify.assert_not_called()
