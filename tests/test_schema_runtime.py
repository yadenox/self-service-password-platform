from copy import deepcopy
from unittest.mock import patch

from django.test import SimpleTestCase

from tests.settings import config as offline_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings


OFFLINE_CONFIG = deepcopy(offline_config.to_dict())


class ConfigurationSchemaRuntimeTests(SimpleTestCase):
    def setUp(self):
        self.config = ConfigManager()
        self.config._config = deepcopy(OFFLINE_CONFIG)
        self.control = self.config._config['control']
        self.control.pop('file_config', None)

    def runtime(self, **environment):
        return build_runtime_settings(self.config, {'APP_ENV': 'dev', **environment})

    def test_runtime_preserves_legacy_values_and_defaults(self):
        self.config._config['app']['trust_proxy_headers'] = 'TrUe'
        secret = 'offline-test-key-with-literal-${TOKEN}-marker'
        self.config._config['app']['secret_key'] = secret
        self.config._config['cache']['backend'] = 'MeMoRy'
        self.config._config['auth'].pop('session_timeout', None)
        self.config._config['ldap']['ad']['channel_binding'] = 'AuTo'
        self.assertEqual(self.config.enabled_providers(), ['wework'])
        result = self.runtime()
        self.assertTrue(result['TRUST_PROXY_HEADERS'])
        self.assertGreater(result['SESSION_COOKIE_AGE'], 0)
        self.assertEqual(result['SECRET_KEY'], secret)

    def test_runtime_ignores_inactive_module_fields(self):
        self.config._config['sms'].update(enabled=False, code={'length': 'unused-legacy-value'})
        self.config._config['mfa']['email'] = {'enabled': False, 'code': {'length': 'unused-legacy-value'}}
        self.control.update(enabled=False, database={'port': 'unused-legacy-value'})
        self.assertFalse(self.runtime()['CONTROL_ENABLED'])

    def test_invalid_active_value_reports_the_field_without_its_value(self):
        self.config._config['auth']['session_timeout'] = 'private-value'
        with self.assertRaises(ConfigurationError) as raised:
            self.runtime()
        self.assertEqual(raised.exception.field, 'auth.session_timeout')
        self.assertNotIn('private-value', str(raised.exception))

    def test_runtime_checks_resolved_structures_before_using_them(self):
        self.config._config['auth']['providers'] = 'private-value'
        with self.assertRaises(ConfigurationError) as raised:
            self.runtime()
        self.assertEqual(raised.exception.field, 'auth.providers')
        self.assertNotIn('private-value', str(raised.exception))

    def test_config_center_mode_and_write_authorization(self):
        self.control.update(enabled=True, managed_config=True, database={'engine': 'sqlite', 'name': 'fixture.sqlite3'})
        cases = (
            ({}, {}, (False, False, True)),
            ({'managed_config': False}, {}, (False, False, False)),
            ({'file_config': True}, {}, (True, False, False)),
            ({'file_config': True}, {'SSPP_MANAGED_CONFIG': '1'}, (False, False, True)),
            ({'file_config': True}, {'SSPP_MANAGED_CONFIG': '0'}, (True, False, False)),
            ({'file_config': True}, {'SSPP_FILE_CONFIG': '0'}, (False, False, True)),
            ({}, {'SSPP_FILE_CONFIG': '1', 'SSPP_MANAGED_CONFIG': '1'}, (True, True, False)),
            ({}, {'SSPP_FILE_CONFIG': '1', 'SSPP_MANAGED_CONFIG': 'ignored'}, (True, True, False)),
            ({'enabled': False, 'file_config': True}, {'SSPP_FILE_CONFIG': '1'}, (False, False, False)),
        )
        names = ('SSPP_FILE_CONFIG', 'SSPP_FILE_CONFIG_WRITE', 'SSPP_MANAGED_CONFIG')
        for control, environment, expected in cases:
            with self.subTest(control=control, environment=environment), patch.dict(self.control, control):
                effective = self.runtime(**environment)
                self.assertEqual(tuple(effective.get(name) for name in names), expected)

    def test_configured_mode_requires_a_boolean_and_preserves_environment_validation(self):
        with patch.dict(self.control, file_config='true'), self.assertRaises(ConfigurationError) as raised:
            self.runtime()
        self.assertEqual(raised.exception.field, 'control.file_config')
        for name in ('SSPP_FILE_CONFIG', 'SSPP_MANAGED_CONFIG'):
            with self.subTest(name=name), self.assertRaises(ConfigurationError) as raised:
                self.runtime(**{name: 'yes'})
            self.assertEqual(raised.exception.field, name)
