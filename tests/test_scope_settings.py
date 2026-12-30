import json
import os
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from apps.setup.wizard import DirectoryForm, _canonical_yaml, build_config, preflight
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.ldap_scope import dn_is_within, dn_key, read_ldap_scope
from utils.config.managed import describe_managed_fields, merge_overrides


BASE = 'ou=people,dc=example,dc=invalid'
STAFF = f'ou=staff,{BASE}'
CONTRACT = f'ou=contract,{BASE}'
EXCLUDED = f'ou=service,{STAFF}'
GROUP = 'cn=Password Self Service,ou=groups,dc=example,dc=invalid'


class LDAPScopeSettingsTests(SimpleTestCase):
    def setUp(self):
        self.config = ConfigManager()
        self.config._config = deepcopy(get_config().to_dict())
        self.ldap = self.config._config['ldap']
        self.ldap['base_dn'] = BASE

    def test_legacy_and_explicit_ranges(self):
        self.assertEqual(read_ldap_scope(self.config).allowed_ous, (BASE,))
        self.ldap['scope'] = {'allowed_ous': [], 'allowed_groups': []}
        self.assertEqual(read_ldap_scope(self.config).allowed_ous, (BASE,))
        self.assertEqual(read_ldap_scope(self.config).allowed_groups, ())
        self.ldap['scope'] = {
            'allowed_ous': [STAFF, CONTRACT], 'excluded_ous': [EXCLUDED, CONTRACT], 'allowed_groups': [GROUP],
        }
        scope = read_ldap_scope(self.config)
        self.assertEqual(scope.allowed_ous, (STAFF, CONTRACT))
        self.assertEqual(scope.excluded_ous, (EXCLUDED, CONTRACT))
        self.assertEqual(scope.allowed_groups, (GROUP,))
        self.ldap['scope']['allowed_ous'] = [BASE]
        self.assertEqual(read_ldap_scope(self.config).allowed_ous, (BASE,))

    def test_dn_comparison_respects_components_and_escaped_values(self):
        self.assertEqual(dn_key(r'OU=Finan\C3\A7as,dc=example,dc=invalid'),
                         dn_key('ou=finanças,DC=EXAMPLE,DC=invalid'))
        self.assertEqual(dn_key(r'CN=One\, Two+UID=01,DC=example,DC=invalid'),
                         dn_key(r'uid=01+cn=one\2c two,dc=example,dc=invalid'))
        self.assertTrue(dn_is_within(f'uid=worker,{STAFF}', BASE))
        self.assertTrue(dn_is_within(BASE.upper(), BASE))
        self.assertFalse(dn_is_within(r'cn=a\,ou\=people,dc=example,dc=invalid', BASE))
        self.assertFalse(dn_is_within('ou=staff,ou=extra-people,dc=example,dc=invalid', BASE))

    def test_invalid_scope_fails_startup_without_network(self):
        for scope, field in (
            (None, 'ldap.scope'),
            ({'allowed_groups': GROUP}, 'ldap.scope.allowed_groups'),
            ({'allow_ous': [STAFF]}, 'ldap.scope'),
            ({'allowed_ous': ['ou=staff,ou=people,dc=other,dc=invalid']}, 'ldap.scope.allowed_ous'),
            ({'excluded_ous': ['ou=people,dc=another,dc=invalid']}, 'ldap.scope.excluded_ous'),
            ({'allowed_ous': [STAFF, STAFF.upper()]}, 'ldap.scope.allowed_ous'),
            ({'allowed_groups': [GROUP, GROUP.replace('Password', r'\50assword')]}, 'ldap.scope.allowed_groups'),
            ({'allowed_groups': ['cn=short']}, 'ldap.scope.allowed_groups'),
            ({'allowed_groups': ['']}, 'ldap.scope.allowed_groups'),
            ({'allowed_groups': [False]}, 'ldap.scope.allowed_groups'),
            ({'excluded_ous': [f'ou=service?,{STAFF}']}, 'ldap.scope.excluded_ous'),
            ({'allowed_groups': [r'cn=service\2a,ou=groups,dc=example,dc=invalid']}, 'ldap.scope.allowed_groups'),
        ):
            with self.subTest(scope=scope):
                self.ldap['scope'] = scope
                with self.assertRaises(ConfigurationError) as error:
                    build_runtime_settings(self.config, {'APP_ENV': 'dev'})
                self.assertEqual(error.exception.field, field)

    def test_old_dev_configuration_may_omit_base_until_scopes_are_configured(self):
        del self.ldap['base_dn']
        self.assertEqual(read_ldap_scope(self.config).allowed_ous, ())
        build_runtime_settings(self.config, {'APP_ENV': 'dev'})
        self.ldap['scope'] = {'allowed_groups': [GROUP]}
        with self.assertRaises(ConfigurationError) as error:
            build_runtime_settings(self.config, {'APP_ENV': 'dev'})
        self.assertEqual(error.exception.field, 'ldap.base_dn')

    def test_ad_scope_rejects_child_domain_ous_and_openldap_accepts_the_subtree(self):
        child = 'ou=staff,dc=child,dc=example,dc=invalid'
        self.ldap.update(base_dn='dc=example,dc=invalid', scope={'allowed_ous': [child]})
        with self.assertRaises(ConfigurationError) as error:
            read_ldap_scope(self.config)
        self.assertEqual(error.exception.field, 'ldap.scope.allowed_ous')
        self.ldap['type'] = 'openldap'
        self.assertEqual(read_ldap_scope(self.config).allowed_ous, (child,))

    def test_error_uses_scope_realm_with_no_values(self):
        raw = self.config._config
        providers = raw['oauth_providers']
        raw['realms'] = {
            'east': {'ldap': deepcopy(self.ldap), 'oauth_providers': providers},
            'west': {'ldap': {**self.ldap, 'base_dn': 'ou=people,dc=west,dc=invalid',
                             'scope': {'allowed_ous': [STAFF]}}, 'oauth_providers': providers},
        }
        with self.assertRaises(ConfigurationError) as error:
            build_runtime_settings(self.config, {'APP_ENV': 'dev'})
        self.assertEqual(error.exception.field, 'realms.west.ldap.scope.allowed_ous')
        self.assertNotIn(STAFF, str(error.exception))

    def test_offline_doctor_reports_scope_error_without_directory_probe(self):
        self.config._config['oauth']['home_url'] = 'https://password.example.invalid'
        self.ldap['security'].update(validate_permissions_on_startup=True, validation_mode='strict')
        self.ldap['scope'] = {'excluded_ous': ['ou=foreign,dc=other,dc=invalid']}
        output = StringIO()
        with TemporaryDirectory() as temp:
            path = Path(temp) / 'config.yaml'
            path.write_text(yaml.safe_dump(self.config.to_dict()), encoding='utf-8')
            env = {'APP_ENV': 'production', 'APP_CONFIG_FILE': str(path), 'APP_REPLICAS': '1', 'GUNICORN_WORKERS': '1'}
            with patch.dict(os.environ, env, clear=True), patch(
                'apps.password_manager.management.commands.doctor.probe_ldap',
            ) as probe, self.assertRaises(CommandError):
                call_command('doctor', '--json', stdout=output)
            probe.assert_not_called()
        report = json.loads(output.getvalue())
        self.assertIn('ldap.scope.excluded_ous', [item['id'] for item in report['checks']])
        self.assertNotIn('ou=foreign', output.getvalue())

    def test_managed_scope_can_narrow_but_never_remove_deployment_constraints(self):
        self.ldap['scope'] = {'allowed_groups': [GROUP], 'allowed_ous': [STAFF], 'excluded_ous': [EXCLUDED]}
        rows = {field['path']: field for field in describe_managed_fields(self.config)}
        self.assertEqual(rows['ldap.scope.allowed_groups']['value'], [GROUP])
        for field in ('allowed_ous', 'excluded_ous', 'allowed_groups'):
            path = f'ldap.scope.{field}'
            self.assertFalse(rows[path]['read_only'])
            with self.assertRaises(ConfigurationError):
                merge_overrides(self.config, {path: []})
        with self.assertRaises(ConfigurationError):
            merge_overrides(self.config, {'ldap.scope.allowed_ous': [CONTRACT]})
        child = 'ou=north,' + STAFF
        narrowed = merge_overrides(self.config, {'ldap.scope.allowed_ous': [child]})
        self.assertEqual(narrowed.get('ldap.scope.allowed_ous'), [child])
        self.assertEqual(narrowed.get('ldap.scope.excluded_ous'), [EXCLUDED])


class WizardScopeTests(SimpleTestCase):
    def setUp(self):
        self.directory = {'ldap_type': 'ad', 'host': 'ldap.example.invalid', 'domain': 'example.invalid', 'base_dn': BASE}
        self.env = {
            'DJANGO_SECRET_KEY': 'synthetic-wizard-key-for-scope-tests-123456',
            'LDAP_LOGIN_USER': 'service', 'LDAP_LOGIN_PASSWORD': 'synthetic-directory-password',
        }

    def _export(self, directory):
        return build_config({
            'site': {'home_url': 'https://password.example.invalid'},
            'directory': directory,
            'authentication': {'directory_login': True},
        }, self.env)

    def test_empty_and_nonempty_wizard_scopes_round_trip(self):
        old = self._export(self.directory)
        self.assertNotIn('scope', yaml.safe_load(old)['ldap'])
        self.assertEqual(_canonical_yaml(old, self.env), old)
        form = DirectoryForm({**self.directory, 'allowed_ous': f'{STAFF}\r\n{CONTRACT}',
                              'excluded_ous': EXCLUDED, 'allowed_groups': GROUP})
        self.assertTrue(form.is_valid(), form.errors)
        result = self._export(form.cleaned_data)
        self.assertEqual(yaml.safe_load(result)['ldap']['scope'], {
            'allowed_ous': [STAFF, CONTRACT], 'excluded_ous': [EXCLUDED], 'allowed_groups': [GROUP],
        })
        self.assertEqual(_canonical_yaml(result, self.env), result)
        with patch('apps.setup.wizard.LDAPFactory.create_adapter') as create_adapter:
            wrong_scope = result.replace(STAFF, 'ou=staff,dc=foreign,dc=invalid')
            self.assertFalse(preflight(wrong_scope, self.env)[0]['ok'])
            create_adapter.assert_not_called()

    def test_invalid_form_does_not_accept_empty_duplicate_or_indirect_entries(self):
        for value in (f'{STAFF}\n{STAFF.upper()}', f'ou=${{DJANGO_SECRET_KEY}},{BASE}',
                      'ou=elsewhere,dc=foreign,dc=invalid', f'{STAFF}\n\n{CONTRACT}'):
            with self.subTest(value=value):
                self.assertFalse(DirectoryForm({**self.directory, 'allowed_ous': value}).is_valid())
