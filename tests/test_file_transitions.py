from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase

from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.extensions import ConfigExtension
from utils.config.file_transitions import validate_file_transition
from utils.config.managed import ManagedField
from utils.config.yaml_input import MAX_NATIVE_YAML_BYTES, ConfigYamlError, load_yaml_mapping


class DeploymentYamlLoadingTests(SimpleTestCase):
    def load(self, source, environ):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'config.yaml'
            path.write_text(source, encoding='utf-8')
            config = ConfigManager()
            config.load_config(path, environ)
            return config

    def test_duplicate_deployment_keys_are_rejected_without_disclosing_values(self):
        for environ in ({}, {'SSPP_FILE_CONFIG': '1'}):
            with self.subTest(environ=environ), self.assertRaises(ConfigurationError) as error:
                self.load('control: {enabled: true}\nldap:\n  host: one\n  host: private-fixture-marker\n', environ)
            self.assertEqual(error.exception.field, 'configuration.yaml')
            self.assertIn('重复的映射键', str(error.exception))
            self.assertNotIn('private-fixture-marker', str(error.exception))

    def test_legacy_merge_and_overrides_are_compatible(self):
        source = '''
control: {enabled: true, file_config: true}
defaults: &defaults
  host: first.example
  port: 636
ldap:
  <<: *defaults
  host: other.example
'''
        legacy = self.load(source, {'SSPP_FILE_CONFIG': '0'})
        self.assertEqual(legacy.get('ldap.host'), 'other.example')
        self.assertEqual(legacy.get('ldap.port'), 636)
        self.assertEqual(legacy._yaml_source, '')
        with self.assertRaisesMessage(ConfigurationError, '锚点和别名不可用'):
            self.load(source, {})

    def test_native_startup_uses_editor_type_rules_and_retains_source(self):
        source = 'control: {enabled: true, file_config: true}\nexample: [false, 1, "2027-01-01", "${HOST}"]\n'
        config = self.load(source, {'HOST': 'fixture.example'})
        self.assertEqual(config._yaml_source, source)
        self.assertEqual(config.get('example'), [False, 1, '2027-01-01', 'fixture.example'])
        for extension in ('numbers: [1, .nan]\n', 'dates: 2027-01-01\n', 'map: {true: x}\n'):
            with self.subTest(extension=extension), self.assertRaises(ConfigurationError) as startup:
                self.load(source + extension, {})
            with self.assertRaises(ConfigYamlError) as editor:
                load_yaml_mapping(source + extension, max_bytes=MAX_NATIVE_YAML_BYTES)
            self.assertEqual(startup.exception.detail, str(editor.exception))


class FileTransitionTests(SimpleTestCase):
    def setUp(self):
        self.before = deepcopy(get_config().to_dict())

    def validate(self, after):
        validate_file_transition(yaml.safe_dump(self.before), yaml.safe_dump(after))

    def test_smtp_change_requires_a_new_effective_credential(self):
        self.before['notifications']['email'].update(
            host='old.example', host_user='sender', host_password='${SMTP_PASSWORD}',
        )
        after = deepcopy(self.before)
        after['notifications']['email'].update(host='new.example', host_password='fixture-old-credential')
        with patch.dict('os.environ', {'SMTP_PASSWORD': 'fixture-old-credential'}):
            with self.assertRaises(ConfigYamlError) as failure:
                self.validate(after)
            self.assertIn('notifications.email.host_password', str(failure.exception))
            self.assertNotIn('fixture-old-credential', str(failure.exception))
            after['notifications']['email']['host_password'] = 'fixture-genuinely-new-credential'
            self.validate(after)

    def test_default_values_and_unrelated_changes_do_not_require_rotation(self):
        self.before['ldap']['ad'].pop('authentication', None)
        self.before['ldap'].pop('port', None)
        self.before['notifications']['email'].update(host_password='fixture-mail-password')
        self.before['notifications']['email'].pop('port', None)
        after = deepcopy(self.before)
        after['ldap']['ad']['authentication'] = 'ntlm'
        after['ldap']['port'] = 636
        after['notifications']['email'].update(port=25, timeout=20)
        after['branding']['name'] = 'New title'
        self.validate(after)

    def test_directory_changes_follow_the_old_allowlist_and_require_rotation(self):
        self.before['ldap']['managed_targets'] = [{'host': 'approved.example', 'port': 636}]
        after = deepcopy(self.before)
        after['ldap']['host'] = 'approved.example'
        with self.assertRaisesMessage(ConfigYamlError, 'ldap.login_password'):
            self.validate(after)
        after['ldap']['login_password'] = 'fixture-new-directory-password'
        self.validate(after)
        after['ldap']['host'] = 'other.example'
        after['ldap']['managed_targets'].append({'host': 'other.example'})
        with self.assertRaisesMessage(ConfigYamlError, '请选择部署批准的主目录'):
            self.validate(after)
        del self.before['ldap']['managed_targets']
        self.validate(after)

    def test_oidc_client_secret_is_bound_to_issuer_and_ca(self):
        self.before['oauth_providers']['oidc'] = {
            'issuer': 'https://issuer.example', 'client_id': 'client', 'client_secret': 'fixture-oidc-credential',
            'ca_certs_file': 'private-ca.pem',
        }
        for field, value in (('issuer', 'https://other.example'), ('ca_certs_file', 'other-ca.pem')):
            with self.subTest(field=field):
                after = deepcopy(self.before)
                after['oauth_providers']['oidc'][field] = value
                with self.assertRaisesMessage(ConfigYamlError, 'oauth_providers.oidc.client_secret'):
                    self.validate(after)
                after['oauth_providers']['oidc']['client_secret'] = 'fixture-replacement'
                self.validate(after)

    def test_extensions_use_their_declared_targets(self):
        adapter = ConfigExtension('Fixture', fields=(
            ManagedField('server', 'Server', default='original.example'), ManagedField('key', 'Key', secret=True),
        ), credential_targets=('server',))
        self.before['extensions'] = {'fixture': {'key': 'fixture-extension-secret'}}
        after = deepcopy(self.before)
        with patch('utils.config.extensions.module_extensions', return_value=(('fixture', adapter),)):
            after['extensions']['fixture']['server'] = 'original.example'
            self.validate(after)
            after['extensions']['fixture']['server'] = 'other.example'
            with self.assertRaisesMessage(ConfigYamlError, 'extensions.fixture.key'):
                self.validate(after)
            after['extensions']['fixture']['key'] = 'fixture-rotated-extension-secret'
            self.validate(after)

    def test_existing_and_registered_references_stay_at_their_trusted_fields(self):
        self.before['ldap']['read_hosts'] = ['${PRIVATE_DIRECTORY_REPLICA}', 'direct.example']
        after = deepcopy(self.before)
        after['ldap']['read_hosts'].reverse()
        after['auth']['providers'] = ['wework', 'oidc']
        after['oauth_providers']['oidc'] = {
            'issuer': '${OIDC_ISSUER}', 'client_id': '${OIDC_CLIENT_ID}',
            'client_secret': '${OIDC_CLIENT_SECRET}', 'ca_certs_file': '${OIDC_CA_CERTS_FILE:}',
        }
        with patch.dict('os.environ', {'PRIVATE_DIRECTORY_REPLICA': 'read-only.example'}):
            # Replica order belongs to the credential target, so rotate when reordering.
            after['ldap']['login_password'] = 'fixture-directory-password-for-new-order'
            self.validate(after)
            for expression in ('${PRIVATE_DIRECTORY_REPLICA}', '${DJANGO_SECRET_KEY}prefix', '${SMTP_PASSWORD}'):
                with self.subTest(expression=expression):
                    after['branding']['name'] = expression
                    with self.assertRaisesMessage(ConfigYamlError, '其他引用请在部署端维护') as failure:
                        self.validate(after)
                    self.assertNotIn(expression, str(failure.exception))

    def test_moving_a_credential_between_realm_paths_does_not_retarget_it(self):
        after = deepcopy(self.before)
        after['realms'] = {'staff': {
            'ldap': deepcopy(after['ldap']), 'oauth_providers': deepcopy(after['oauth_providers']),
        }}
        self.validate(after)
        after['realms']['staff']['ldap']['host'] = 'other.example'
        with self.assertRaisesMessage(ConfigYamlError, 'realms.staff.ldap.login_password'):
            self.validate(after)
