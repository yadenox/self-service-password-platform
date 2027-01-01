"""Exercise delivery and validation in a source tree with removed plugins."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]
REMOVED = (
    ('sms', 'tencent'), ('sms', 'http'), ('authentication', 'ding'), ('authentication', 'saml'),
    ('notifications', 'teams'), ('directory', 'ad'), ('mfa', 'radius'), ('locales', 'ja'),
)


class PluginDeliveryTests(TestCase):
    def test_removed_packages_leave_no_active_provider_or_configuration_example(self):
        with TemporaryDirectory(prefix='sspp-plugin-removal-') as folder:
            temporary = Path(folder)
            project = temporary / 'project'
            project.mkdir()
            for name in ('apps', 'config', 'utils', 'conf/schemas', 'plugins'):
                shutil.copytree(ROOT / name, project / name, ignore=shutil.ignore_patterns('__pycache__'))
            for name in ('manage.py', 'tests/__init__.py', 'tests/lab/check_app_image.py', 'tests/lab/export_schema.py',
                         'deploy/linux/plugin_examples.py'):
                target = project / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, target)
            locale = project / 'plugins/locales/ja'
            if not locale.exists():
                shutil.copytree(ROOT / 'tests/fixtures/plugins/locales/ja', locale)
            legacy = project / 'utils/sms/providers/legacy_fixture'
            legacy.mkdir()
            (legacy / '__init__.py').touch()
            (legacy / 'provider.py').write_text(
                'from utils.sms.providers.mock_provider import MockSMSProvider\n\n'
                'class LegacyFixture(MockSMSProvider):\n'
                '    provider_type = "legacy_fixture"\n', encoding='utf-8',
            )

            def run(*args, status=0):
                process = subprocess.run([sys.executable, '-B', *args], cwd=project, text=True,
                                         capture_output=True, timeout=60)
                self.assertEqual(process.returncode, status, process.stderr or process.stdout)
                return process

            inventory_command = ('-m', 'tests.lab.check_app_image', '--provider-inventory')
            before = json.loads(run(*inventory_command).stdout)
            for kind, name in REMOVED:
                self.assertIn(name, before['plugins'][kind])
                (project / 'plugins' / kind / name).rename(temporary / f'{kind}-{name}')

            after = json.loads(run(*inventory_command).stdout)
            self.assertIn('mock', after['legacy']['sms'])
            self.assertIn('legacy_fixture', after['legacy']['sms'])
            self.assertIn('openldap', after['plugins']['directory'])
            for kind, name in REMOVED:
                with self.subTest(kind=kind, name=name):
                    self.assertNotIn(name, after['plugins'][kind])
                    self.assertNotIn(name, after['legacy'].get(kind, ()))
                    prefix = f'plugins/{kind}/{name}/'
                    self.assertFalse(any(path.startswith(prefix) for path in after['assets']))

            examples = run('-m', 'deploy.linux.plugin_examples').stdout.splitlines()
            self.assertTrue(examples)
            for kind, name in REMOVED:
                self.assertFalse(any(line.startswith(f'plugins/{kind}/{name}/') for line in examples))

            run('manage.py', 'check_plugins')
            missing = run('manage.py', 'check_plugins', '--kind', 'sms', '--id', 'tencent', status=1)
            self.assertIn('sms/tencent  plugin_not_found', missing.stderr)
            registrations = json.loads(run('-c', '''
import json
from apps.password_manager.office_notifications import office_message_adapters
from utils.i18n.locale_plugins import locale_plugins
from utils.ldap.factory import LDAPFactory
from utils.mfa_otp import otp_provider_statuses
from utils.oauth.factory import OAuthFactory
from utils.sms.factory import SMSFactory
print(json.dumps({
    'sms': SMSFactory.list_providers(), 'authentication': list(OAuthFactory.login_providers()),
    'notifications': list(office_message_adapters()), 'directory': LDAPFactory.get_supported_types(),
    'mfa': [entry['id'] for entry in otp_provider_statuses() if entry['status'] == 'available'],
    'locales': [plugin.id for plugin in locale_plugins()],
}))
''').stdout)
            self.assertIn('legacy_fixture', registrations['sms'])
            self.assertIn('openldap', registrations['directory'])
            for kind, name in REMOVED:
                self.assertNotIn(name, registrations[kind])
            run('-m', 'tests.lab.export_schema')
            run('-m', 'tests.lab.export_schema', '--check')
            schema = json.loads((project / 'conf/config.schema.json').read_text(encoding='utf-8'))['properties']
            sms = schema['sms']['properties']
            self.assertFalse({'tencent', 'http'} & sms.keys())
            self.assertTrue({'enabled', 'mobile_mapping', 'mock'} <= sms.keys())
            self.assertEqual({'enabled', 'provider', 'providers'}, schema['mfa']['properties']['radius']['properties'].keys())
            login = schema['login']['properties']
            self.assertFalse({'ding', 'saml'} & login['labels']['properties'].keys())
            self.assertFalse({'ding', 'saml'} & set(login['primary']['examples']))
            self.assertIn('directory', login['primary']['examples'])
            realm = schema['realms']['additionalProperties']['properties']
            for fields in (schema, realm):
                ldap = fields['ldap']['properties']
                self.assertNotIn('ad', ldap)
                self.assertTrue({'openldap', 'managed_targets', 'security'} <= ldap.keys())
                providers = fields['oauth_providers']['properties']
                self.assertFalse({'ding', 'saml'} & providers.keys())
                self.assertIn('provider_name', providers['wework']['properties'])
                mappings = fields['oauth']['properties']['user_identifier_mapping']['properties']
                self.assertNotIn('ding', mappings)
