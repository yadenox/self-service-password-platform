from django.test import SimpleTestCase

from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.sms_provider_contracts import sms_provider_values, validate_sms_provider


class TencentPluginTests(SimpleTestCase):
    def test_sms_application_id_accepts_legacy_positive_integers_and_strings(self):
        config = ConfigManager()
        values = {'secret_id': 'fixture-key', 'secret_key': 'fixture-secret', 'sign_name': 'Fixture',
                  'template_id': 123456}
        config._config = {'sms': {'tencent': values}}
        for valid in (1400000123, '001234'):
            with self.subTest(app_id=valid):
                values['sdk_app_id'] = valid
                resolved = sms_provider_values(config, 'tencent', capability='verification')
                self.assertEqual(resolved['sdk_app_id'], valid)
                self.assertEqual(resolved['template_id'], 123456)
                self.assertEqual(resolved['region'], 'ap-guangzhou')
        for invalid in (True, 0, -1, 123.0, ''):
            with self.subTest(app_id=invalid):
                values['sdk_app_id'] = invalid
                with self.assertRaises(ConfigurationError) as failure:
                    validate_sms_provider(config, 'expiry', provider_name='tencent')
                self.assertEqual(failure.exception.field, 'sms.tencent.sdk_app_id')
