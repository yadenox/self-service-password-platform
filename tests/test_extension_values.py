import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase

from apps.control.config_forms import ManagedSettingsForm
from apps.control.config_yaml import dump_managed_yaml, parse_managed_yaml
from utils.config import get_config, modules
from utils.config.config_manager import ConfigurationError
from utils.config.extensions import module_catalog, module_extensions
from utils.config.managed import describe_managed_fields, validate_overrides


_DECLARATION = '''
from utils.config.extensions import ConfigExtension
from utils.config.managed import ManagedField

CONFIG_EXTENSION = ConfigExtension('Value fixture', fields=(
    ManagedField('endpoint', 'Endpoint'),
    ManagedField('message', 'Message', 'textarea', max_length=5),
    ManagedField('literal_message', 'Literal message', 'textarea', max_length=5, preserve_whitespace=True),
    ManagedField('literal_items', 'Literal items', 'string_list', preserve_whitespace=True),
    ManagedField('token', 'Optional token', secret=True, default=''),
), realm_fields=(ManagedField('timeout', 'Timeout', 'integer', default=5, min_value=1, max_value=30),),
    credential_targets=('endpoint',))
'''


class ExtensionValueTests(SimpleTestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(modules, '__path__', [*modules.__path__, str(self.directory)]))
        module_extensions.cache_clear()
        self.addCleanup(module_extensions.cache_clear)
        self.baseline = get_config().to_dict()
        self.environ = {'APP_ENV': 'dev'}

    def install(self, name, declaration=_DECLARATION):
        (self.directory / f'{name}.py').write_text(declaration, encoding='utf-8')
        self.addCleanup(sys.modules.pop, f'{modules.__name__}.{name}', None)

    def rows(self, overrides=None):
        return {row['path']: row for row in describe_managed_fields(self.baseline, overrides)}

    def test_example_file_is_scoped_and_does_not_supply_live_defaults(self):
        from apps.control.config_documents import module_example

        self.install('notebook')
        (self.directory / 'notebook.yaml.example').write_text(
            "extensions:\n  notebook:\n    endpoint: 'demo.example'  # Demo host\n"
            "    token: sample-secret\n    unknown: private-value\n", encoding='utf-8')
        rows = [r for path, r in self.rows().items() if path.startswith('extensions.notebook.')]
        example = module_example(rows)
        self.assertIn('Demo host', example)
        self.assertNotIn('sample-secret', example)
        self.assertNotIn('private-value', example)
        self.assertEqual(dump_managed_yaml(rows), '')
        self.assertEqual(parse_managed_yaml('extensions: {notebook: {timeout: 5}}', rows),
                         {'extensions.notebook.timeout': 5})

    def editor_changes(self, name, form_value, yaml_value):
        path = f'extensions.value_fixture.{name}'
        row = self.rows()[path]
        form = ManagedSettingsForm([row], {f'config-{path}': form_value})
        self.assertTrue(form.is_valid(), form.errors)
        source = yaml.safe_dump({'extensions': {'value_fixture': {name: yaml_value}}})
        changes = form.changes()
        self.assertEqual(changes, parse_managed_yaml(source, [row]))
        return changes

    def test_invalid_declared_defaults_are_isolated_and_block_configured_modules(self):
        for name, default in (('invalid_range', '0'), ('invalid_type', "'5'")):
            self.install(name, _DECLARATION.replace('default=5', f'default={default}'))
        self.install('invalid_validator', _DECLARATION.replace('default=5', 'default=5, validator=lambda value: value > 10'))
        with self.assertLogs('utils.config.extensions', 'WARNING'):
            catalog = {entry['id']: entry for entry in module_catalog()}
        validate_overrides(self.baseline, {}, self.environ)
        for name in ('invalid_range', 'invalid_type', 'invalid_validator'):
            with self.subTest(name=name):
                self.assertEqual(catalog[name]['status'], 'invalid')
                self.assertNotIn(name, dict(module_extensions()))
                self.baseline['extensions'] = {name: {}}
                with self.assertRaises(ConfigurationError) as rejected:
                    validate_overrides(self.baseline, {}, self.environ)
                self.assertEqual(rejected.exception.field, f'extensions.{name}')

    def test_realm_default_matches_editor_and_runtime_without_writing_an_override(self):
        self.install('value_fixture')
        self.baseline['realms'] = {
            realm: {'providers': [], 'ldap': self.baseline['ldap']} for realm in ('east', 'west')
        }
        east = 'realms.east.extensions.value_fixture.timeout'
        west = 'realms.west.extensions.value_fixture.timeout'
        overrides = {east: 10}
        effective, _ = validate_overrides(self.baseline, overrides, self.environ)
        self.assertEqual(effective.get_extension('value_fixture', 'timeout', realm='east'), 10)
        self.assertEqual(effective.get_extension('value_fixture', 'timeout', realm='west'), 5)
        rows = self.rows(overrides)
        row = rows[west]
        self.assertEqual((row['value'], row['current_value'], row['source'], row['status']), (5, 5, 'default', 'default'))
        self.assertFalse(row['configured'])
        self.assertEqual(parse_managed_yaml(dump_managed_yaml([row]), [row]), {})
        token = rows['extensions.value_fixture.token']
        self.assertEqual(effective.get_extension('value_fixture', 'token'), '')
        self.assertIsNone(token['current_value'])
        self.assertFalse(token['configured'])

    def test_unchanged_legacy_whitespace_is_preserved_but_can_be_removed(self):
        self.install('value_fixture')
        self.baseline['extensions'] = {'value_fixture': {'endpoint': ' old.invalid '}}
        path = 'extensions.value_fixture.endpoint'
        original = self.rows()[path]['value']
        self.assertEqual(self.editor_changes('endpoint', original, original), {})
        changes = self.editor_changes('endpoint', 'old.invalid', 'old.invalid')
        self.assertEqual(changes, {path: 'old.invalid'})
        effective, _ = validate_overrides(self.baseline, changes, self.environ)
        self.assertEqual(effective.get_extension('value_fixture', 'endpoint'), 'old.invalid')

    def test_textarea_newlines_are_normalized_before_length_validation(self):
        self.install('value_fixture')
        for name, submitted, expected in (
            ('message', 'ab\r\ncd', 'ab\ncd'),
            ('literal_message', ' a\r\nb ', ' a\nb '),
        ):
            with self.subTest(name=name):
                changes = self.editor_changes(name, submitted, submitted)
                self.assertEqual(changes, {f'extensions.value_fixture.{name}': expected})
                effective, _ = validate_overrides(self.baseline, changes, self.environ)
                self.assertEqual(effective.get_extension('value_fixture', name), expected)

    def test_literal_list_keeps_whitespace_and_blank_items_in_both_editors(self):
        self.install('value_fixture')
        name = 'literal_items'
        path = f'extensions.value_fixture.{name}'
        items = [' ', 'second', '']
        changes = self.editor_changes(name, ' \r\nsecond\r\n\r\n', items)
        self.assertEqual(changes, {path: items})
        effective, _ = validate_overrides(self.baseline, changes, self.environ)
        self.assertEqual(effective.get_extension('value_fixture', name), items)
        self.baseline['extensions'] = {'value_fixture': {name: items}}
        form = ManagedSettingsForm([self.rows()[path]])
        self.assertEqual(self.editor_changes(name, form[path].value(), items), {})
        self.assertEqual(self.editor_changes(name, '', []), {path: []})
