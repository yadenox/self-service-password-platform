import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase

from utils import mfa_otp, plugins
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.file_transitions import validate_file_transition
from utils.config.yaml_input import ConfigYamlError


_FIXTURE_PROVIDER = """
from utils.mfa_otp import BaseOTPProvider
from utils.config.config_manager import ConfigurationError


class FixtureOTP(BaseOTPProvider):
    provider_type = 'partner'

    @staticmethod
    def validate_config(section):
        if section.pop('malformed', False):
            raise ConfigurationError('untrusted-error-path', 'fixture-configuration-secret')
        return section

    @staticmethod
    def verify_otp(settings, *, realm, username, otp, has_realms):
        if settings.get('raise'):
            raise RuntimeError('fixture-transport-secret')
        if settings.get('non_boolean'):
            return 'true'
        return settings.get('result', False) if (realm, username, otp, has_realms) == (
            'staff', 'fixture-user', '123456', True,
        ) else False
"""


class ExternalOTPProviderTests(SimpleTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(plugins, 'ROOT', self.path))
        mfa_otp._registry.cache_clear()
        self.addCleanup(mfa_otp._registry.cache_clear)

    def plugin(self, name, implementation, capabilities=('otp',), *, secret=False, pattern_properties=False):
        directory = self.path / 'mfa' / name
        directory.mkdir(parents=True)
        (directory / 'manifest.json').write_text(json.dumps({
            'id': name, 'kind': 'mfa', 'apiVersion': 1, 'version': '1.0.0', 'capabilities': capabilities,
        }), encoding='utf-8')
        data_schema = {
            'type': 'object', 'additionalProperties': False,
            'properties': {field: {'type': 'boolean'} for field in ('malformed', 'raise', 'result', 'non_boolean')},
        }
        if secret:
            data_schema['properties']['credential'] = {'type': 'string', 'writeOnly': True}
        if pattern_properties:
            data_schema['patternProperties'] = {'^[a-z]+$': {'type': 'string'}}
        for part in reversed(('mfa', 'radius', 'providers', name)):
            data_schema = {'type': 'object', 'properties': {part: data_schema}}
        (directory / 'schema.json').write_text(json.dumps({'dataSchema': data_schema}), encoding='utf-8')
        (directory / 'provider.py').write_text(implementation, encoding='utf-8')

    def config(self, **section):
        config = ConfigManager()
        config._config = {'mfa': {'radius': section}, 'realms': {'staff': {}}}
        return config

    def verify(self, config, *, username='fixture-user'):
        return mfa_otp.verify_external_otp(config, 'staff', username, '123456')

    def test_disabled_factor_does_not_load_a_provider(self):
        with patch.object(mfa_otp, 'provider_classes', side_effect=AssertionError):
            config = self.config(enabled=False, provider='unavailable')
            mfa_otp.validate_external_otp_config(config)
            self.assertFalse(self.verify(config))
            self.assertEqual(mfa_otp.otp_provider_statuses(initialize=False), ())

    def test_selected_provider_receives_only_its_own_settings_and_bound_identity(self):
        self.plugin('partner', _FIXTURE_PROVIDER)
        config = self.config(enabled=True, provider='partner', secret='legacy-credential',
                             providers={'partner': {'result': True}})
        config._config['app'] = {'secret_key': 'unrelated-credential'}
        mfa_otp.validate_external_otp_config(config)
        self.assertTrue(self.verify(config))
        self.assertFalse(self.verify(config, username='another-fixture-user'))
        self.assertEqual(mfa_otp.otp_provider_statuses(), (
            {'id': 'partner', 'status': 'available', 'reason': ''},
        ))

    def test_default_provider_id_is_reserved_and_unavailable_selection_never_falls_back(self):
        self.plugin('radius', _FIXTURE_PROVIDER.replace(
            "provider_type = 'partner'", "provider_type = 'radius'",
        ))
        self.assertEqual(mfa_otp.otp_provider_statuses(), (
            {'id': 'radius', 'status': 'rejected', 'reason': 'provider-interface'},
        ))
        for selection in ({}, {'provider': 'missing'}):
            with self.subTest(selection=selection), self.assertRaises(ConfigurationError) as missing:
                self.verify(self.config(enabled=True, **selection))
            self.assertEqual(missing.exception.field, 'mfa.radius.provider')

    def test_unsafe_provider_result_and_exceptions_fail_closed_without_exposing_details(self):
        self.plugin('partner', _FIXTURE_PROVIDER)
        for options in ({'non_boolean': True}, {'raise': True}):
            with self.subTest(options=options), self.assertRaises(RuntimeError) as failure:
                self.verify(self.config(enabled=True, provider='partner', providers={'partner': options}))
            self.assertNotIn('fixture-transport-secret', str(failure.exception))
        config = self.config(enabled=True, provider='partner', providers={'partner': {'malformed': True}})
        with self.assertRaises(ConfigurationError) as failure:
            mfa_otp.validate_external_otp_config(config)
        self.assertEqual(failure.exception.field, 'mfa.radius.providers.partner')
        self.assertNotIn('fixture-configuration-secret', str(failure.exception))
        self.assertTrue(config.get('mfa.radius.providers.partner.malformed'))

    def test_registry_reports_only_safe_rejections_for_bad_plugins(self):
        self.plugin('wrong-capability', _FIXTURE_PROVIDER.replace("'partner'", "'wrong-capability'"), ('enrollment',))
        self.plugin('async-validator', _FIXTURE_PROVIDER.replace("'partner'", "'async-validator'").replace(
            'def validate_config(section):', 'async def validate_config(section):',
        ))
        self.plugin('bad-import', "raise RuntimeError('fixture-loader-secret')")
        self.plugin('secret-option', _FIXTURE_PROVIDER.replace("'partner'", "'secret-option'"), secret=True)
        self.plugin('open-options', _FIXTURE_PROVIDER.replace("'partner'", "'open-options'"), pattern_properties=True)
        rows = {item['id']: item for item in mfa_otp.otp_provider_statuses()}
        self.assertEqual(rows['wrong-capability']['reason'], 'provider-interface')
        self.assertEqual(rows['async-validator']['reason'], 'provider-interface')
        self.assertEqual(rows['bad-import']['reason'], 'provider-import')
        self.assertEqual(rows['secret-option']['reason'], 'provider-interface')
        self.assertEqual(rows['open-options']['reason'], 'provider-interface')
        self.assertNotIn('fixture-loader-secret', repr(rows))
        with self.assertRaises(ConfigurationError):
            self.verify(self.config(enabled=True, provider='async-validator'))

    def test_undeclared_provider_options_and_console_changes_are_rejected(self):
        self.plugin('partner', _FIXTURE_PROVIDER)
        config = self.config(enabled=True, provider='partner', providers={'partner': {'secret': 'fixture-secret'}})
        with self.assertRaises(ConfigurationError) as failure:
            mfa_otp.validate_external_otp_config(config)
        self.assertNotIn('fixture-secret', str(failure.exception))

        legacy_yaml = 'mfa:\n  radius:\n    enabled: true\n'
        validate_file_transition(legacy_yaml, legacy_yaml + '    provider: radius\n')
        for restoring in (False, True):
            for candidate in (
                legacy_yaml + '    provider: partner\n',
                legacy_yaml + '    providers: {partner: {result: true}}\n',
            ):
                with self.subTest(restoring=restoring), self.assertRaises(ConfigYamlError):
                    validate_file_transition(legacy_yaml, candidate, restoring=restoring)
