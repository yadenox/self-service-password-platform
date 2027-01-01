import json
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase
from jsonschema import Draft7Validator

from utils import mfa_otp, plugins
from utils.config.config_manager import ConfigManager, ConfigurationError, _replace_env_vars


class BundledRadiusPluginTests(SimpleTestCase):
    def setUp(self):
        self.plugin = next(item for item in plugins.discover('mfa') if item.id == 'radius')
        self.schema = json.loads((self.plugin.path / 'schema.json').read_text(encoding='utf-8'))['dataSchema']
        mfa_otp._registry.cache_clear()
        self.addCleanup(mfa_otp._registry.cache_clear)

    def config(self, **options):
        config = ConfigManager()
        config._config = {'mfa': {'radius': {'enabled': True, 'host': '127.0.0.1', 'secret': 'x' * 32, **options}}}
        return config

    def test_resources_include_both_locales_with_labels_for_all_radius_fields(self):
        self.assertEqual(self.plugin.capabilities, ('otp',))
        self.assertTrue((self.plugin.path / '__init__.py').is_file())
        self.assertTrue((self.plugin.path / 'README.md').is_file())
        fields = self.schema['properties']['mfa']['properties']['radius']['properties']
        expected_keys = {'module.mfa.radius'} | {f'field.mfa.radius.{field}.label' for field in fields}
        for locale in ('en', 'zh-hans'):
            with self.subTest(locale=locale):
                path = self.plugin.path / 'locales' / f'{locale}.json'
                messages = json.loads(path.read_text(encoding='utf-8'))
                self.assertEqual(set(messages), expected_keys)
                self.assertTrue(all(isinstance(value, str) and value.strip() for value in messages.values()))

    def test_configuration_example_uses_deployment_placeholders_and_the_default_provider(self):
        path = self.plugin.path / 'config.yaml.example'
        example = yaml.safe_load(path.read_text(encoding='utf-8'))
        Draft7Validator(self.schema).validate(example)
        radius = example['mfa']['radius']
        self.assertIs(radius['enabled'], False)
        self.assertEqual(radius['host'], '${SSPP_RADIUS_HOST}')
        self.assertEqual(radius['secret'], '${SSPP_RADIUS_SECRET}')

        radius['enabled'] = True
        config = ConfigManager()
        config._config = _replace_env_vars(example, {
            'SSPP_RADIUS_HOST': '127.0.0.1',
            'SSPP_RADIUS_SECRET': 'x' * 32,
        })
        mfa_otp.validate_external_otp_config(config)

    def test_enabled_radius_options_are_checked_against_the_packaged_schema(self):
        mfa_otp.validate_external_otp_config(self.config(port=1813, provider='radius'))
        fields = self.schema['properties']['mfa']['properties']['radius']['properties']
        fields['port']['maximum'] = 1812
        mfa_otp._registry.cache_clear()
        with patch.object(mfa_otp, '_read_json', return_value={'id': 'mfa.radius', 'dataSchema': self.schema}):
            with self.assertRaises(ConfigurationError) as failure:
                mfa_otp.validate_external_otp_config(self.config(port=1813))
        self.assertEqual(failure.exception.field, 'mfa.radius')
        self.assertNotIn('x' * 32, str(failure.exception))

    def test_unusable_packaged_schema_is_rejected_without_schema_details(self):
        fields = self.schema['properties']['mfa']['properties']['radius']['properties']
        fields['secret']['writeOnly'] = False
        with patch.object(mfa_otp, '_read_json', return_value={'id': 'mfa.radius', 'dataSchema': self.schema}):
            self.assertIn({'id': 'radius', 'status': 'rejected', 'reason': 'provider-interface'},
                          mfa_otp.otp_provider_statuses())
            with self.assertRaises(ConfigurationError) as failure:
                mfa_otp.validate_external_otp_config(self.config())
        self.assertEqual(failure.exception.field, 'mfa.radius.provider')
        self.assertNotIn('writeOnly', str(failure.exception))

    def test_legacy_field_diagnostics_and_disabled_options_remain_compatible(self):
        mfa_otp.validate_external_otp_config(self.config(enabled=False, host=None, secret=None))
        for field, value in (
            ('host', 'fixture.invalid'), ('port', 1812.0), ('secret', 'secret-canary-value'),
            ('nas_identifier', 'nas with spaces'), ('timeout_seconds', 6),
        ):
            with self.subTest(field=field), self.assertRaises(ConfigurationError) as failure:
                mfa_otp.validate_external_otp_config(self.config(**{field: value}))
            self.assertEqual(failure.exception.field, f'mfa.radius.{field}')
            self.assertNotIn('secret-canary-value', str(failure.exception))
