from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json
from time import time
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase
from django.utils import timezone

from apps.password_manager.expiry_sms import (
    get_expiry_sms_recipient, has_expiry_sms_test_template, send_expiry_sms, validate_expiry_sms,
)
from apps.password_manager.recovery_otp import send_otp
from apps.password_manager.views import send_sms_code
from apps.setup.wizard import WizardError, _fill_recovery, deployment_environ
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.extensions import ConfigExtension
from utils.config.managed import ManagedField, describe_managed_fields, validate_overrides
from utils.config.sms_provider_contracts import sms_provider_extension
from utils.sms.base_provider import BaseSMSProvider
from utils.sms.errors import SMSException
from utils.sms.factory import SMSFactory


_NAME = 'fixture_sms'
_LEGACY_NAME = 'legacy_fixture_sms'
_SECTION = f'sms.{_NAME}'
_PHONE = '13800138000'
_IDENTITY = {'username': 'fixture', 'stable_id': 'fixture-entry', 'dn': 'uid=fixture,dc=example,dc=invalid'}


def _validate(config, path, *, capability=None):
    for field in ('gateway', 'token'):
        if not config.get(f'{path}.{field}'):
            raise ConfigurationError(f'{path}.{field}', '配置测试短信服务')


class FixtureSMSProvider(BaseSMSProvider):
    provider_name = 'Fixture SMS'
    provider_type = _NAME
    config_extension = ConfigExtension(
        'Fixture SMS',
        fields=(ManagedField('token', 'Token', secret=True), ManagedField('otp_template', 'OTP template')),
        credential_targets=('gateway',),
        validate=_validate,
        capabilities=frozenset({'verification', 'recovery', 'expiry'}),
        verification_template_field='otp_template',
    )
    verification = Mock(return_value=(True, 'fixture-verification'))
    expiry = Mock(return_value='sent')

    def __init__(self, *, require_verification_template=True):
        super().__init__()
        if require_verification_template and not self.config.get(f'{_SECTION}.otp_template'):
            raise ValueError('OTP template required')

    def send_verification_code(self, mobile, code, template_params=None):
        return self.verification(mobile, code, self.config.get(f'{_SECTION}.token'))

    def send_expiry_notice(self, mobile, *, template_id, expires_at):
        return self.expiry(mobile, template_id, expires_at, self.config.get(f'{_SECTION}.token'))

    def query_send_status(self, message_id):
        return True, 'accepted'


class LegacyFixtureSMSProvider(BaseSMSProvider):
    provider_name = 'Legacy fixture SMS'
    provider_type = _LEGACY_NAME
    verification = Mock(return_value=(True, 'legacy-verification'))

    def send_verification_code(self, mobile, code, template_params=None):
        return self.verification(mobile, code)

    def query_send_status(self, message_id):
        return True, 'accepted'


class SMSExtensionTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch.dict(SMSFactory._providers))
        self.enterContext(patch.object(SMSFactory, '_current_provider', None))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected network operation')))
        SMSFactory.register_provider(_NAME, FixtureSMSProvider)
        SMSFactory.register_provider(_LEGACY_NAME, LegacyFixtureSMSProvider)
        FixtureSMSProvider.verification.reset_mock()
        FixtureSMSProvider.expiry.reset_mock()
        LegacyFixtureSMSProvider.verification.reset_mock()
        self.config = ConfigManager()
        self.config._config = deepcopy(get_config().to_dict())
        self.config._config['sms'][_NAME] = {'gateway': 'https://sms.example.invalid', 'token': 'deployment-token'}

    def _send_legacy_otp(self):
        request = RequestFactory().post('/api/sms/send')
        with patch('apps.password_manager.views._get_sms_authorization',
                   return_value=(_IDENTITY['username'], _IDENTITY['stable_id'], 'fixture-auth', time() + 300)), \
                patch('apps.password_manager.views.SessionManager.verify_sms_verification', return_value=False), \
                patch('apps.password_manager.views.SessionManager.get_oauth_user_info', return_value={}), \
                patch('apps.password_manager.views.MobileResolver.resolve_mobile', return_value=_PHONE):
            return json.loads(send_sms_code(request).content)

    def test_deployment_editor_uses_registered_sms_providers(self):
        from apps.control.deployment_changes import _project

        data = deepcopy(self.config.to_dict())
        data['sms']['provider'] = _NAME
        projected, editable, _ = _project(data, b'test', '0' * 64)
        self.assertEqual(projected['sms']['provider'], _NAME)
        rule = editable[('sms', 'provider')][1]
        self.assertTrue(rule(_NAME))
        self.assertFalse(rule('absent_fixture'))
        self.assertFalse(rule(_LEGACY_NAME))
        self.assertNotIn(('sms', _NAME, 'token'), editable)

    def test_configuration_center_discovers_provider_and_keeps_network_target_in_deployment(self):
        changes = {'sms.provider': _NAME, f'{_SECTION}.token': 'fixture-replacement-token'}
        effective, _ = validate_overrides(self.config, changes, {'APP_ENV': 'dev'})
        self.assertEqual(effective.get(f'{_SECTION}.token'), 'fixture-replacement-token')
        rows = {item['path']: item for item in describe_managed_fields(self.config, changes)}
        self.assertTrue(rows[f'{_SECTION}.token']['yaml_first'])
        self.assertIsNone(rows[f'{_SECTION}.token']['value'])
        self.assertTrue(rows[f'{_SECTION}.token']['configured'])
        self.assertNotIn('fixture-replacement-token', repr(rows))
        with self.assertRaises(ConfigurationError):
            validate_overrides(self.config, {f'{_SECTION}.gateway': 'https://wrong.example.invalid'}, {'APP_ENV': 'dev'})
        with self.assertRaises(ConfigurationError):
            validate_overrides(self.config, {'sms.provider': 'mock'}, {'APP_ENV': 'dev'})

    def test_declared_provider_delivers_independent_recovery_and_legacy_otp(self):
        self.config._config['sms'].update(provider=_NAME, enabled=True)
        self.config._config['sms'][_NAME]['otp_template'] = 'otp-template'
        self.config._config['recovery'] = {'reset': ['sms'], 'directory': {'sms_attribute': 'mobile'}}
        build_runtime_settings(self.config, {'APP_ENV': 'dev'})
        with patch.object(get_config(), '_config', self.config.to_dict()):
            self.assertTrue(send_otp('sms', _PHONE, '123456'))
            self.assertTrue(self._send_legacy_otp()['success'])
        self.assertEqual(FixtureSMSProvider.verification.call_count, 2)
        self.assertEqual(FixtureSMSProvider.verification.call_args_list[0].args, (_PHONE, '123456', 'deployment-token'))

    def test_undeclared_legacy_provider_can_send_otp_only_in_development(self):
        self.config._config['sms'].update(provider=_LEGACY_NAME, enabled=True)
        runtime = build_runtime_settings(self.config, {'APP_ENV': 'dev'})
        self.assertTrue(runtime['SMS_LEGACY_DEV_PROVIDERS'])
        with patch.object(get_config(), '_config', self.config.to_dict()):
            with self.settings(SMS_LEGACY_DEV_PROVIDERS=True):
                self.assertTrue(self._send_legacy_otp()['success'])
                self.assertFalse(send_otp('sms', _PHONE, '123456'))
            with self.settings(SMS_LEGACY_DEV_PROVIDERS=False):
                self.assertFalse(self._send_legacy_otp()['success'])
        LegacyFixtureSMSProvider.verification.assert_called_once()

        with self.assertRaisesRegex(ConfigurationError, 'sms.provider'):
            validate_overrides(self.config, {'sms.provider': _LEGACY_NAME}, {'APP_ENV': 'dev'})
        self.config._config['auth'].pop('provider', None)
        self.config._config['auth']['providers'] = []
        self.config._config['oauth']['home_url'] = 'https://password.example.invalid'
        self.config._config['ldap']['security'].update(validate_permissions_on_startup=True, validation_mode='strict')
        with self.assertRaisesRegex(ConfigurationError, 'sms.provider'):
            build_runtime_settings(self.config, {'APP_ENV': 'production'})

        self.config._config['recovery'] = {'reset': ['sms'], 'directory': {'sms_attribute': 'mobile'}}
        with self.assertRaisesRegex(ConfigurationError, 'sms.provider'):
            build_runtime_settings(self.config, {'APP_ENV': 'dev'})
        self.config._config['notifications']['expiry']['sms'] = {
            'enabled': True, 'mobile_attribute': 'mobile', 'upcoming_template_id': 'EXPIRY-001',
        }
        with self.assertRaisesRegex(ConfigurationError, 'sms.provider'):
            validate_expiry_sms(self.config, expired_days=[])

    def test_expiry_only_selection_does_not_require_the_legacy_otp_template(self):
        expiry = self.config._config['notifications']['expiry']
        expiry['sms'] = {'enabled': False, 'mobile_attribute': 'mobile', 'upcoming_template_id': 'EXPIRY-001',
                         'test_template_id': 123456}
        effective, _ = validate_overrides(
            self.config, {'sms.provider': _NAME, 'notifications.expiry.sms.enabled': True}, {'APP_ENV': 'dev'},
        )
        adapter = Mock()
        adapter.resolve_identity.return_value = _IDENTITY
        adapter.get_unique_recovery_contact.return_value = _PHONE
        with patch.object(get_config(), '_config', effective.to_dict()):
            self.assertTrue(SMSFactory.validate_provider_config(_NAME, capability='expiry'))
            recipient = get_expiry_sms_recipient(adapter, _IDENTITY)
            self.assertIsNotNone(recipient)
            self.assertTrue(has_expiry_sms_test_template(effective))
            self.assertEqual(send_expiry_sms(recipient, timezone.now() + timedelta(hours=1)), 'sent')
        self.assertEqual(FixtureSMSProvider.expiry.call_args.args[:2], (_PHONE, 'EXPIRY-001'))

    def test_missing_capability_or_reused_otp_template_disables_the_affected_flow(self):
        self.config._config['sms']['provider'] = _NAME
        expiry = self.config._config['notifications']['expiry']
        expiry['sms'] = {'enabled': True, 'mobile_attribute': 'mobile', 'upcoming_template_id': 'DUPLICATE'}
        self.config._config['sms'][_NAME]['otp_template'] = 'DUPLICATE'
        with self.assertRaisesRegex(ConfigurationError, 'upcoming_template_id'):
            validate_expiry_sms(self.config, expired_days=[])
        self.config._config['sms']['provider'] = 'mock'
        with self.assertRaisesRegex(ConfigurationError, 'sms.provider'):
            validate_expiry_sms(self.config, expired_days=[])

        extension = FixtureSMSProvider.config_extension
        expiry_only = ConfigExtension(extension.label, fields=extension.fields,
                                      credential_targets=extension.credential_targets, validate=extension.validate,
                                      capabilities=frozenset({'expiry'}))
        self.config._config['sms'].update(provider=_NAME, enabled=True)
        with patch.object(FixtureSMSProvider, 'config_extension', expiry_only), \
                patch.object(get_config(), '_config', self.config.to_dict()):
            with self.assertRaisesRegex(ConfigurationError, 'sms.provider'):
                build_runtime_settings(self.config, {'APP_ENV': 'dev'})
            self.assertFalse(send_otp('sms', _PHONE, '123456'))
            self.assertFalse(self._send_legacy_otp()['success'])
        self.config._config['sms']['enabled'] = False
        self.config._config['recovery'] = {'reset': ['sms'], 'directory': {'sms_attribute': 'mobile'}}
        with patch.object(FixtureSMSProvider, 'config_extension', expiry_only):
            with self.assertRaisesRegex(ConfigurationError, 'sms.provider'):
                build_runtime_settings(self.config, {'APP_ENV': 'dev'})
        FixtureSMSProvider.verification.assert_not_called()

    def test_reserved_sms_names_and_bad_declarations_are_isolated(self):
        from utils.sms import factory
        from utils.config.managed import describe_managed_fields

        reserved = ('provider', 'enabled', 'code', 'mobile_mapping', 'rate_limiting')
        invalid = type('Invalid', (FixtureSMSProvider,), {'config_extension': object()})
        candidates = [(name, FixtureSMSProvider) for name in reserved] + [('invalid_sms', invalid)]
        with patch.dict(SMSFactory.rejected, {}, clear=True), patch.object(
                factory, 'discover_provider_classes', return_value=candidates):
            factory._register_builtin_providers()
            for name, _ in candidates:
                self.assertIn(name, SMSFactory.rejected)
                self.assertNotIn(name, SMSFactory._providers)
            fields = {item['path'] for item in describe_managed_fields(self.config)}
            self.assertIn('sms.provider', fields)
            self.assertIn(f'{_SECTION}.token', fields)
            repaired = type('Repaired', (FixtureSMSProvider,), {
                'provider_type': 'invalid_sms', 'config_extension': FixtureSMSProvider.config_extension,
            })
            SMSFactory.register_provider('invalid_sms', repaired)
            self.assertNotIn('invalid_sms', SMSFactory.rejected)

    def test_invalid_message_method_does_not_discover_that_capability(self):
        self.config._config['sms']['provider'] = _NAME
        self.config._config['notifications']['expiry']['sms'] = {
            'enabled': True, 'mobile_attribute': 'mobile', 'upcoming_template_id': 'EXPIRY-001',
        }
        with patch.object(FixtureSMSProvider, 'send_expiry_notice', None), \
                patch.object(get_config(), '_config', self.config.to_dict()):
            self.assertIsNotNone(sms_provider_extension(_NAME, 'verification'))
            self.assertIsNone(sms_provider_extension(_NAME, 'expiry'))
            self.assertFalse(SMSFactory.validate_provider_config(_NAME))
            with self.assertRaisesRegex(ConfigurationError, 'sms.provider'):
                validate_expiry_sms(self.config, expired_days=[])

    def test_default_self_check_uses_enabled_recovery_capability(self):
        def validate(config, path, *, capability=None):
            _validate(config, path, capability=capability)
            if capability not in (None, 'recovery'):
                raise ConfigurationError(path, 'Unexpected test capability')

        extension = replace(FixtureSMSProvider.config_extension, validate=validate)
        self.config._config['sms'].update(provider=_NAME, enabled=False)
        self.config._config['sms'][_NAME]['otp_template'] = 'fixture-otp'
        self.config._config['recovery'] = {'reset': ['sms'], 'directory': {'sms_attribute': 'mobile'}}
        with patch.object(FixtureSMSProvider, 'config_extension', extension), \
                patch.object(get_config(), '_config', self.config.to_dict()):
            build_runtime_settings(self.config, {'APP_ENV': 'dev'})
            self.assertTrue(SMSFactory.validate_provider_config(_NAME))
            self.assertFalse(SMSFactory.validate_provider_config(_NAME, capability='verification'))

    def test_static_and_property_provider_types_must_match_registration(self):
        with self.assertRaises(ValueError):
            SMSFactory.register_provider('renamed', FixtureSMSProvider)
        self.assertNotIn('renamed', SMSFactory._providers)

        class PropertyProvider(LegacyFixtureSMSProvider):
            @property
            def provider_type(self):
                return 'different'

        SMSFactory.register_provider('propertydemo', PropertyProvider)
        self.assertFalse(SMSFactory.validate_provider_config('propertydemo'))
        with self.assertRaises(SMSException):
            SMSFactory.create_provider('propertydemo')

    def test_async_sms_methods_are_not_offered_to_synchronous_consumers(self):
        async def asynchronous(*args, **kwargs):
            raise AssertionError

        class AsyncProvider(FixtureSMSProvider):
            provider_type = 'asyncdemo'
            config_extension = FixtureSMSProvider.config_extension
            send_verification_code = asynchronous

        with self.assertRaisesRegex(ValueError, '同步方法'):
            SMSFactory.register_provider('asyncdemo', AsyncProvider)
        self.assertNotIn('asyncdemo', SMSFactory._providers)
        for method in ('send_verification_code', 'send_expiry_notice', 'validate_config'):
            with self.subTest(method=method), patch.object(FixtureSMSProvider, method, asynchronous):
                capability = 'expiry' if method == 'send_expiry_notice' else 'recovery'
                self.assertIsNone(sms_provider_extension(_NAME, capability))
                self.assertFalse(SMSFactory.validate_provider_config(_NAME, capability=capability))
                if method == 'send_expiry_notice':
                    self.assertIsNotNone(sms_provider_extension(_NAME, 'recovery'))

    def test_wizard_sms_typed_values_and_secret_references(self):
        base = FixtureSMSProvider.config_extension
        extension = replace(base, fields=base.fields + (
            ManagedField('options.timeout', 'Timeout', kind='integer', min_value=1, max_value=60),
            ManagedField('verify', 'Verify', kind='boolean'),
        ))
        self.enterContext(patch.object(FixtureSMSProvider, 'config_extension', extension))
        env = deployment_environ({'SSPP_SMS_PROVIDER': _NAME, 'SSPP_SMS_FIXTURE_SMS_OPTIONS_TIMEOUT': '10',
                                  'SSPP_SMS_FIXTURE_SMS_VERIFY': 'false', 'SSPP_SMS_FIXTURE_SMS_TOKEN': '1234'})

        def fill():
            raw = {'sms': {}, 'recovery': {'directory': {}}}
            _fill_recovery(raw, ['sms'], [], env)
            return raw['sms'][_NAME]

        settings = fill()
        self.assertEqual(settings['options']['timeout'], 10)
        self.assertIs(settings['verify'], False)
        self.assertEqual(settings['token'], '${SSPP_SMS_FIXTURE_SMS_TOKEN}')
        for suffix, value in [('OPTIONS_TIMEOUT', 'broken-value'), ('OPTIONS_TIMEOUT', '61'), ('VERIFY', 'maybe')]:
            with self.subTest(suffix=suffix), patch.dict(env, {'SSPP_SMS_FIXTURE_SMS_' + suffix: value}):
                with self.assertRaises(WizardError) as error:
                    fill()
                self.assertNotIn(value, str(error.exception))

    def test_wizard_discovers_installed_recovery_provider_and_writes_only_references(self):
        raw = {'sms': {}, 'recovery': {'directory': {}}}
        environ = deployment_environ({
            'SSPP_SMS_PROVIDER': _NAME, 'SSPP_SMS_FIXTURE_SMS_GATEWAY': 'https://new-sms.example.invalid',
            'SSPP_SMS_FIXTURE_SMS_TOKEN': 'fixture-private-token', 'SSPP_SMS_FIXTURE_SMS_OTP_TEMPLATE': 'fixture-otp',
            'SSPP_SMS_OTHER_TOKEN': 'unregistered',
        })
        self.assertNotIn('SSPP_SMS_OTHER_TOKEN', environ)
        _fill_recovery(raw, ['sms'], [], environ)
        self.assertEqual(raw['sms']['provider'], _NAME)
        self.assertEqual(raw['sms'][_NAME], {
            'gateway': '${SSPP_SMS_FIXTURE_SMS_GATEWAY}', 'token': '${SSPP_SMS_FIXTURE_SMS_TOKEN}',
            'otp_template': '${SSPP_SMS_FIXTURE_SMS_OTP_TEMPLATE}',
        })
        self.assertNotIn('fixture-private-token', repr(raw))
