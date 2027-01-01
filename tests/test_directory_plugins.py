import json
import sys
from copy import deepcopy
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase
from django.utils.translation import override

from apps.control.schema_fields import describe_schema_fields
from apps.password_manager.office_notifications import office_message_adapters
from utils import plugins
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.realms import use_realm
from utils.config.schema_catalog import schema_documents
from utils.config.schema_i18n import schema_field_text
from utils.config.schema_manifest import module_metadata
from utils.ldap import adapters
from utils.ldap.config_extension import directory_extension_from_schema
from utils.ldap.factory import LDAPFactory


class PackagedDirectoryTests(SimpleTestCase):
    def test_shipped_adapters_are_manifest_backed_and_keep_their_imports(self):
        for name, class_name in (('ad', 'ADAdapter'), ('openldap', 'OpenLDAPAdapter')):
            with self.subTest(provider=name):
                module = import_module(f'plugins.directory.{name}.provider')
                self.assertIs(import_module(f'utils.ldap.{name}_adapter'), module)
                adapter = LDAPFactory.adapter_type(name)
                self.assertIs(adapter, getattr(module, class_name))
                self.assertEqual(adapter.__plugin__.capabilities, ('directory',))
                self.assertEqual(adapter.__plugin__.id, name)

    def test_ad_binding_schema_keeps_the_ldap_navigation_and_field_semantics(self):
        path = 'ldap.ad.channel_binding'
        catalog = schema_documents()
        self.assertNotIn(path, catalog['ldap']['uiSchema']['fields'])
        self.assertIn(path, catalog['ldap.ad']['uiSchema']['fields'])
        self.assertEqual(module_metadata(path)['id'], 'ldap')
        config = ConfigManager()
        config._config = deepcopy(get_config().to_dict())
        config._config['ldap']['ad'].pop('channel_binding', None)
        projection = describe_schema_fields(config.to_dict(), config)
        rule = projection['dataSchema']['properties'][path]
        field = projection['uiSchema']['fields'][path]
        self.assertEqual(rule['type'], 'string')
        self.assertEqual(projection['data'][path], 'auto')
        self.assertFalse(field['yaml_first'])
        self.assertEqual(field['visibleWhen'], {'path': 'ldap.type', 'equals': 'ad'})
        for language, label in (('en', 'NTLM channel binding'), ('zh-hans', 'NTLM 通道绑定')):
            with override(language):
                self.assertEqual(schema_field_text(path, 'label'), label)

    def test_missing_bundled_ad_does_not_disable_openldap(self):
        config = ConfigManager()
        config._config = deepcopy(get_config().to_dict())
        with patch.dict(LDAPFactory._adapters):
            del LDAPFactory._adapters['ad']
            config._config['ldap'].pop('type', None)
            with self.assertRaises(ConfigurationError) as failure:
                build_runtime_settings(config, {'APP_ENV': 'dev'})
            self.assertEqual(failure.exception.field, 'ldap.type')
            self.assertIn('ad', failure.exception.detail)
            config._config['ldap']['type'] = 'openldap'
            self.assertTrue(config.validate())
            self.assertTrue(build_runtime_settings(config, {'APP_ENV': 'dev'}))


class DirectoryPluginTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        # Projecting managed fields can cache notification adapters from the fixture root.
        self.addCleanup(office_message_adapters.cache_clear)
        self.enterContext(patch.object(plugins, 'ROOT', self.root / 'plugins'))
        self.enterContext(patch.dict(LDAPFactory._adapters))
        self.enterContext(patch.dict(LDAPFactory.rejected, clear=True))
        self.addCleanup(self.clear_fixture_imports)

    def clear_fixture_imports(self):
        for name, module in tuple(sys.modules.items()):
            if name.startswith(('_sspp_plugins_', 'utils.ldap.adapters.')):
                locations = (*getattr(module, '__path__', ()), getattr(module, '__file__', '') or '')
                if any(Path(path).is_relative_to(self.root) for path in locations):
                    sys.modules.pop(name, None)

    def install(self, name, *, provider=None, document=None):
        folder = plugins.ROOT / 'directory' / name
        folder.mkdir(parents=True)
        manifest = {
            'apiVersion': 1, 'id': name, 'kind': 'directory', 'version': '1.0.0', 'capabilities': ['directory'],
        }
        (folder / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        source = (
            'from tests.test_directory_extensions import FixtureDirectory\n'
            'class ManifestDirectory(FixtureDirectory):\n'
            f'    label = {name!r}\n'
        )
        (folder / 'provider.py').write_text(source if provider is None else provider, encoding='utf-8')
        if document is None:
            section = {
                'type': 'object', 'title': 'Manifest Directory',
                'additionalProperties': False, 'required': ['account'],
                'properties': {
                    'account': {'type': 'string', 'minLength': 1},
                    'token': {'type': 'string', 'writeOnly': True},
                },
            }
            document = {
                'id': f'ldap.{name}',
                'dataSchema': {
                    '$schema': 'http://json-schema.org/draft-07/schema#', 'type': 'object',
                    'properties': {'ldap': {'type': 'object', 'properties': {name: section}}},
                },
                'uiSchema': {'fields': {
                    f'ldap.{name}.account': {'kind': 'text', 'label': 'Test directory account'},
                    f'ldap.{name}.token': {'kind': 'text', 'label': 'Test directory token', 'ui:widget': 'password'},
                }},
                'provider': {'credential_targets': ['account']},
            }
        schema = folder / 'schema.json'
        schema.write_text(json.dumps(document), encoding='utf-8')
        return schema

    def test_native_plugin_validates_and_exposes_its_own_realm_fields(self):
        self.install('manifestldap')
        LDAPFactory.discover_adapters()
        self.assertIn('manifestldap', LDAPFactory.get_supported_types())
        self.assertEqual(LDAPFactory.adapter_type('manifestldap').__plugin__.capabilities, ('directory',))
        source = deepcopy(get_config().to_dict())
        directory = deepcopy(source['ldap'])
        directory.update(type='manifestldap', manifestldap={
            'account': 'fixture-directory', 'token': 'directory-plugin-secret', 'authentication': 'simple',
            'tls': {'validate': 'required'},
        })
        source['realms'] = {
            'staff': {'ldap': source.pop('ldap'), 'providers': []},
            'branch': {'ldap': directory, 'providers': []},
        }
        config = ConfigManager()
        config._config = source
        self.assertTrue(config.validate())
        build_runtime_settings(config, {'APP_ENV': 'dev'})
        with use_realm('branch', config=config):
            self.assertTrue(LDAPFactory.supports('change', config))
            self.assertFalse(LDAPFactory.supports('unlock', config))
            self.assertIsInstance(LDAPFactory.create_adapter(read_only=True, config=config),
                                  LDAPFactory.adapter_type('manifestldap'))

        field = 'realms.branch.ldap.manifestldap.token'
        projection = describe_schema_fields(source, config)
        self.assertNotIn('directory-plugin-secret', json.dumps(projection))
        self.assertTrue(projection['dataSchema']['properties'][field]['writeOnly'])
        ui = projection['uiSchema']['fields'][field]
        self.assertEqual(ui['credential_targets'], ['realms.branch.ldap.manifestldap.account'])
        self.assertEqual(ui['visibleWhen'], {'path': 'realms.branch.ldap.type', 'equals': 'manifestldap'})

        directory['manifestldap']['account'] = 17
        for validate in (config.validate, lambda: build_runtime_settings(config, {'APP_ENV': 'dev'})):
            with self.assertRaises(ConfigurationError) as error:
                validate()
            self.assertEqual(error.exception.field, 'realms.branch.ldap.manifestldap.account')
        del directory['manifestldap']['account']
        for validate in (config.validate, lambda: build_runtime_settings(config, {'APP_ENV': 'dev'})):
            with self.assertRaises(ConfigurationError) as error:
                validate()
            self.assertEqual(error.exception.field, 'realms.branch.ldap.manifestldap.account')
            self.assertNotIn('directory-plugin-secret', str(error.exception))

    def test_bundled_adapters_project_new_optional_fields_from_their_own_schema(self):
        for name, class_name in (('ad', 'ADAdapter'), ('openldap', 'OpenLDAPAdapter')):
            packaged = LDAPFactory.adapter_type(name).__plugin__.path / 'schema.json'
            document = json.loads(packaged.read_text(encoding='utf-8'))
            props = document['dataSchema']['properties']['ldap']['properties'][name]['properties']
            props['fixture_label'] = {'type': 'string', 'default': 'example'}
            document['uiSchema']['fields'][f'ldap.{name}.fixture_label'] = {'kind': 'text', 'label': 'Fixture label'}
            self.install(name, provider=(
                f'from plugins.directory.{name}.provider import {class_name}\n'
                f'class FixtureAdapter({class_name}):\n'
                '    pass\n'
            ), document=document)
            del LDAPFactory._adapters[name]

        LDAPFactory.discover_adapters()
        config = get_config()
        projection = describe_schema_fields(config.to_dict(), config)
        for name in ('ad', 'openldap'):
            path = f'ldap.{name}.fixture_label'
            self.assertEqual(projection['data'][path], 'example')
            self.assertFalse(projection['uiSchema']['fields'][path]['read_only'])
            self.assertEqual(projection['uiSchema']['fields'][path]['visibleWhen'], {'path': 'ldap.type', 'equals': name})

    def test_native_schema_keeps_an_explicit_compatibility_validator(self):
        name = 'checkedldap'
        self.install(name, provider=(
            'from tests.test_directory_extensions import FixtureDirectory\n'
            'from utils.config.config_manager import ConfigurationError\n'
            'from utils.config.extensions import ConfigExtension\n'
            'def check(config, path):\n'
            '    if config.get(path + ".account") == "reserved":\n'
            '        raise ConfigurationError(path + ".account", "Reserved fixture name.")\n'
            'class ManifestDirectory(FixtureDirectory):\n'
            '    config_extension = ConfigExtension("Fixture", validate=check)\n'
        ))
        LDAPFactory.discover_adapters()
        config = ConfigManager()
        config._config = deepcopy(get_config().to_dict())
        config._config['ldap'].update(type=name, checkedldap={'account': 'allowed'})
        self.assertTrue(config.validate())
        config._config['ldap'][name]['account'] = 'reserved'
        with self.assertRaisesRegex(ConfigurationError, 'Reserved fixture name'):
            config.validate()
        fields = LDAPFactory.configuration_extension(name).fields
        self.assertEqual({field.path for field in fields}, {'account', 'token'})

    def test_invalid_and_duplicate_native_plugins_preserve_legacy_adapters(self):
        builtin = LDAPFactory.adapter_type('ad')
        self.install('ad')
        self.install('broken', provider='raise ImportError("hidden local dependency detail")\n')
        self.install('ambiguous', provider=(
            'from tests.test_directory_extensions import FixtureDirectory\n'
            'class First(FixtureDirectory):\n    pass\n'
            'class Second(FixtureDirectory):\n    pass\n'
        ))
        legacy = self.root / 'legacy'
        legacy.mkdir()
        (legacy / 'ad_adapter.py').write_text('raise AssertionError("Legacy cannot claim built-in AD")\n', encoding='utf-8')
        (legacy / 'retained_adapter.py').write_text(
            'from tests.test_directory_extensions import FixtureDirectory\n'
            'class LegacyDirectory(FixtureDirectory):\n    pass\n', encoding='utf-8',
        )
        with patch.object(adapters, '__path__', [str(legacy)]):
            LDAPFactory.discover_adapters()

        self.assertIs(LDAPFactory.adapter_type('ad'), builtin)
        self.assertNotIn('utils.ldap.adapters.ad_adapter', sys.modules)
        self.assertIsNotNone(LDAPFactory.adapter_type('retained'))
        self.assertEqual(set(LDAPFactory.rejected), {'ad', 'ambiguous', 'broken'})
        self.assertNotIn('hidden local dependency detail', str(LDAPFactory.rejected))

    def test_adapter_schema_cannot_claim_shared_settings_or_expose_secret_defaults(self):
        source = self.install('manifestldap')
        document = json.loads(source.read_text(encoding='utf-8'))
        settings = document['dataSchema']['properties']['ldap']['properties']['manifestldap']['properties']
        for name, rule in (
            ('authentication', {'type': 'string'}),
            ('tls', {'type': 'object'}),
            ('token', {'type': 'string', 'writeOnly': True, 'default': 'secret'}),
        ):
            with self.subTest(field=name), patch.dict(settings, {name: rule}):
                source.write_text(json.dumps(document), encoding='utf-8')
                with self.assertRaises(ValueError):
                    directory_extension_from_schema('manifestldap', source=source)

    def test_manifest_rejects_outside_branches_and_hidden_required_or_secret_fields(self):
        cases = ('foreign', 'sibling', 'hidden', 'conditional', 'readonly', 'secret', 'search_attributes')
        for name in cases:
            with self.subTest(name=name):
                source = self.install(name)
                document = json.loads(source.read_text(encoding='utf-8'))
                root = document['dataSchema']['properties']
                group = root['ldap']['properties'][name]
                if name == 'foreign':
                    root['app'] = {'type': 'object'}
                elif name == 'sibling':
                    root['ldap']['properties']['ad'] = {'type': 'object'}
                elif name == 'hidden':
                    del document['uiSchema']['fields'][f'ldap.{name}.account']
                    del document['uiSchema']['fields'][f'ldap.{name}.token']
                    del group['properties']['token']
                    document['provider']['credential_targets'] = []
                elif name == 'conditional':
                    group['properties']['extra'] = {'type': 'string'}
                    group['allOf'] = [{'required': ['extra']}]
                elif name == 'readonly':
                    group['properties']['account']['readOnly'] = True
                elif name == 'secret':
                    group['properties']['bundled'] = {
                        'type': 'object', 'properties': {'token': {'type': 'string', 'writeOnly': True}},
                    }
                    document['uiSchema']['fields'][f'ldap.{name}.bundled'] = {'kind': 'json', 'label': 'Values'}
                source.write_text(json.dumps(document), encoding='utf-8')
        LDAPFactory.discover_adapters()
        for name in cases:
            self.assertIsNone(LDAPFactory.adapter_type(name))
            self.assertIn(name, LDAPFactory.rejected)
