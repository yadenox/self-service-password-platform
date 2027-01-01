import os
import re
import stat
import subprocess
import sys
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from apps.control import deployment_changes
from apps.control.deployment_changes import DeploymentChangeError
from tests.settings import data as offline_config
from utils.config.extensions import ConfigExtension
from utils.config.managed import ManagedField
from utils.oauth import OAuthFactory


class DeploymentChangeTests(SimpleTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.source = self.directory / 'config.yaml'
        self.patch_file = self.directory / 'changes.yaml'
        self.output = self.directory / 'config.candidate.yaml'
        self.data = deepcopy(offline_config)
        self.data['app']['secret_key'] = '${FIXTURE_DEPLOYMENT_SIGNING}'
        self.data['ldap']['login_password'] = '${FIXTURE_DIRECTORY_CREDENTIAL}'
        self.data['app']['allowed_hosts'] = ['testserver']
        self.data['ldap']['read_hosts'] = ['replica.example.invalid']
        self.data['ldap']['ad']['tls']['local_private_key_file'] = '/run/secret-fixture/private-key.pem'
        self.data['cache']['redis']['url'] = 'rediss://hidden-user:synthetic-redis-password@cache.invalid/0'
        self.data['extension-sensitive-name'] = {'explicit-private-key': 'sentinel-private-value'}
        self.enterContext(override_settings(CONFIG_FILE=self.source, SECRET_KEY='fixture-deployment-hmac-key'))
        self.enterContext(patch.dict(os.environ, {
            'APP_ENV': 'dev',
            'FIXTURE_DEPLOYMENT_SIGNING': 'fixture-password-deployment-signing-key-for-tests',
            'FIXTURE_DIRECTORY_CREDENTIAL': 'fixture-expanded-directory-password',
        }))
        self.save_source()

    def save_source(self):
        self.source.write_text(yaml.safe_dump(self.data, allow_unicode=True, sort_keys=False), encoding='utf-8')

    def export(self):
        return deployment_changes.load_deployment_patch(deployment_changes.build_deployment_patch())

    def encode(self, change):
        return yaml.safe_dump(change, allow_unicode=True, sort_keys=False)

    def write_patch(self, change):
        self.patch_file.write_text(self.encode(change), encoding='utf-8')

    def run_merge(self, *, output=None):
        console = StringIO()
        call_command('merge_deployment_changes', '--changes', str(self.patch_file),
                     '--output', str(output or self.output), stdout=console)
        return console.getvalue()

    def test_deployment_editor_cannot_remove_last_employee_login(self):
        self.data['auth'].update(provider='', providers=[], directory_login=True)
        self.save_source()
        change = self.export()
        change['configuration']['auth']['directory_login'] = False
        with self.assertRaisesRegex(DeploymentChangeError, '请保留至少一种员工登录方式'):
            deployment_changes.validate_deployment_patch(self.encode(change))

    def test_export_keeps_the_native_hierarchy_without_exposing_secrets(self):
        self.data['oauth']['home_url'] = 'https://user:synthetic-url-secret@portal.invalid/?access_token=fixture'
        self.data['oauth_providers']['oidc'] = {
            'issuer': 'https://id.example.invalid/realms/path-credential-fixture',
            'client_id': 'public-client-id',
        }
        self.data['ldap']['extension-password-as-key'] = ['synthetic-extension-value']
        self.save_source()
        irrelevant = self.directory / 'untrusted-config.yaml'
        irrelevant.write_text('app:\n  title: unwanted-source-name\n', encoding='utf-8')
        with patch.dict(os.environ, {'APP_CONFIG_FILE': str(irrelevant)}):
            text = deployment_changes.build_deployment_patch()
        document = deployment_changes.load_deployment_patch(text)['configuration']
        self.assertEqual(document['ldap']['host'], 'directory.invalid')
        self.assertEqual(document['oauth_providers']['wework']['corp_id'], 'offline-corp')
        self.assertEqual(document['oauth_providers']['oidc']['client_id'], 'public-client-id')
        self.assertEqual(document['ldap']['base_dn'], 'dc=example,dc=invalid')
        self.assertIn('__sspp_preserved__', document)
        self.assertIn('__sspp_preserved__', document['ldap'])
        for hidden in (
            'synthetic-url-secret', 'access_token', 'portal.invalid', 'hidden-user', 'synthetic-redis-password',
            'fixture-expanded-directory-password', 'FIXTURE_DIRECTORY_CREDENTIAL', 'FIXTURE_DEPLOYMENT_SIGNING',
            '/run/secret-fixture', 'extension-sensitive-name', 'explicit-private-key', 'sentinel-private-value',
            'extension-password-as-key', 'synthetic-extension-value', 'unwanted-source-name', 'offline-service',
            'path-credential-fixture', 'id.example.invalid',
        ):
            self.assertNotIn(hidden, text)

    def test_plugin_deployment_policy_preserves_version_one_provider_paths(self):
        oauth = {
            'wework': {'corp_id': 'corporation', 'agent_id': 123, 'scope': 'snsapi_base', 'agent_secret': 'synthetic'},
            'ding': {'corp_id': 'corporation', 'app_id': 123, 'app_key': 'application', 'app_secret': 'synthetic'},
            'feishu': {'app_id': 'application', 'app_secret': 'synthetic'},
            'oidc': {'issuer': 'https://id.example.invalid', 'client_id': 'application', 'client_secret': 'synthetic',
                     'ca_certs_file': 'synthetic', 'backchannel_origin': 'synthetic'},
        }
        data = deepcopy(self.data)
        data['oauth_providers'] = deepcopy(oauth)
        data['realms'] = {'branch': {'oauth_providers': oauth}}
        for name in ('aliyun', 'tencent', 'huawei'):
            data['sms'][name] = {'application': 'synthetic'}

        for legacy in (True, False):
            with self.subTest(legacy=legacy):
                view, editable, containers = deployment_changes._project(data, b'fixture', '0' * 64, legacy=legacy)
                for path in (('oauth_providers',), ('realms', 'realm-1', 'oauth_providers')):
                    public = view if len(path) == 1 else view['realms']['realm-1']
                    for provider, section in oauth.items():
                        self.assertEqual(public['oauth_providers'][provider].keys(), section.keys())
                        for field, value in section.items():
                            field_path = (*path, provider, field)
                            displayed = public['oauth_providers'][provider][field]
                            if value == 'synthetic':
                                self.assertTrue(displayed.startswith('sspp:preserve:'))
                                self.assertNotIn(field_path, editable)
                            else:
                                self.assertEqual(displayed, value)
                                self.assertIn(field_path, editable)
                for name in ('aliyun', 'tencent', 'huawei'):
                    self.assertTrue(view['sms'][name].startswith('sspp:preserve:'))
                    self.assertNotIn(('sms', name), editable)
                proposal = deepcopy(view)
                proposal['oauth_providers']['wework']['scope'] = 'snsapi_privateinfo'
                merged = deployment_changes._apply_projection(data, proposal, view, editable, {} if legacy else containers)
                self.assertEqual(merged['oauth_providers']['wework']['scope'], 'snsapi_privateinfo')
                with self.assertRaises(DeploymentChangeError):
                    proposal['oauth_providers']['wework']['scope'] = 'unlisted-scope'
                    deployment_changes._apply_projection(data, proposal, view, editable, {} if legacy else containers)

    def test_new_and_missing_providers_do_not_inherit_deployment_permissions(self):
        data = {
            'oauth_providers': {'entra': {'client_id': 'new-application'}, 'wework': {'corp_id': 'old-application'}},
            'sms': {'twilio': {'account_sid': 'new-account', 'api_key_secret': 'private-credential'}},
        }
        fields = [ManagedField(path, 'Fixture field', deployment_editable=True) for path in (
            'oauth_providers.wework.corp_id', 'oauth_providers.entra.client_id', 'sms.twilio.account_sid',
        )]
        with patch.dict(OAuthFactory._providers), patch.object(deployment_changes, 'deployment_fields', return_value=fields):
            OAuthFactory._providers.pop('wework')
            view, editable, containers = deployment_changes._project(data, b'fixture', '0' * 64)
        self.assertEqual(view['oauth_providers'].keys(), {'__sspp_preserved__'})
        self.assertEqual(view['sms'].keys(), {'__sspp_preserved__'})
        self.assertFalse(editable)
        with self.assertRaises(DeploymentChangeError):
            proposal = deepcopy(view)
            proposal['sms']['twilio'] = {'account_sid': 'replacement'}
            deployment_changes._apply_projection(data, proposal, view, editable, containers)

    def test_plugin_policy_cannot_expose_write_only_or_unsafe_values(self):
        plugin = OAuthFactory.provider_class('oidc').__plugin__
        data = {'oauth_providers': {'oidc': {
            'client_id': {'value': 'unexpected-structure'}, 'client_secret': 'known-write-only-content',
            'issuer': 'https://user:private-credential@example.invalid', 'unknown_mode': 'unsupported-type',
        }}}
        with patch.dict(plugin.manifest, {'deploymentPatch': {
            'client_id': 'identifier', 'client_secret': 'identifier', 'issuer': 'origin', 'unknown_mode': True,
        }}):
            view, editable, _ = deployment_changes._project(data, b'fixture', '0' * 64)
        self.assertFalse(editable)
        self.assertEqual(set(view['oauth_providers']['oidc']), {'client_id', 'client_secret', 'issuer', '__sspp_preserved__'})
        for value in view['oauth_providers']['oidc'].values():
            self.assertTrue(value.startswith('sspp:preserve:'))

    def test_approved_directory_targets_are_editable_in_place(self):
        self.data['ldap']['managed_targets'] = [
            {'host': 'alt.example.invalid', 'port': 636, 'read_hosts': ['alias.example.invalid']},
        ]
        self.save_source()
        change = self.export()
        targets = change['configuration']['ldap']['managed_targets']
        targets[0]['host'] = 'new-alt.example.invalid'
        _, _, merged = deployment_changes._merge(self.encode(change))
        self.assertEqual(merged['ldap']['managed_targets'][0]['host'], 'new-alt.example.invalid')
        targets.append({'host': 'another.example.invalid'})
        with self.assertRaises(DeploymentChangeError):
            deployment_changes.validate_deployment_patch(self.encode(change))

    def test_ldaps_authorities_and_ipv6_allowed_hosts_round_trip(self):
        self.data['ldap']['host'] = 'ldaps://directory.invalid:636'
        self.data['ldap']['ad']['tls']['local_private_key_file'] = ''
        self.data['app']['allowed_hosts'].append('[::1]')
        self.save_source()
        change = self.export()
        directory = change['configuration']['ldap']
        application = change['configuration']['app']
        self.assertEqual(directory['host'], 'ldaps://directory.invalid:636')
        self.assertEqual(application['allowed_hosts'], ['testserver', '[::1]'])

        directory.update(host='ldaps://directory-new.invalid:1636', port=1636)
        application['allowed_hosts'][1] = '[2001:db8::1]'
        self.write_patch(change)
        self.run_merge()
        merged = yaml.safe_load(self.output.read_text(encoding='utf-8'))
        self.assertEqual(merged['ldap']['host'], 'ldaps://directory-new.invalid:1636')
        self.assertEqual(merged['app']['allowed_hosts'], ['testserver', '[2001:db8::1]'])

    def test_sensitive_ldaps_authorities_are_preserved_and_cannot_be_injected(self):
        for host in (
            'ldaps://user:private-credential@directory.invalid:636',
            'ldaps://directory.invalid:636?private-token',
            'ldaps://directory.invalid:636#private-fragment',
            'ldaps://directory.invalid:636/private-path',
            'ldaps://[fe80::1%25private-zone]:636',
        ):
            with self.subTest(host=host):
                self.data['ldap']['host'] = host
                self.save_source()
                projected = self.export()['configuration']['ldap']['host']
                self.assertTrue(projected.startswith('sspp:preserve:'))

        self.data['ldap']['host'] = 'directory.invalid'
        self.save_source()
        change = self.export()
        change['configuration']['ldap']['host'] = 'ldaps://directory.invalid:636?private-token'
        with self.assertRaisesMessage(DeploymentChangeError, '公开字段的值无效'):
            deployment_changes.validate_deployment_patch(self.encode(change))

    def test_multiple_realms_are_distinct_without_revealing_untrusted_keys(self):
        self.data['realms'] = {
            'private-alpha-identifier': {'label': 'Branch A', 'directory_login': True, 'providers': ['wework'],
                                         'ldap': {'host': 'alpha.example.invalid', 'login_password': 'test-alpha-secret'}},
            'private-beta-identifier': {'label': 'Branch B', 'directory_login': False, 'providers': ['feishu'],
                                        'ldap': {'host': 'beta.example.invalid', 'login_password': 'test-beta-secret'}},
        }
        self.save_source()
        text = deployment_changes.build_deployment_patch()
        change = deployment_changes.load_deployment_patch(text)
        realms = change['configuration']['realms']
        self.assertEqual(realms['realm-1']['label'], 'Branch A')
        self.assertEqual(realms['realm-2']['label'], 'Branch B')
        self.assertTrue(realms['realm-1']['directory_login'])
        self.assertEqual(realms['realm-2']['providers'], ['feishu'])
        for hidden in ('private-alpha-identifier', 'private-beta-identifier', 'test-alpha-secret', 'test-beta-secret'):
            self.assertNotIn(hidden, text)
        realms['realm-2']['ldap']['host'] = 'next-beta.example.invalid'
        _, _, merged = deployment_changes._merge(self.encode(change))
        self.assertEqual(merged['realms']['private-alpha-identifier']['ldap']['host'], 'alpha.example.invalid')
        self.assertEqual(merged['realms']['private-beta-identifier']['ldap']['host'], 'next-beta.example.invalid')
        self.assertEqual(merged['realms']['private-beta-identifier']['ldap']['login_password'], 'test-beta-secret')

    def test_swapped_removed_and_new_markers_are_rejected(self):
        change = self.export()
        app = change['configuration']['app']
        directory = change['configuration']['ldap']
        app['secret_key'], directory['login_password'] = directory['login_password'], app['secret_key']
        with self.assertRaises(DeploymentChangeError):
            deployment_changes.validate_deployment_patch(self.encode(change))

        change = self.export()
        change['configuration']['ldap']['host'] = change['configuration']['ldap']['login_password']
        with self.assertRaises(DeploymentChangeError):
            deployment_changes.validate_deployment_patch(self.encode(change))

        change = self.export()
        del change['configuration']['__sspp_preserved__']
        with self.assertRaises(DeploymentChangeError):
            deployment_changes.validate_deployment_patch(self.encode(change))

        change = self.export()
        change['configuration']['unknown-injected-key'] = 'unknown-injected-value'
        with self.assertRaises(DeploymentChangeError) as rejected:
            deployment_changes.validate_deployment_patch(self.encode(change))
        self.assertNotIn('unknown-injected', str(rejected.exception))

    def test_changes_are_bound_to_exact_original_bytes_and_deployment_key(self):
        change = self.export()
        with override_settings(SECRET_KEY='different-deployment-key'):
            with self.assertRaisesMessage(DeploymentChangeError, '请重新载入当前部署'):
                deployment_changes.validate_deployment_patch(self.encode(change))
        self.source.write_bytes(self.source.read_bytes() + b'\n# changed baseline\n')
        with self.assertRaisesMessage(DeploymentChangeError, '请重新载入当前部署'):
            deployment_changes.validate_deployment_patch(self.encode(change))

    def test_rejects_unsafe_yaml_at_both_input_boundaries(self):
        for malformed in (
            'ldap: {}\nldap: {}\n', 'ldap: &alpha {}\nother: *alpha\n',
            '%YAML 1.1\n---\nldap: {}\n', '%TAG !prefix! tag:fixture.invalid,2020:\n---\nldap: {}\n',
            'ldap: !secret synthetic-confidential\n',
        ):
            with self.subTest(malformed=malformed):
                with self.assertRaises(DeploymentChangeError):
                    deployment_changes.load_deployment_patch(malformed)
                self.source.write_text(malformed, encoding='utf-8')
                with self.assertRaises(DeploymentChangeError) as rejected:
                    deployment_changes.build_deployment_patch()
                self.assertNotIn('synthetic-confidential', str(rejected.exception))
                if '&alpha' in malformed:
                    self.assertIn('锚点和别名不可用', str(rejected.exception))
                    self.assertIn('本地原文件', str(rejected.exception))

    def test_cli_writes_a_private_candidate_without_expanding_environment_references(self):
        self.data['ldap']['ad']['tls']['local_private_key_file'] = ''
        self.save_source()
        baseline = self.source.read_bytes()
        change = self.export()
        change['configuration']['ldap']['host'] = 'directory-new.invalid'
        change['configuration']['ldap']['port'] = 1636
        self.write_patch(change)
        with patch('socket.socket.connect', side_effect=AssertionError('Unexpected LDAP connection')):
            console = self.run_merge()
        self.assertIn('部署基线', console)
        merged = yaml.safe_load(self.output.read_text(encoding='utf-8'))
        self.assertEqual(merged['ldap']['host'], 'directory-new.invalid')
        self.assertEqual(merged['ldap']['port'], 1636)
        self.assertEqual(merged['ldap']['login_password'], '${FIXTURE_DIRECTORY_CREDENTIAL}')
        self.assertEqual(merged['app']['secret_key'], '${FIXTURE_DEPLOYMENT_SIGNING}')
        self.assertEqual(merged['extension-sensitive-name'], self.data['extension-sensitive-name'])
        self.assertEqual(self.source.read_bytes(), baseline)
        self.assertNotIn('fixture-expanded-directory-password', self.output.read_text(encoding='utf-8'))
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)

    def test_cli_adds_and_removes_declared_public_fields(self):
        self.data['app']['auto_redirect_in_mobile'] = True
        self.data['ldap']['ad']['tls']['local_private_key_file'] = ''
        self.data['security'].pop('oauth_code', None)
        self.save_source()
        original = self.source.read_bytes()
        change = self.export()
        edited = change['configuration']
        del edited['app']['auto_redirect_in_mobile']
        edited['security']['oauth_code'] = {'code_ttl': 1200}
        self.write_patch(change)
        self.run_merge()
        merged = yaml.safe_load(self.output.read_text(encoding='utf-8'))
        self.assertNotIn('auto_redirect_in_mobile', merged['app'])
        self.assertEqual(merged['security']['oauth_code'], {'code_ttl': 1200})
        self.assertEqual(merged['ldap']['login_password'], '${FIXTURE_DIRECTORY_CREDENTIAL}')
        self.assertEqual(self.source.read_bytes(), original)

    def test_only_explicit_public_extension_fields_enter_the_deployment_patch(self):
        extension = ConfigExtension('Fixture', fields=(
            ManagedField('timeout', 'Timeout', 'integer', min_value=1, deployment_editable=True),
            ManagedField('account', 'Account'),
            ManagedField('token', 'Token', secret=True, deployment_editable=True),
        ), credential_targets=('account',))
        self.data['extensions'] = {'fixture': {
            'timeout': 5, 'account': 'private-account-fixture', 'token': 'private-token-fixture',
        }}
        self.save_source()
        with patch('utils.config.extensions.module_extensions', return_value=(('fixture', extension),)):
            change = self.export()
            self.assertNotIn('private-account-fixture', self.encode(change))
            self.assertNotIn('private-token-fixture', self.encode(change))
            edited = change['configuration']['extensions']['fixture']
            self.assertEqual(edited['timeout'], 5)
            edited['timeout'] = 30
            deployment_changes.validate_deployment_patch(self.encode(change))
            edited['token'] = 'new-fixture-value'
            with self.assertRaises(DeploymentChangeError):
                deployment_changes.validate_deployment_patch(self.encode(change))

    def test_existing_patch_preserves_fields_added_to_the_public_projection(self):
        self.data['security']['oauth_code'] = {'code_ttl': 900}
        self.data['app'].update(extra_public='keep value', private_option='fixture-private')
        self.save_source()
        with patch.object(deployment_changes, '_deployment_rules', return_value=(deployment_changes._PUBLIC, {})):
            legacy = self.export()
        legacy['kind'] = 'sspp-deployment-changes-v1'
        legacy['configuration']['app']['title'] = 'Updated title'
        self.assertNotIn('extra_public', legacy['configuration']['app'])
        self.assertIn('__sspp_preserved__', legacy['configuration']['app'])
        new_rules = deployment_changes._copy_rules(deployment_changes._PUBLIC)
        new_rules['app']['extra_public'] = deployment_changes._display_name
        with patch.object(deployment_changes, '_deployment_rules', return_value=(new_rules, {})):
            _, _, merged = deployment_changes._merge(self.encode(legacy))
            current = self.export()
            del current['configuration']['app']['extra_public']
            _, _, removed = deployment_changes._merge(self.encode(current))
        self.assertEqual(merged['app']['title'], 'Updated title')
        self.assertEqual(merged['app']['extra_public'], 'keep value')
        self.assertEqual(merged['app']['private_option'], 'fixture-private')
        self.assertNotIn('extra_public', removed['app'])
        self.assertEqual(merged['security']['oauth_code'], {'code_ttl': 900})

    def test_cli_rejects_inconsistent_password_lengths_before_writing(self):
        self.data['ldap']['ad']['tls']['local_private_key_file'] = ''
        self.save_source()
        change = self.export()
        change['configuration']['password_policy'].update(min_length=30, max_length=8)
        self.write_patch(change)
        with self.assertRaisesMessage(CommandError, '候选配置未通过部署启动检查'):
            self.run_merge()
        self.assertFalse(self.output.exists())

    def test_office_scope_checks_match_for_draft_patch_and_candidate_file(self):
        from apps.password_manager.office_notifications import (
            OfficeMessageAdapter, OfficeMessageExtension, office_message_adapters,
        )
        from utils.config.config_manager import ConfigurationError
        from utils.config.managed import validate_overrides

        class Demo(OfficeMessageAdapter):
            message_extension = OfficeMessageExtension(
                label='Demo', capabilities=frozenset({'expiry'}), recipient_pattern=re.compile('staff'),
                credential_fields=(ManagedField('client', 'Client', deployment_editable=True),
                                   ManagedField('token', 'Token', secret=True)),
                scope_fields=('client',),
            )

            def deliver(self, recipient, message):
                raise AssertionError

        office_message_adapters.cache_clear()
        self.addCleanup(office_message_adapters.cache_clear)
        self.enterContext(patch('apps.password_manager.office_notifications.discover_provider_classes',
                                return_value=[('demo', Demo)]))
        self.data.setdefault('notifications', {}).setdefault('office', {})['demo'] = {
            'client': 'initial', 'token': 'offline-fixture',
        }
        self.save_source()
        with self.assertRaises(ConfigurationError):
            validate_overrides(self.data, {'notifications.office.demo.client': 'changed'}, os.environ)
        change = self.export()
        deployment_changes.validate_deployment_patch(self.encode(change))
        for client in ('changed', None):
            candidate = deepcopy(change)
            settings = candidate['configuration']['notifications']['office']['demo']
            if client is None:
                del settings['client']
            else:
                settings['client'] = client
            with self.assertRaisesMessage(DeploymentChangeError, '扩展凭据的使用目标已变化'):
                deployment_changes.validate_deployment_patch(self.encode(candidate))
            self.write_patch(candidate)
            with self.assertRaises(CommandError):
                self.run_merge()
            self.assertFalse(self.output.exists())

        office = self.data['notifications'].pop('office')
        self.data['realms'] = {
            realm: {'directory_login': True, 'providers': [], 'notifications': {'office': deepcopy(office)}}
            for realm in ('east', 'west')
        }
        self.save_source()
        change = self.export()
        deployment_changes.validate_deployment_patch(self.encode(change))
        west = change['configuration']['realms']['realm-2']
        west['notifications']['office']['demo']['client'] = 'changed'
        with self.assertRaisesMessage(DeploymentChangeError, '扩展凭据的使用目标已变化'):
            deployment_changes.validate_deployment_patch(self.encode(change))

    def test_patch_cannot_retarget_a_preserved_extension_credential(self):
        extension = ConfigExtension('Fixture', fields=(
            ManagedField('endpoint', 'Endpoint', default='first.invalid', deployment_editable=True),
            ManagedField('token', 'Token', secret=True),
        ), credential_targets=('endpoint',))
        self.data['extensions'] = {'fixture': {'token': '${FIXTURE_DIRECTORY_CREDENTIAL}'}}
        self.save_source()
        with patch('utils.config.extensions.module_extensions', return_value=(('fixture', extension),)):
            change = self.export()
            change['configuration']['extensions']['fixture']['endpoint'] = 'second.invalid'
            with self.assertRaisesMessage(DeploymentChangeError, '扩展凭据的使用目标已变化'):
                deployment_changes.validate_deployment_patch(self.encode(change))

    def test_cli_never_replaces_an_existing_file_and_has_no_output_on_failed_checks(self):
        self.data['ldap']['ad']['tls']['local_private_key_file'] = ''
        self.save_source()
        original = self.source.read_bytes()
        change = self.export()
        self.write_patch(change)
        with self.assertRaises(CommandError):
            self.run_merge(output=self.source)
        self.assertEqual(self.source.read_bytes(), original)

        with patch.object(deployment_changes, 'build_runtime_settings',
                          side_effect=ValueError('fixture-private-validation-details')):
            with self.assertRaises(CommandError) as failed:
                self.run_merge()
        self.assertNotIn('fixture-private-validation-details', str(failed.exception))
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.directory.glob('.sspp-candidate-*')), [])

    def test_host_cli_does_not_open_the_managed_database(self):
        database = self.directory / 'control.sqlite3'
        self.data['ldap']['ad']['tls']['local_private_key_file'] = ''
        self.data['control'].update(enabled=True, managed_config=True, database={
            'engine': 'sqlite', 'name': str(database),
        })
        self.save_source()
        with override_settings(SECRET_KEY=os.environ['FIXTURE_DEPLOYMENT_SIGNING']):
            change = self.export()
        self.write_patch(change)
        project = Path(__file__).resolve().parents[1]
        command = [
            sys.executable, '-B', str(project / 'manage.py'), 'merge_deployment_changes',
            '--changes', str(self.patch_file), '--output', str(self.output),
        ]
        env = {**os.environ, 'DJANGO_SETTINGS_MODULE': 'config.settings', 'APP_CONFIG_FILE': str(self.source),
               'SSPP_MANAGED_CONFIG': '1'}
        run = subprocess.run(command, cwd=project, env=env, capture_output=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stdout.decode(errors='replace') + run.stderr.decode(errors='replace'))
        self.assertTrue(self.output.is_file())
        self.assertFalse(database.exists())

    def test_concurrent_source_change_prevents_candidate_publication(self):
        self.write_patch(self.export())

        def change_source(*args):
            self.source.write_bytes(self.source.read_bytes() + b'\n# concurrent source edit\n')

        with patch.object(deployment_changes, 'build_runtime_settings', side_effect=change_source):
            with self.assertRaisesMessage(CommandError, '部署原件已变化'):
                self.run_merge()
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.directory.glob('.sspp-candidate-*')), [])
