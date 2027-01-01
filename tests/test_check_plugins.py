import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests' / 'fixtures' / 'plugins'
_RUN_WITH_FIXTURES = '''
import runpy
import sys
from pathlib import Path
from utils import plugins

plugins.ROOT = Path(sys.argv.pop(1))
sys.argv[0] = 'manage.py'
runpy.run_path('manage.py', run_name='__main__')
'''


class CheckPluginsTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.plugins = self.root / 'plugins'
        self.config = self.root / 'private-settings.yaml'
        self.config.write_text('invalid deployment YAML [', encoding='utf-8')
        self.environment = {
            **os.environ,
            'DJANGO_SETTINGS_MODULE': 'config.settings',
            'APP_CONFIG_FILE': str(self.config),
            'SSPP_PLUGIN_TEST_SECRET': 'fixture-secret-that-must-stay-private',
        }

    def run_check(self, *arguments, fixtures=True):
        command = ['-c', _RUN_WITH_FIXTURES, str(self.plugins)] if fixtures else ['manage.py']
        return subprocess.run(
            [sys.executable, '-B', *command, 'check_plugins', *arguments],
            cwd=ROOT, env=self.environment, capture_output=True, text=True,
            encoding='utf-8', timeout=30, check=False,
        )

    def test_source_tree_check_uses_no_deployment_settings(self):
        result = self.run_check(fixtures=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r'Checked [1-9][0-9]* plugins?\.')
        self.assertEqual(self.config.read_text(encoding='utf-8'), 'invalid deployment YAML [')

    def test_single_plugin_verifies_registration_and_limits_diagnostics(self):
        shutil.copytree(FIXTURES, self.plugins)
        malformed = self.plugins / 'sms' / 'broken'
        malformed.mkdir()
        (malformed / 'manifest.json').write_text('sensitive unfinished manifest {', encoding='utf-8')

        result = self.run_check('--kind', 'sms', '--id', 'sequoia_relay')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('sms/sequoia_relay', result.stdout)
        self.assertEqual(result.stderr, '')
        result = self.run_check('--kind', 'sms')
        self.assertEqual(result.returncode, 1)
        self.assertIn('sms/broken  invalid_manifest', result.stderr)
        self.assertNotIn('sensitive unfinished manifest', result.stderr)

        shutil.copytree(self.plugins / 'sms' / 'sequoia_relay', self.plugins / 'sms' / 'duplicate')
        result = self.run_check('--kind', 'sms', '--id', 'sequoia_relay')
        self.assertEqual(result.returncode, 1)
        self.assertIn('sms/sequoia_relay  duplicate_id', result.stderr)
        self.assertNotIn('sms/duplicate', result.stderr)

    def test_invalid_directory_name_requires_a_manifest_and_stays_out_of_diagnostics(self):
        invalid = self.plugins / 'sms' / 'CedarRelay'
        invalid.mkdir(parents=True)
        result = self.run_check('--kind', 'sms')
        self.assertEqual(result.returncode, 0, result.stderr)

        manifest = FIXTURES / 'sms' / 'sequoia_relay' / 'manifest.json'
        shutil.copyfile(manifest, invalid / 'manifest.json')
        for arguments in ((), ('--kind', 'sms')):
            with self.subTest(arguments=arguments):
                result = self.run_check(*arguments)
                self.assertEqual(result.returncode, 1)
                self.assertIn('sms/<invalid-directory>  invalid_directory_name', result.stderr)
                self.assertNotIn('CedarRelay', result.stderr)
        result = self.run_check('--kind', 'sms', '--id', 'sequoia_relay')
        self.assertEqual(result.returncode, 1)
        self.assertIn('sms/sequoia_relay  plugin_not_found', result.stderr)
        self.assertNotIn('invalid_directory_name', result.stderr)

    def test_sms_example_references_follow_the_preview_rules(self):
        package = self.plugins / 'sms' / 'sequoia_relay'
        shutil.copytree(FIXTURES / 'sms' / 'sequoia_relay', package)
        example = package / 'config.yaml.example'
        original = example.read_text(encoding='utf-8')
        variable = 'SSPP_SMS_SEQUOIA_RELAY_ACCESS_TOKEN'
        args = ('--kind', 'sms', '--id', 'sequoia_relay')

        example.write_text(original.replace(variable, f'{variable}:'), encoding='utf-8')
        result = self.run_check(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        for candidate in (
            original.replace(variable, 'SSPP_SMS_SEQUOIA_RELAY_ROUTE'),
            original.replace('${' + variable, 'prefix-${' + variable),
            f"sms:\n  sequoia_relay.access_token: '${{{variable}}}'\n",
        ):
            with self.subTest(candidate=candidate):
                example.write_text(candidate, encoding='utf-8')
                result = self.run_check(*args)
                self.assertEqual(result.returncode, 1)
                self.assertIn('sms/sequoia_relay  invalid_example', result.stderr)
                self.assertNotIn('SSPP_SMS_SEQUOIA_RELAY_', result.stderr)

    def test_invalid_locale_pack_is_reported(self):
        shutil.copytree(FIXTURES / 'locales', self.plugins / 'locales')
        args = ('--kind', 'locales', '--id', 'ja')
        result = self.run_check(*args)
        self.assertEqual(result.returncode, 0, result.stderr)

        catalog = self.plugins / 'locales' / 'ja' / 'locale' / 'ja' / 'LC_MESSAGES' / 'django.mo'
        catalog.write_bytes(b'invalid catalog')
        result = self.run_check(*args)
        self.assertEqual(result.returncode, 1)
        self.assertIn('locales/ja  invalid_locale_catalog', result.stderr)

    def test_invalid_schema_and_example_report_fixed_codes(self):
        package = self.plugins / 'sms' / 'sequoia_relay'
        shutil.copytree(FIXTURES / 'sms' / 'sequoia_relay', package)
        schema = package / 'schema.json'
        document = json.loads(schema.read_text(encoding='utf-8'))
        document['dataSchema']['type'] = 'private-fixture-schema-value'
        schema.write_text(json.dumps(document), encoding='utf-8')
        (package / 'config.yaml.example').write_text('private-fixture-example-value [', encoding='utf-8')

        result = self.run_check('--kind', 'sms', '--id', 'sequoia_relay')
        self.assertEqual(result.returncode, 1)
        self.assertIn('sms/sequoia_relay  invalid_schema', result.stderr)
        self.assertIn('invalid_example', result.stderr)
        self.assertNotIn('private-fixture-', result.stderr)

    def test_bad_arguments_and_a_missing_plugin_fail_with_distinct_codes(self):
        result = self.run_check('--id', 'sequoia_relay')
        self.assertEqual(result.returncode, 2)
        result = self.run_check('--kind', 'sms', '--id', 'sequoia_relay')
        self.assertEqual(result.returncode, 1)
        self.assertIn('sms/sequoia_relay  plugin_not_found', result.stderr)

    def test_registration_cannot_read_deployment_values_open_sockets_or_write_a_database(self):
        package = self.plugins / 'sms' / 'sequoia_relay'
        shutil.copytree(FIXTURES / 'sms' / 'sequoia_relay', package)
        module = package / 'provider.py'
        database = self.root / 'fixture.sqlite3'
        module.write_text(
            'import os\nimport socket\nimport sqlite3\n'
            'assert "SSPP_PLUGIN_TEST_SECRET" not in os.environ\n'
            f'for action in (lambda: open({str(self.config)!r}), socket.socket, '
            f'lambda: sqlite3.connect({str(database)!r})):\n'
            '    try:\n'
            '        action()\n'
            '    except PermissionError:\n'
            '        pass\n'
            '    else:\n'
            '        raise AssertionError("Expected registration to be read-only and offline")\n'
            + module.read_text(encoding='utf-8'),
            encoding='utf-8',
        )
        result = self.run_check('--kind', 'sms', '--id', 'sequoia_relay')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(database.exists())
        self.assertNotIn(self.environment['SSPP_PLUGIN_TEST_SECRET'], result.stdout + result.stderr)
