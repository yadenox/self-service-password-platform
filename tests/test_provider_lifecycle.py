import os
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.control import config_store
from apps.control.config_lifecycle import preflight
from apps.control.permissions import bootstrap_roles, grant_role
from apps.password_manager.apps import validate_ldap_startup
from apps.password_manager.recovery_otp import send_otp
from tests.test_directory_extensions import FixtureDirectory
from tests.test_oauth_extensions import PROVIDER
from tests.test_sms_extensions import FixtureSMSProvider
from utils.config import get_config, managed_runtime
from utils.config.config_manager import ConfigManager
from utils.config.django_runtime import build_runtime_settings
from utils.config.managed import describe_managed_fields
from utils.ldap import adapters as directory_package
from utils.ldap.factory import LDAPFactory
from utils.oauth import factory as oauth_factory, providers as oauth_package
from utils.sms import factory as sms_factory, providers as sms_package


@contextmanager
def installed_provider(package, module, source, registry, discover):
    with TemporaryDirectory() as directory, patch.dict(registry):
        (Path(directory) / f'{module}.py').write_text(source, encoding='utf-8')
        with patch.object(package, '__path__', [*package.__path__, directory]):
            try:
                discover()
                yield
            finally:
                sys.modules.pop(f'{package.__name__}.{module}', None)


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True, PUBLIC_ORIGIN='http://testserver')
class ProviderLifecycleTests(TestCase):
    def setUp(self):
        current = get_config()
        self.baseline = ConfigManager()
        self.baseline._config = deepcopy(current.to_dict())
        self.baseline._config['auth'].update(provider='', providers=[], directory_login=True)
        self.baseline._config['control'].update(
            enabled=True, database={'engine': 'sqlite', 'name': 'fixture-provider-lifecycle.sqlite3'},
        )
        self.enterContext(patch.object(current, '_config', deepcopy(self.baseline.to_dict())))
        self.enterContext(patch.multiple(
            managed_runtime, _yaml_config=None, _yaml_settings=None, _initialized=False, _running_version=None,
        ))
        self.enterContext(patch('utils.password_validator._password_validator', None))
        self.enterContext(patch.dict(os.environ, {'APP_ENV': 'dev'}, clear=True))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected network request')))
        self.enterContext(patch.object(sms_factory.SMSFactory, '_current_provider', None))
        cache.clear()
        self.addCleanup(cache.clear)
        bootstrap_roles()
        self.actor = get_user_model().objects.create_user(username='provider-lifecycle-operator')
        grant_role(self.actor, 'system')

    def load_deployment(self):
        self.baseline.validate()
        derived = build_runtime_settings(self.baseline, os.environ)
        managed_runtime.capture_yaml_baseline(self.baseline, derived)
        get_config()._config = deepcopy(self.baseline.to_dict())
        managed_runtime._initialized = False
        managed_runtime._running_version = None
        managed_runtime.activate_managed_config()

    def publish(self, changes, *, remove=()):
        version = config_store.get_published_version()
        draft = config_store.save_draft(self.actor, changes, expected_version=version, remove=remove)['draft']
        return config_store.publish(self.actor, expected_version=version, draft_token=draft['token'])

    def test_oauth_is_enabled_by_publication_and_stops_after_retirement(self):
        registry = oauth_factory.OAuthFactory._providers
        name = 'fifth'
        credentials = f'oauth_providers.{name}.secret'
        self.baseline._config['oauth_providers'].pop(name, None)
        source = PROVIDER.replace('read_only=True', 'read_only=False')
        with installed_provider(oauth_package, f'{name}_provider', source, registry,
                                oauth_factory._register_builtin_providers):
            self.load_deployment()
            changes = {'auth.providers': [name], credentials: 'fixture-oauth-managed',
                       f'oauth_providers.{name}.app_id': 'app-staff', f'oauth_providers.{name}.tenant': 'tenant-staff'}
            active = self.publish(changes)
            self.assertEqual(get_config().enabled_providers(), [])
            self.load_deployment()
            self.assertEqual(managed_runtime.get_managed_runtime_version(), active)
            response = self.client.get(reverse('auth'), {'provider': name})
            self.assertEqual(response.status_code, 200)
            self.assertIn('client_id=app-staff', response.context['oauth_config']['authorization_url'])
            self.assertNotContains(response, changes[credentials])
            self.assertTrue(preflight(expected_version=active)['ok'])

            with patch.dict(registry):
                registry.pop(name)
                report = preflight(expected_version=active)
                self.assertFalse(report['ok'])
                self.assertNotIn(changes[credentials], repr(report))

            disabled = self.publish({}, remove=tuple(changes))
            self.load_deployment()
            self.assertEqual(get_config().enabled_providers(), [])
            self.assertEqual(self.client.get(reverse('auth'), {'provider': name}).status_code, 302)

        self.assertNotIn(name, self.baseline._config['oauth_providers'])
        self.load_deployment()
        self.assertTrue(preflight(expected_version=disabled)['ok'])
        self.assertNotIn(name, oauth_factory.OAuthFactory.login_providers())

    def test_discovered_sms_uses_published_credential_and_stops_after_retirement(self):
        name = FixtureSMSProvider.provider_type
        credentials = f'sms.{name}.token'
        self.baseline._config['sms'].pop(name, None)
        self.baseline._config['recovery']['directory']['sms_attribute'] = 'mobile'
        source = (
            'from tests.test_sms_extensions import FixtureSMSProvider\n'
            'class Adapter(FixtureSMSProvider):\n'
            '    from dataclasses import replace\n'
            '    from utils.config.managed import ManagedField\n'
            '    base = FixtureSMSProvider.config_extension\n'
            '    config_extension = replace(base, fields=base.fields + (ManagedField("gateway", "Gateway"),))\n'
        )
        delivered = self.enterContext(patch.object(FixtureSMSProvider, 'verification', Mock(return_value=(True, 'fixture'))))
        with installed_provider(sms_package, f'{name}_provider', source, sms_factory.SMSFactory._providers,
                                sms_factory._register_builtin_providers):
            self.load_deployment()
            changes = {
                'sms.provider': name, credentials: 'fixture-sms-managed', f'sms.{name}.gateway': 'https://sms.example.invalid',
                f'sms.{name}.otp_template': 'fixture-otp', 'recovery.reset': ['sms'],
            }
            self.publish(changes)
            self.load_deployment()
            self.assertTrue(send_otp('sms', '13800138001', '234567'))
            delivered.assert_called_once_with('13800138001', '234567', changes[credentials])

            disabled = self.publish({}, remove=tuple(changes))
            self.load_deployment()
            self.assertFalse(send_otp('sms', '13800138001', '234567'))
            delivered.assert_called_once()

        self.assertNotIn(name, self.baseline._config['sms'])
        self.load_deployment()
        self.assertTrue(preflight(expected_version=disabled)['ok'])
        self.assertNotIn(name, sms_factory.SMSFactory.list_providers())

    def test_directory_checks_published_approved_target_then_returns_to_deployed_adapter(self):
        original = deepcopy(self.baseline._config['ldap'])
        primary, alternate = 'directory-primary.invalid', 'directory-alternate.invalid'
        self.baseline._config['ldap'].update(type='fixture', host=primary, managed_targets=[{'host': alternate}])
        self.baseline._config['ldap']['security'].update(
            validate_permissions_on_startup=True, validation_mode='strict',
        )
        source = 'from tests.test_directory_extensions import FixtureDirectory\nclass Adapter(FixtureDirectory):\n    pass\n'
        with installed_provider(directory_package, 'fixture_adapter', source, LDAPFactory._adapters,
                                LDAPFactory.discover_adapters):
            self.load_deployment()
            rows = {row['path']: row for row in describe_managed_fields(self.baseline)}
            self.assertFalse(rows['ldap.type']['read_only'])
            self.assertIn('fixture', dict(rows['ldap.type']['choices']))
            self.assertFalse(rows['ldap.host']['read_only'])
            active = self.publish({'ldap.host': alternate, 'ldap.login_password': 'fixture-directory-rotation'})
            self.load_deployment()
            with self.settings(LDAP_STARTUP_CHECK_MODES={'default': 'strict'}), \
                    patch.object(FixtureDirectory, 'validations', []) as validated:
                validate_ldap_startup()
                self.assertEqual(validated, [alternate])
            self.assertEqual(managed_runtime.get_yaml_baseline().get('ldap.host'), primary)
            restored = config_store.rollback(self.actor, 0, expected_version=active)
            self.load_deployment()
            self.assertEqual(get_config().get('ldap.host'), primary)

        self.baseline._config['ldap'] = original
        self.load_deployment()
        self.assertTrue(preflight(expected_version=restored)['ok'])
        self.assertEqual(get_config().get('ldap.type'), original['type'])
        self.assertIsNone(LDAPFactory.adapter_type('fixture'))
