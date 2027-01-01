from django.test import SimpleTestCase

from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.sms_provider_contracts import sms_provider_values, validate_sms_provider


class AliyunTests(SimpleTestCase):
    def test_expiry_configuration_can_omit_the_verification_template(self):
        config = ConfigManager()
        config._config = {'sms': {'aliyun': {
            'access_key_id': 'fixture-access-key', 'access_key_secret': 'fixture-secret', 'sign_name': 'Fixture',
            'template_code': '',
        }}}
        extension = validate_sms_provider(config, 'expiry', provider_name='aliyun')
        self.assertEqual(extension.verification_template_field, 'template_code')
        self.assertEqual(sms_provider_values(config, 'aliyun', capability='expiry')['region_id'], 'cn-hangzhou')
        with self.assertRaises(ConfigurationError) as failure:
            validate_sms_provider(config, 'recovery', provider_name='aliyun')
        self.assertEqual(failure.exception.field, 'sms.aliyun.template_code')
