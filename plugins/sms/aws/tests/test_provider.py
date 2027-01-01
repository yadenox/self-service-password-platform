from unittest.mock import patch

from django.test import SimpleTestCase

from plugins.sms.aws.provider import AWSSMSProvider
from utils.config.config_manager import ConfigManager, ConfigurationError


class AWSPluginTests(SimpleTestCase):
    def test_session_tokens_are_rejected_with_permanent_access_keys(self):
        config = ConfigManager()
        config._config = {'sms': {'aws': {
            'region': 'us-east-1', 'origination_identity': '+12065550128', 'access_key_id': 'AKIA' + 'A' * 16,
            'secret_access_key': 'S' * 40, 'session_token': 'fixture-session',
        }}}
        provider = AWSSMSProvider()
        provider.config = config
        with patch('plugins.sms.aws.provider._regions', return_value={'us-east-1'}):
            with self.assertRaises(ConfigurationError) as failure:
                provider.validate_config()
            self.assertEqual(failure.exception.field, 'sms.aws.session_token')
            config._config['sms']['aws'].pop('session_token')
            provider.validate_config()
