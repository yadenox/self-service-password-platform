import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from secrets import token_urlsafe

import yaml

from tests.lab.demo import _local_environment
from tests.lab.dropin_plugin_runtime import PROVIDER, TOKEN


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tests' / 'fixtures' / 'plugins' / 'sms' / 'sequoia_relay'


def copy_application(workspace):
    for directory in ('apps', 'conf/schemas', 'config', 'plugins', 'templates', 'utils'):
        shutil.copytree(ROOT / directory, workspace / directory,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.env', '.env.*'))
    for filename in ('manage.py', 'conf/config.yaml.example', 'conf/config.schema.json', 'conf/logging_config.yaml',
                     'deploy/restart/file_agent.py', 'tests/__init__.py', 'tests/offline.py', 'tests/lab/__init__.py',
                     'tests/lab/demo.py', 'tests/lab/employee_preview.py',
                     'tests/lab/schema_form_server.py', 'tests/lab/dropin_plugin_runtime.py'):
        target = workspace / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / filename, target)


def copy_third_party_plugin(target):
    shutil.copytree(FIXTURE, target, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    replacements = {
        FIXTURE.name: PROVIDER,
        'SSPP_SMS_SEQUOIA_RELAY_ACCESS_TOKEN': TOKEN,
        'Sequoia Relay': 'Cedar Relay',
        '红杉中继': '雪松中继',
    }
    for name in ('manifest.json', 'schema.json', 'provider.py', 'config.yaml.example',
                 'locales/en.json', 'locales/zh-hans.json'):
        path = target / name
        source = path.read_text(encoding='utf-8')
        for old, new in replacements.items():
            source = source.replace(old, new)
        path.write_text(source, encoding='utf-8')


def create_config(path):
    config = yaml.safe_load((ROOT / 'conf' / 'config.yaml.example').read_text(encoding='utf-8'))
    config['app'].update(secret_key=token_urlsafe(48), debug=False, allowed_hosts=['testserver'])
    config['auth'].update(provider='', providers=[], directory_login=True)
    config['oauth']['home_url'] = 'http://testserver'
    config['ldap'].update(host='dc.hq.example.invalid', domain='hq.example.invalid',
                          base_dn='OU=People,DC=hq,DC=example,DC=invalid',
                          login_user='fixture-ldap', login_password='Fixture!Directory27')
    config['ldap']['security'].update(validate_permissions_on_startup=False, validation_mode='disabled')
    config['control'].update(enabled=True, managed_config=False, file_config=True)
    config['control']['database'].update(engine='sqlite', name=str(path.parent / 'fixture.sqlite3'))
    config['sms'].update(enabled=False, provider='twilio')
    config['recovery'].update(reset=[], unlock=[])
    path.write_text('# Independent deployment fixture.\n' + yaml.safe_dump(config, allow_unicode=True),
                    encoding='utf-8')
    path.chmod(0o600)


class DropInSMSTests(unittest.TestCase):
    @unittest.skipIf(os.name == 'nt', 'The isolated file-agent fixture requires Unix file permissions')
    def test_full_dropin_lifecycle_with_fresh_wsgi_processes(self):
        with tempfile.TemporaryDirectory(prefix='sspp-dropin-sms-') as directory:
            root = Path(directory)
            workspace = root / 'application'
            state = root / 'state'
            state.mkdir()
            path = state / 'config.yaml'
            copy_application(workspace)
            create_config(path)

            secret = 'cedar-fixture-local-token'
            environment = _local_environment(state)
            environment.update(DJANGO_SETTINGS_MODULE='config.settings', APP_CONFIG_FILE=str(path),
                               LOG_PATH=str(state / 'log'), SSPP_FILE_CONFIG='1', PYTHONUTF8='1', **{TOKEN: secret})
            installed = workspace / 'plugins' / 'sms' / PROVIDER

            def execute(args, environ):
                result = subprocess.run(
                    [sys.executable, '-B', *args], cwd=workspace, env=environ,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    encoding='utf-8', errors='replace', timeout=90, check=False,
                )
                return result.returncode, result.stdout.replace(secret, '[fixture value]')

            def run(phase):
                status, output = execute(['-m', 'tests.lab.dropin_plugin_runtime', phase, str(path)], environment)
                self.assertEqual(status, 0, output)
                self.assertIn(f'{phase}: OK', output)

            run('baseline')
            copy_third_party_plugin(installed)
            checker_env = _local_environment(state)
            checker_env.pop('DJANGO_SETTINGS_MODULE')
            checker_env['PYTHONUTF8'] = '1'
            check = ['manage.py', 'check_plugins', '--kind', 'sms', '--id', PROVIDER]
            status, output = execute(check, checker_env)
            self.assertEqual(status, 0, output)
            self.assertIn(f'sms/{PROVIDER}', output)

            english = installed / 'locales' / 'en.json'
            original = english.read_bytes()
            messages = json.loads(original)
            key = f'field.sms.{PROVIDER}.route.group'
            del messages[key]
            try:
                english.write_text(json.dumps(messages), encoding='utf-8')
                status, output = execute(check, checker_env)
                self.assertEqual(status, 1, output)
                self.assertIn(f'sms/{PROVIDER}', output)
                self.assertIn('invalid_schema_locale', output)
            finally:
                english.write_bytes(original)

            run('install')
            run('active')
            run('disabled')
            installed.rename(root / 'removed-plugin')
            status, output = execute(check, checker_env)
            self.assertEqual(status, 1, output)
            self.assertIn(f'sms/{PROVIDER}', output)
            self.assertIn('plugin_not_found', output)
            run('removed')

            source = path.read_text(encoding='utf-8')
            self.assertFalse(secret in source, 'YAML must contain references only')
            self.assertFalse(yaml.safe_load(source)['sms'].get(PROVIDER), 'Uninstalled plugin fields should be removed')
            self.assertTrue(source.startswith('# Independent deployment fixture.\n'))
            backups = list((state / 'backups').glob('*.yaml'))
            self.assertEqual(len(backups), 2)
            for backup in backups:
                self.assertFalse(secret in backup.read_text(encoding='utf-8'), 'Backups must contain references only')
