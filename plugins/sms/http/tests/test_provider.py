from django.test import SimpleTestCase

from plugins.sms.http.provider import HTTPSMSProvider
from utils.config.config_manager import ConfigManager, ConfigurationError


class HTTPGatewayPluginTests(SimpleTestCase):
    def test_fixed_fields_cannot_override_the_recipient_or_message(self):
        provider = HTTPSMSProvider()
        provider.config = ConfigManager()
        values = {'endpoint': 'https://sms-gateway.example.test/v1/messages'}
        provider.config._config = {'sms': {'http': values}}
        for name in ('to', 'message'):
            with self.subTest(field=name):
                values['static_fields'] = {name: 'fixed'}
                with self.assertRaises(ConfigurationError) as failure:
                    provider.validate_config()
                self.assertEqual(failure.exception.field, 'sms.http.static_fields')
        values['static_fields'] = {'service': 'account-recovery'}
        provider.validate_config()

    def test_gateway_authentication_requires_bound_credentials_only_when_enabled(self):
        provider = HTTPSMSProvider()
        provider.config = ConfigManager()
        endpoint = 'https://sms-gateway.example.test/v1/messages'
        values = {'endpoint': endpoint, 'auth_secret': ''}
        provider.config._config = {'sms': {'http': values}}
        provider.validate_config()
        values.update(auth_mode='bearer', auth_endpoint=endpoint)
        with self.assertRaises(ConfigurationError) as failure:
            provider.validate_config()
        self.assertEqual(failure.exception.field, 'sms.http.auth_secret')
