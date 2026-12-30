import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase

from utils.config import modules
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.extensions import module_catalog, module_diagnostics, module_extensions, validate_config_extensions
from utils.config.managed import describe_managed_fields


_DECLARATION = '''
from utils.config.extensions import ConfigExtension, ModuleMetadata
from utils.config.managed import ManagedField

CONFIG_EXTENSION = ConfigExtension(
    'Registry module',
    fields=(ManagedField('remote.host', 'Host'),),
    realm_fields=(ManagedField('timeout', 'Timeout', kind='integer'),),
)
'''


class ModuleRegistryTests(SimpleTestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.directory = Path(directory)
        self.enterContext(patch.object(modules, '__path__', [*modules.__path__, directory]))
        module_extensions.cache_clear()
        self.addCleanup(module_extensions.cache_clear)

    def install(self, name, source=_DECLARATION):
        (self.directory / f'{name}.py').write_text(source, encoding='utf-8')
        self.addCleanup(sys.modules.pop, f'{modules.__name__}.{name}', None)

    def config(self, **data):
        config = ConfigManager()
        config._config = data
        return config

    def test_catalog_resolves_version_and_requirements_before_django_setup(self):
        self.install('registry_legacy')
        self.install('registry_consumer', _DECLARATION + "MODULE_METADATA = ModuleMetadata('2.3.0', ('registry_legacy',))\n")
        result = subprocess.run(
            [sys.executable, '-B', '-c', '''
import sys
from django.apps import apps
from django.conf import settings
from utils.config import modules
from utils.config.extensions import module_catalog

modules.__path__.append(sys.argv[1])
catalog = {item['id']: item for item in module_catalog()}
consumer = catalog['registry_consumer']
assert consumer['status'] == 'available' and consumer['version'] == '2.3.0'
assert consumer['requires'] == ('registry_legacy',)
assert catalog['registry_legacy']['version'] is None
assert not settings.configured and not apps.apps_ready
''', str(self.directory)],
            env={key: value for key, value in os.environ.items() if key != 'DJANGO_SETTINGS_MODULE'},
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unused_broken_module_isolated_and_loaded_reference_rejected(self):
        self.install('registry_broken', 'raise ImportError("fixture-private-value")\n')
        self.install('registry_invalid', _DECLARATION + "MODULE_METADATA = ModuleMetadata(requires='example')\n")
        with self.assertLogs('utils.config.extensions', 'WARNING') as logs:
            catalog = {item['id']: item for item in module_catalog()}
        self.assertNotIn('fixture-private-value', '\n'.join(logs.output))
        self.assertEqual(catalog['registry_broken']['status'], 'import-error')
        self.assertEqual(catalog['registry_invalid']['status'], 'invalid')
        self.assertEqual(catalog['registry_broken']['diagnostics'][0]['severity'], 'warning')
        self.assertNotIn('registry_broken', dict(module_extensions()))
        validate_config_extensions(self.config())
        for name in ('registry_broken', 'registry_invalid', 'registry_missing'):
            with self.subTest(name=name):
                with self.assertRaises(ConfigurationError) as error:
                    validate_config_extensions(self.config(realms={'1west': {'extensions': {name: {}}}}))
                self.assertEqual(error.exception.field, f'realms.1west.extensions.{name}')

    def test_required_modules_must_load_and_cycles_block_managed_fields(self):
        self.install('registry_top', _DECLARATION + "MODULE_METADATA = ModuleMetadata(requires=('registry_middle',))\n")
        self.install('registry_middle', _DECLARATION + "MODULE_METADATA = ModuleMetadata(requires=('registry_top',))\n")
        self.install('registry_missing_dependency', _DECLARATION + "MODULE_METADATA = ModuleMetadata(requires=('registry_absent',))\n")
        config = self.config(extensions={'registry_top': {}, 'registry_missing_dependency': {}})
        diagnostics = {item['path']: item['code'] for item in module_diagnostics(config)}
        self.assertEqual(diagnostics['extensions.registry_top'], 'module-dependency-cycle')
        self.assertEqual(diagnostics['extensions.registry_missing_dependency'], 'module-dependency-unavailable')
        self.assertNotIn('registry_top', dict(module_extensions()))
        with self.assertRaises(ConfigurationError):
            validate_config_extensions(config)

    def test_invalid_field_metadata_is_isolated_until_configured(self):
        invalid_metadata = {
            'registry_category_typo': "category='extensons'",
            'registry_category_other': "category='directory'",
            'registry_subgroup_path': "module='delivery.host'",
            'registry_subgroup_type': "module=['delivery']",
            'registry_subgroup_length': f"module={'a' * 64!r}",
        }
        for name, metadata in invalid_metadata.items():
            self.install(name, _DECLARATION.replace("'Host')", f"'Host', {metadata})"))
        with self.assertLogs('utils.config.extensions', 'WARNING'):
            catalog = {item['id']: item for item in module_catalog()}

        validate_config_extensions(self.config())
        for name in invalid_metadata:
            with self.subTest(name=name):
                self.assertEqual(catalog[name]['status'], 'invalid')
                self.assertNotIn(name, dict(module_extensions()))
                with self.assertRaises(ConfigurationError) as error:
                    validate_config_extensions(self.config(extensions={name: {}}))
                self.assertEqual(error.exception.field, f'extensions.{name}')

    def test_extension_subgroup_identifier_cannot_duplicate_realm_module_identifier(self):
        self.install('extensions', _DECLARATION.replace(
            "'Host')", "'Host', module='registry_overlap', category='extensions')",
        ))
        self.install('registry_overlap')
        config = self.config(realms={'extensions': {'extensions': {'registry_overlap': {'timeout': 5}}}})
        rows = {row['path']: row for row in describe_managed_fields(config)}
        subgroup = rows['extensions.extensions.remote.host']
        realm_group = rows['realms.extensions.extensions.registry_overlap.timeout']
        self.assertEqual(subgroup['category'], 'extensions')
        self.assertEqual(realm_group['category'], 'extensions')
        self.assertEqual(realm_group['module_id'], 'extensions.extensions.registry_overlap')
        self.assertNotEqual(subgroup['module_id'], realm_group['module_id'])

    def test_declared_conflict_checks_global_and_overlapping_realm_configuration(self):
        self.install('registry_left', _DECLARATION + "MODULE_METADATA = ModuleMetadata(conflicts=('registry_right',))\n")
        self.install('registry_right')
        config = self.config(realms={
            'east': {'extensions': {'registry_left': {'timeout': 4}}},
            'west': {'extensions': {'registry_right': {'timeout': 6}}},
        })
        self.assertEqual(module_diagnostics(config), ())
        changes = {'extensions.registry_right.remote.host': 'fixture-private-value'}
        statuses = {item['id']: item for item in module_catalog(config, overrides=changes)}
        self.assertEqual(statuses['registry_left']['status'], 'blocked')
        self.assertEqual(statuses['registry_left']['diagnostics'][0]['code'], 'module-conflict')
        self.assertEqual(statuses['registry_right']['paths'], ('extensions.registry_right', 'realms.west.extensions.registry_right'))
        self.assertNotIn('fixture-private-value', repr(statuses))

    def test_unknown_deployed_fields_warn_and_malformed_sections_reject(self):
        self.install('registry_live')
        config = self.config(extensions={'registry_live': {'remote': {'host': 'known', 'legacy': 'fixture-private-value'}}})
        diagnostics = module_diagnostics(config)
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(diagnostics[0]['code'], 'module-unknown-field')
        self.assertEqual(diagnostics[0]['path'], 'extensions.registry_live.remote.legacy')
        self.assertEqual(diagnostics[0]['severity'], 'warning')
        self.assertNotIn('fixture-private-value', repr(diagnostics))
        validate_config_extensions(config)
        with self.assertRaises(ConfigurationError) as error:
            validate_config_extensions(self.config(extensions={'registry_live': []}))
        self.assertEqual(error.exception.field, 'extensions.registry_live')

    def test_missing_module_referenced_only_by_published_override_is_reported(self):
        diagnostics = module_diagnostics(self.config(), overrides={'realms.1west.extensions.registry_retired.option': 'fixture-private-value'})
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(diagnostics[0]['code'], 'module-missing')
        self.assertEqual(diagnostics[0]['severity'], 'error')
        self.assertEqual(diagnostics[0]['path'], 'realms.1west.extensions.registry_retired')
        self.assertNotIn('fixture-private-value', repr(diagnostics))
