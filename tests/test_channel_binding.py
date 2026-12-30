from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
import ldap3
from ldap3.core.exceptions import LDAPInvalidCredentialsResult, LDAPSocketOpenError

from tests import test_directory as directory
from utils.ldap.channel_binding import channel_binding_enabled, channel_binding_mode, channel_binding_supported
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.factory import LDAPFactory


TOKEN = 'TLS_CHANNEL_BINDING'
PRIMARY = 'primary.directory.invalid'
REPLICA = 'replica.directory.invalid'


class ChannelBindingTests(SimpleTestCase):
    def setUp(self):
        self.config = {
            'ldap.type': 'ad', 'ldap.host': PRIMARY, 'ldap.port': 636,
            'ldap.domain': 'example.invalid', 'ldap.base_dn': directory.BASE_DN,
            'ldap.login_user': 'service-fixture', 'ldap.login_password': 'synthetic-service-password',
        }
        self.enterContext(patch.object(ldap3, 'TLS_CHANNEL_BINDING', TOKEN, create=True))
        self.supported = self.enterContext(patch('utils.ldap.channel_binding.channel_binding_supported', return_value=True))

    def test_modes_validate_empty_missing_and_unknown_values(self):
        self.assertEqual(channel_binding_mode(self.config), 'auto')
        for option in ('AuTo', 'required', 'disabled'):
            self.assertEqual(channel_binding_mode({'ldap.ad.channel_binding': option}), option.lower())
        for option in ('', None, True, 'require', ' auto '):
            with self.subTest(option=option), self.assertRaises(ValueError):
                channel_binding_mode({'ldap.ad.channel_binding': option})

    def test_capability_checks_both_public_library_interfaces(self):
        def legacy_connection(server):
            pass

        def supported_connection(server, *, channel_binding=None):
            pass

        for library, expected in (
            (SimpleNamespace(Connection=supported_connection), False),
            (SimpleNamespace(Connection=legacy_connection, TLS_CHANNEL_BINDING=TOKEN), False),
            (SimpleNamespace(Connection=supported_connection, TLS_CHANNEL_BINDING=TOKEN), True),
        ):
            with self.subTest(expected=expected), patch('utils.ldap.channel_binding.ldap3', library):
                self.assertIs(channel_binding_supported(), expected)

    def test_required_uses_same_option_for_service_and_employee(self):
        self.config['ldap.ad.channel_binding'] = 'required'
        service = directory.DirectoryTests.make_connection()
        service.entries = [directory.DirectoryTests.ad_entry()]
        employee = directory.DirectoryTests.make_connection()
        with patch('utils.ldap.ad_adapter.Connection', side_effect=[service, employee]) as connect:
            with LDAPFactory.create_adapter(config=self.config) as adapter:
                self.assertTrue(adapter.authenticate('alice', ' employee fixture ')[0])

        self.assertEqual(connect.call_count, 2)
        service_call, employee_call = connect.call_args_list
        self.assertIs(service_call.args[0], employee_call.args[0])
        for call in (service_call, employee_call):
            self.assertTrue(call.args[0].ssl)
            self.assertEqual(call.kwargs['channel_binding'], TOKEN)
            self.assertEqual(call.kwargs['authentication'], ldap3.NTLM)
            self.assertFalse(call.kwargs['auto_referrals'])
        self.assertEqual(service_call.kwargs['user'], 'example\\service-fixture')
        self.assertEqual(employee_call.kwargs['user'], 'example\\Alice')
        self.assertEqual(employee_call.kwargs['password'], ' employee fixture ')
        service.bind.assert_called_once()
        employee.bind.assert_called_once()
        service.unbind.assert_called_once()
        employee.unbind.assert_called_once()

    def test_required_rejects_ineligible_settings_before_connection(self):
        for overrides, capability in (
            ({'ldap.ad.authentication': 'simple'}, True),
            ({'ldap.use_ssl': False}, True),
            ({'ldap.host': '  ldap://' + PRIMARY}, True),
            ({'ldap.ad.tls.validate': 'optional'}, True),
            ({'ldap.ad.tls.validate_hostname': False}, True),
            ({}, False),
            ({'ldap.ad.channel_binding': 'unrecognized'}, True),
        ):
            with self.subTest(overrides=overrides, capability=capability):
                self.supported.return_value = capability
                config = {**self.config, 'ldap.ad.channel_binding': 'required', **overrides}
                with patch('utils.ldap.ad_adapter.Connection') as connect, self.assertRaises(LDAPException) as raised:
                    with LDAPFactory.create_adapter(config=config):
                        self.fail('Invalid channel binding settings allowed a directory connection')
                self.assertEqual(raised.exception.code, LDAPErrorCode.CONFIGURATION_ERROR)
                connect.assert_not_called()

    def test_auto_disabled_and_simple_modes_only_pass_option_when_supported(self):
        for overrides, capability, expected in (
            ({}, True, True),
            ({}, False, False),
            ({'ldap.use_ssl': False}, True, False),
            ({'ldap.ad.tls.validate': 'none'}, True, False),
            ({'ldap.ad.tls.validate_hostname': False}, True, False),
            ({'ldap.ad.authentication': 'simple'}, True, False),
            ({'ldap.ad.channel_binding': 'disabled'}, True, False),
        ):
            with self.subTest(overrides=overrides, supported=capability):
                self.supported.return_value = capability
                config = {**self.config, **overrides}
                self.assertIs(channel_binding_enabled(
                    config, authentication=config.get('ldap.ad.authentication', 'ntlm'),
                ), expected)
                connection = directory.DirectoryTests.make_connection()
                with patch('utils.ldap.ad_adapter.Connection', return_value=connection) as connect:
                    with LDAPFactory.create_adapter(config=config):
                        pass
                self.assertEqual(connect.call_args.kwargs.get('channel_binding'), TOKEN if expected else None)
                if not expected:
                    self.assertNotIn('channel_binding', connect.call_args.kwargs)

    def test_openldap_bind_never_receives_channel_binding(self):
        config = {**self.config, 'ldap.type': 'openldap', 'ldap.ad.channel_binding': 'required'}
        connection = directory.DirectoryTests.make_connection()
        with patch('utils.ldap.openldap_adapter.Connection', return_value=connection) as connect:
            with LDAPFactory.create_adapter(config=config):
                pass
        self.assertEqual(connect.call_args.kwargs['authentication'], ldap3.SIMPLE)
        self.assertNotIn('channel_binding', connect.call_args.kwargs)

    def test_bind_error_does_not_retry_or_select_read_replica(self):
        config = {**self.config, 'ldap.read_hosts': [REPLICA]}
        primary = directory.DirectoryTests.make_connection()
        primary.bind.side_effect = LDAPInvalidCredentialsResult()
        with patch('utils.ldap.ad_adapter.Connection', return_value=primary) as connect:
            with self.assertRaises(LDAPException) as raised:
                with LDAPFactory.create_adapter(config=config, read_only=True):
                    self.fail('Rejected bind allowed a directory connection')
        self.assertEqual(raised.exception.code, LDAPErrorCode.BIND_FAILED)
        connect.assert_called_once()
        self.assertEqual(connect.call_args.args[0].host, PRIMARY)
        self.assertEqual(connect.call_args.kwargs['channel_binding'], TOKEN)
        primary.unbind.assert_called_once()

    def test_employee_bind_error_closes_the_connection_without_retry(self):
        service = directory.DirectoryTests.make_connection()
        service.entries = [directory.DirectoryTests.ad_entry()]
        employee = directory.DirectoryTests.make_connection()
        employee.bind.side_effect = LDAPInvalidCredentialsResult()
        with patch('utils.ldap.ad_adapter.Connection', side_effect=[service, employee]) as connect:
            with LDAPFactory.create_adapter(config=self.config) as adapter:
                with self.assertRaises(LDAPException) as raised:
                    adapter.authenticate('alice', 'employee fixture')
        self.assertEqual(raised.exception.code, LDAPErrorCode.INVALID_CREDENTIALS)
        self.assertEqual(connect.call_count, 2)
        self.assertEqual(connect.call_args.kwargs['channel_binding'], TOKEN)
        employee.bind.assert_called_once()
        employee.unbind.assert_called_once()

    def test_initial_network_failure_keeps_channel_binding_on_read_replica(self):
        config = {**self.config, 'ldap.read_hosts': [REPLICA]}
        primary = directory.DirectoryTests.make_connection()
        primary.open.side_effect = LDAPSocketOpenError('socket connection error while opening: refused')
        replica = directory.DirectoryTests.make_connection()
        with patch('utils.ldap.ad_adapter.Connection', side_effect=[primary, replica]) as connect:
            with LDAPFactory.create_adapter(config=config, read_only=True) as adapter:
                self.assertEqual(adapter.connection_info()['role'], 'replica')
        self.assertEqual([call.args[0].host for call in connect.call_args_list], [PRIMARY, REPLICA])
        self.assertTrue(all(call.kwargs['channel_binding'] == TOKEN for call in connect.call_args_list))
        primary.bind.assert_not_called()
        replica.bind.assert_called_once()
