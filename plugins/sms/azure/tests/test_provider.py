from base64 import b64encode

from django.test import SimpleTestCase

from plugins.sms.azure.provider import AzureSMSProvider
from utils.config.config_manager import ConfigManager, ConfigurationError


class AzurePluginTests(SimpleTestCase):
    def test_access_key_must_be_valid_base64_and_long_enough(self):
        values = {'resource_name': 'fixture-resource', 'sender': '45281'}
        config = ConfigManager()
        config._config = {'sms': {'azure': values}}
        provider = AzureSMSProvider()
        provider.config = config
        for invalid in ('invalid-key!', b64encode(b'five!').decode('ascii')):
            with self.subTest(key=invalid):
                values['access_key'] = invalid
                with self.assertRaises(ConfigurationError) as failure:
                    provider.validate_config()
                self.assertEqual(failure.exception.field, 'sms.azure.access_key')
        values['access_key'] = b64encode(b'f' * 16).decode('ascii')
        provider.validate_config()
