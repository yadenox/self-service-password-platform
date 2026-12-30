import os
import sys
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from apps.control import config_store
from apps.control.permissions import bootstrap_roles, grant_role
from utils.config import get_config, modules as module_package
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.extensions import ConfigExtension, module_extensions, provider_extensions, unmanaged_providers
from utils.config.managed import ManagedField, describe_managed_fields, managed_fields, merge_overrides, validate_overrides
from utils.config.realms import current_realm, use_realm
from utils.oauth import factory as oauth_factory
from utils.oauth import providers as oauth_package
from utils.sms import factory as sms_factory
from utils.sms import providers as sms_package


MODULE = '''
from utils.config.config_manager import ConfigurationError
from utils.config.extensions import ConfigExtension
from utils.config.managed import ManagedField

def validate(config, section_path, *, capability):
    if capability is None and config.get(f'{section_path}.endpoint') == 'invalid':
        raise ConfigurationError(f'{section_path}.endpoint', 'Invalid synthetic endpoint')

CONFIG_EXTENSION = ConfigExtension(
    'Synthetic module',
    fields=(ManagedField('endpoint', 'Endpoint'), ManagedField('token', 'Token', secret=True),
            ManagedField('delivery', 'Delivery', 'json', validator=lambda value: isinstance(value, dict))),
    realm_fields=(ManagedField('timeout', 'Timeout', 'integer', default=5, min_value=1, max_value=30),),
    credential_targets=('endpoint', 'delivery.host'), validate=validate,
)
'''

SMS = '''
from utils.config.extensions import ConfigExtension
from utils.config.managed import ManagedField
from utils.sms.base_provider import BaseSMSProvider

class SyntheticSMS(BaseSMSProvider):
    provider_name = 'Synthetic SMS'
    provider_type = 'extensiontest'
    config_extension = ConfigExtension(
        'Synthetic provider',
        fields=(ManagedField('account', 'Account'), ManagedField('token', 'Token', secret=True)),
        credential_targets=('account',), capabilities=frozenset({'verification'}),
    )
    def send_verification_code(self, mobile, code, template_params=None):
        return True, 'synthetic-id'
    def query_send_status(self, message_id):
        return True, 'synthetic-status'
    def validate_config(self):
        return False, 'synthetic-invalid'
'''

OAUTH = '''
from utils.config.extensions import ConfigExtension
from utils.config.managed import ManagedField
from utils.oauth.base_provider import BaseOAuthProvider

class SyntheticOAuth(BaseOAuthProvider):
    provider_name = 'Synthetic OAuth'
    provider_type = 'extensiontest'
    corp_id = 'synthetic-corp'
    app_id = 'synthetic-app'
    config_extension = ConfigExtension(
        'Synthetic provider',
        realm_fields=(ManagedField('client_id', 'Client ID'), ManagedField('token', 'Token', secret=True)),
        credential_targets=('client_id',),
    )
    def get_user_detail(self, code, redirect_uri):
        return False, None, None
    def get_user_id_by_code(self, code):
        return False, None
    def get_user_detail_by_user_id(self, user_id):
        return False, None
'''


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
class ConfigExtensionTests(TestCase):
    def setUp(self):
        self.baseline = ConfigManager()
        self.baseline._config = deepcopy(get_config().to_dict())
        self.baseline._config['control'].update(enabled=True, database={'engine': 'sqlite', 'name': 'fixture.sqlite3'})
        self.enterContext(patch('utils.config.managed_runtime.get_yaml_baseline', return_value=self.baseline))
        self.enterContext(patch.dict(os.environ, {'APP_ENV': 'dev'}, clear=True))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected network access')))
        self.enterContext(patch.object(sms_factory.SMSFactory, '_providers', sms_factory.SMSFactory._providers.copy()))
        self.enterContext(patch.object(oauth_factory.OAuthFactory, '_providers', oauth_factory.OAuthFactory._providers.copy()))

        directory = Path(self.enterContext(TemporaryDirectory()))
        for name in ('modules', 'sms', 'oauth'):
            (directory / name).mkdir()
        self.enterContext(patch.dict(sys.modules))
        self.enterContext(patch.object(module_package, '__path__', [*module_package.__path__, str(directory / 'modules')]))
        self.enterContext(patch.object(sms_package, '__path__', [*sms_package.__path__, str(directory / 'sms')]))
        self.enterContext(patch.object(oauth_package, '__path__', [*oauth_package.__path__, str(directory / 'oauth')]))
        (directory / 'modules' / 'extensiontest.py').write_text(MODULE, encoding='utf-8')
        (directory / 'modules' / 'broken.py').write_text('raise ImportError("not logged")\n', encoding='utf-8')
        (directory / 'modules' / 'invalidfield.py').write_text(MODULE.replace("'timeout'", "'../timeout'"), encoding='utf-8')
        (directory / 'sms' / 'extensiontest_provider.py').write_text(SMS, encoding='utf-8')
        (directory / 'sms' / 'legacytest_provider.py').write_text(
            '''from .extensiontest_provider import SyntheticSMS as ZImported
class SyntheticLegacy(ZImported):
    config_extension = None
    provider_type = 'legacytest'
''', encoding='utf-8',
        )
        (directory / 'sms' / 'emptytest_provider.py').write_text(
            '''from .extensiontest_provider import SyntheticSMS
from utils.config.extensions import ConfigExtension
class SyntheticEmpty(SyntheticSMS):
    config_extension = ConfigExtension('No configuration fields', capabilities=frozenset({'verification'}))
    provider_type = 'emptytest'
''', encoding='utf-8',
        )
        (directory / 'oauth' / 'extensiontest_provider.py').write_text(OAUTH, encoding='utf-8')
        (directory / 'oauth' / 'abstracttest_provider.py').write_text(
            'from ..base_provider import BaseOAuthProvider\nclass Incomplete(BaseOAuthProvider):\n    pass\n',
            encoding='utf-8',
        )
        (directory / 'oauth' / 'ambiguous_provider.py').write_text(
            '''from .extensiontest_provider import SyntheticOAuth
class First(SyntheticOAuth):
    pass
class Second(SyntheticOAuth):
    pass
''', encoding='utf-8',
        )
        with self.assertLogs('utils.config.extensions', 'WARNING') as logs:
            sms_factory._register_builtin_providers()
            oauth_factory._register_builtin_providers()
            module_extensions.cache_clear()
            self.addCleanup(module_extensions.cache_clear)
            module_extensions()
        self.assertNotIn('not logged', '\n'.join(logs.output))
        bootstrap_roles()
        self.operator = get_user_model().objects.create_user(username='extension-settings')
        grant_role(self.operator, 'system')

    def test_concrete_local_classes_and_explicit_descriptors_are_discovered(self):
        self.assertIn('extensiontest', provider_extensions('sms'))
        self.assertIn('extensiontest', provider_extensions('oauth'))
        self.assertEqual(unmanaged_providers('sms'), ('emptytest', 'legacytest'))
        self.assertNotIn('emptytest', provider_extensions('sms'))
        self.assertEqual(type(sms_factory.SMSFactory.create_provider('legacytest')).__name__, 'SyntheticLegacy')
        self.assertNotIn('abstracttest', oauth_factory.OAuthFactory.get_registered_providers())
        self.assertNotIn('ambiguous', oauth_factory.OAuthFactory.get_registered_providers())
        self.assertFalse(sms_factory.SMSFactory.validate_provider_config('extensiontest'))
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            sms_factory.SMSFactory.register_provider('extensiontest', type(sms_factory.SMSFactory.create_provider('legacytest')))

    def test_unconfigured_descriptors_generate_separate_management_sections(self):
        rows = {item['path']: item for item in describe_managed_fields(self.baseline)}
        for path in ('extensions.extensiontest.endpoint', 'extensions.extensiontest.timeout',
                     'sms.extensiontest.account', 'oauth_providers.extensiontest.client_id'):
            with self.subTest(path=path):
                self.assertIn(path, rows)
                self.assertFalse(rows[path]['configured'])
                self.assertTrue(rows[path]['yaml_first'])
        self.assertNotEqual(rows['sms.extensiontest.account']['group'], rows['oauth_providers.extensiontest.client_id']['group'])
        self.assertNotIn('sms.legacytest.account', rows)
        self.assertFalse(any(path.startswith('extensions.invalidfield.') for path in rows))
        self.assertNotIn('extensiontest', self.baseline.enabled_providers())
        build_runtime_settings(self.baseline, {'APP_ENV': 'dev'})

    def test_json_type_changes_are_visible_in_both_editors_and_in_the_diff(self):
        from apps.control.config_forms import ManagedSettingsForm
        from apps.control.config_yaml import parse_managed_yaml
        from utils.config.managed import safe_diff

        path = 'extensions.extensiontest.delivery'
        previous = {path: {'rules': [1], 'host': 'example.invalid'}}
        proposed = {path: {'rules': [True], 'host': 'example.invalid'}}
        rows = [item for item in describe_managed_fields(self.baseline, previous) if item['path'] == path]
        form = ManagedSettingsForm(rows, {f'config-{path}': '{"host":"example.invalid","rules":[true]}'})
        self.assertTrue(form.is_valid(), form.errors)
        yaml_edits = parse_managed_yaml(
            'extensions: {extensiontest: {delivery: {host: example.invalid, rules: [true]}}}', rows,
        )
        for edits in (form.changes(), yaml_edits):
            self.assertIn(path, edits)
            self.assertIs(edits[path]['rules'][0], True)
        diff = safe_diff(self.baseline, previous, proposed)
        self.assertEqual([change['path'] for change in diff], [path])
        self.assertIs(diff[0]['after']['rules'][0], True)
        self.assertFalse(safe_diff(self.baseline, previous, {path: dict(reversed(previous[path].items()))}))

    def test_realm_fields_are_independent_even_when_labels_match(self):
        self.baseline._config['realms'] = {'east': {'label': 'Shared'}, 'west': {'label': 'Shared'}}
        fields = {item.path: item for item in managed_fields(self.baseline)}
        east = 'realms.east.oauth_providers.extensiontest'
        west = 'realms.west.oauth_providers.extensiontest'
        self.assertNotEqual(fields[f'{east}.client_id'].group, fields[f'{west}.client_id'].group)
        self.assertEqual(fields[f'{east}.token'].credential_targets, (f'{east}.client_id',))
        self.assertEqual(fields[f'{west}.token'].credential_targets, (f'{west}.client_id',))
        self.assertIn('extensions.extensiontest.endpoint', fields)
        self.assertNotIn('extensions.extensiontest.timeout', fields)
        overrides = {'realms.east.extensions.extensiontest.timeout': 12, f'{east}.client_id': 'east-app'}
        config = merge_overrides(self.baseline, overrides)
        for path, value in overrides.items():
            self.assertEqual(config.get(path), value)
        self.assertIsNone(config.get(f'{west}.client_id'))
        with use_realm('east', config=config):
            self.assertEqual(config.get_extension('extensiontest', 'timeout'), 12)
        self.assertEqual(config.get_extension('extensiontest', 'timeout', realm='west'), 5)
        rows = {row['path']: row for row in describe_managed_fields(self.baseline)}
        timeout = rows['realms.west.extensions.extensiontest.timeout']
        self.assertEqual((timeout['realm'], timeout['category'], timeout['value'], timeout['source']),
                         ('west', 'extensions', 5, 'default'))

    def test_extension_values_validate_in_drafts_and_deployed_yaml(self):
        endpoint = 'extensions.extensiontest.endpoint'
        with self.assertRaises(ConfigurationError) as error:
            validate_overrides(self.baseline, {endpoint: 'invalid'}, {'APP_ENV': 'dev'})
        self.assertEqual(error.exception.field, endpoint)
        with self.assertRaisesRegex(ConfigurationError, 'managed.overrides'):
            merge_overrides(self.baseline, {'extensions.extensiontest.unregistered': 'not allowed'})
        with self.assertRaisesRegex(ConfigurationError, 'extensions.extensiontest.timeout'):
            merge_overrides(self.baseline, {'extensions.extensiontest.timeout': 31})
        self.baseline._config['extensions'] = {'extensiontest': {'endpoint': 'invalid'}}
        with self.assertRaises(ConfigurationError) as error:
            build_runtime_settings(self.baseline, {'APP_ENV': 'dev'})
        self.assertEqual(error.exception.field, endpoint)

    def test_module_ids_stay_distinct_when_titles_match_or_change(self):
        realm = 'r' * 63
        module = 'module-' + 'x' * 63
        self.baseline._config['realms'] = {realm: {
            'providers': [], 'ldap': self.baseline.get_dict('ldap'),
        }}
        extension = ConfigExtension('审批', realm_fields=(ManagedField('enabled', 'Enabled', 'boolean'),))
        expected_path = f'realms.{realm}.extensions.{module}.enabled'
        with patch('utils.config.extensions.module_extensions', return_value=((module, extension), ('other', extension))):
            rows = {item['path']: item for item in describe_managed_fields(self.baseline)}
        selected = rows[expected_path]
        self.assertLessEqual(len(selected['module_id']), 100)
        self.assertNotEqual(selected['module_id'], rows['approvals.enabled']['module_id'])
        self.assertNotEqual(selected['module_id'], rows[f'realms.{realm}.extensions.other.enabled']['module_id'])
        with patch('utils.config.extensions.module_extensions',
                   return_value=((module, replace(extension, label='新的配置组')),)):
            rows = {item['path']: item for item in describe_managed_fields(self.baseline)}
        self.assertEqual(rows[expected_path]['module_id'], selected['module_id'])

    def test_validators_use_each_configured_realm_and_restore_the_caller(self):
        calls = []

        def validate(config, section_path, *, capability):
            calls.append((section_path, current_realm(), config.get('ldap.type')))
            if config.get(f'{section_path}.mode') == 'fail':
                raise ConfigurationError(f'{section_path}.mode', 'Invalid synthetic mode')

        extension = ConfigExtension('Scoped validation', fields=(ManagedField('mode', 'Mode'),),
                                    realm_fields=(ManagedField('policy', 'Policy'),), validate=validate)
        ldap = self.baseline.get_dict('ldap')
        self.baseline._config['extensions'] = {'scopedtest': {'mode': 'global'}}
        self.baseline._config['realms'] = {
            'staff': {'providers': [], 'ldap': {**ldap, 'type': 'ad'}, 'extensions': {'scopedtest': {'policy': 'ad'}}},
            'branch': {'providers': [], 'ldap': {**ldap, 'type': 'openldap'},
                       'extensions': {'scopedtest': {'policy': 'openldap'}}},
        }
        runtime = get_config()
        with patch.object(runtime, '_config', self.baseline._config), \
                patch('utils.config.extensions.module_extensions', return_value=(('scopedtest', extension),)):
            with use_realm('staff', config=self.baseline):
                build_runtime_settings(self.baseline, {'APP_ENV': 'dev'})
                self.assertEqual(current_realm(), 'staff')
                self.assertEqual(calls, [
                    ('extensions.scopedtest', 'staff', 'ad'),
                    ('realms.staff.extensions.scopedtest', 'staff', 'ad'),
                    ('realms.branch.extensions.scopedtest', 'branch', 'openldap'),
                ])
                self.baseline._config['realms']['branch']['extensions']['scopedtest']['mode'] = 'fail'
                with self.assertRaisesRegex(ConfigurationError, 'realms.branch.extensions.scopedtest.mode'):
                    build_runtime_settings(self.baseline, {'APP_ENV': 'dev'})
                self.assertEqual(current_realm(), 'staff')

    def test_deployment_only_module_validates_nonempty_global_and_scoped_sections(self):
        calls = []

        def validate(config, section_path, *, capability):
            calls.append((section_path, config.current_realm(), capability))

        extension = ConfigExtension('Deployment only', validate=validate)
        ldap = self.baseline.get_dict('ldap')
        self.baseline._config['extensions'] = {'deploymenttest': {'policy': 'global'}}
        self.baseline._config['realms'] = {
            'staff': {'providers': [], 'ldap': ldap, 'extensions': {'deploymenttest': {}}},
            'branch': {'providers': [], 'ldap': ldap, 'extensions': {'deploymenttest': {'policy': 'scoped'}}},
        }
        with patch('utils.config.extensions.module_extensions', return_value=(('deploymenttest', extension),)):
            build_runtime_settings(self.baseline, {'APP_ENV': 'dev'})
            self.assertFalse(any('deploymenttest' in field.path for field in managed_fields(self.baseline)))
        self.assertEqual(calls, [('extensions.deploymenttest', 'staff', None),
                                 ('realms.branch.extensions.deploymenttest', 'branch', None)])

    def test_secret_binding_hides_values_and_revalidates_on_rollback(self):
        endpoint = 'extensions.extensiontest.endpoint'
        token = 'extensions.extensiontest.token'
        first_secret = 'synthetic-first-secret'
        second_secret = 'synthetic-second-secret'
        with self.assertRaisesRegex(ConfigurationError, token):
            config_store.save_draft(self.operator, {token: first_secret}, expected_version=0)
        draft = config_store.save_draft(self.operator, {endpoint: 'first.invalid', token: first_secret}, expected_version=0)['draft']
        self.assertEqual(draft['overrides'][token], config_store.SECRET_MASK)
        rows = {item['path']: item for item in describe_managed_fields(self.baseline, draft['overrides'])}
        self.assertIsNone(rows[token]['value'])
        self.assertIsNone(rows[token]['default'])
        self.assertNotIn('credential_targets', rows[token])
        self.assertEqual(config_store.publish(self.operator, expected_version=0, draft_token=draft['token']), 1)
        with self.assertRaisesRegex(ConfigurationError, token):
            config_store.save_draft(self.operator, {endpoint: 'second.invalid'}, expected_version=1)
        next_changes = {endpoint: 'second.invalid', token: second_secret}
        draft = config_store.save_draft(self.operator, next_changes, expected_version=1)['draft']
        self.assertEqual(config_store.publish(self.operator, expected_version=1, draft_token=draft['token']), 2)
        self.assertEqual(config_store.rollback(self.operator, 1, expected_version=2), 3)
        self.assertEqual(config_store.get_published_configuration().overrides[token], first_secret)
        result = config_store.diff(self.operator, 0, 3)
        self.assertNotIn(first_secret, repr(result))
        self.baseline._config['extensions'] = {'extensiontest': {'endpoint': 'deployed.invalid'}}
        with self.assertRaises(config_store.ConfigStoreDestinationError):
            config_store.get_published_configuration()

    def test_published_secret_is_bound_to_the_extension_default_destination(self):
        def descriptor(endpoint):
            return ConfigExtension('Fixture', fields=(
                ManagedField('endpoint', 'Endpoint', default=endpoint),
                ManagedField('token', 'Token', secret=True),
            ), credential_targets=('endpoint',))

        token = 'extensions.defaulttest.token'
        with patch('utils.config.extensions.module_extensions',
                   return_value=(('defaulttest', descriptor('first.invalid')),)):
            draft = config_store.save_draft(self.operator, {token: 'fixture-token'}, expected_version=0)['draft']
            self.assertEqual(config_store.publish(self.operator, expected_version=0, draft_token=draft['token']), 1)
            self.assertEqual(self.baseline.get_extension('defaulttest', 'endpoint'), 'first.invalid')
        with patch('utils.config.extensions.module_extensions',
                   return_value=(('defaulttest', descriptor('second.invalid')),)):
            self.assertEqual(self.baseline.get_extension('defaulttest', 'endpoint'), 'second.invalid')
            with self.assertRaises(config_store.ConfigStoreDestinationError):
                config_store.get_published_configuration()

    def test_inherited_deployment_secret_cannot_be_retargeted(self):
        self.baseline._config['extensions'] = {'extensiontest': {
            'endpoint': 'deployed.invalid', 'token': 'synthetic-deployed-secret', 'delivery': {'host': 'first.invalid'},
        }}
        endpoint = 'extensions.extensiontest.endpoint'
        token = 'extensions.extensiontest.token'
        with self.assertRaisesRegex(ConfigurationError, token):
            config_store.save_draft(self.operator, {endpoint: 'changed.invalid'}, expected_version=0)
        with self.assertRaisesRegex(ConfigurationError, token):
            config_store.save_draft(self.operator, {'extensions.extensiontest.delivery': {'host': 'changed.invalid'}},
                                    expected_version=0)
        draft = config_store.save_draft(self.operator, {
            endpoint: 'changed.invalid', token: 'synthetic-replacement-secret',
        }, expected_version=0)['draft']
        self.assertEqual(draft['overrides'][token], config_store.SECRET_MASK)
