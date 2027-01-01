from django.test import SimpleTestCase

from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.sms_provider_contracts import sms_provider_values, validate_sms_provider


class HuaweiPluginTests(SimpleTestCase):
    def test_endpoint_configuration_uses_the_https_origin_without_send_path(self):
        config = ConfigManager()
        base = 'https://smsapi.cn-north-4.myhuaweicloud.com:443'
        values = {'app_key': 'fixture-key', 'app_secret': 'fixture-secret', 'sender': '000123'}
        config._config = {'sms': {'huawei': values}}
        self.assertEqual(sms_provider_values(config, 'huawei', capability='expiry')['api_url'], base)
        values['api_url'] = base + '/'
        validate_sms_provider(config, 'expiry', provider_name='huawei')
        values['api_url'] = base + '/sms/batchSendSms/v1'
        with self.assertRaises(ConfigurationError) as failure:
            validate_sms_provider(config, 'expiry', provider_name='huawei')
        self.assertEqual(failure.exception.field, 'sms.huawei.api_url')
