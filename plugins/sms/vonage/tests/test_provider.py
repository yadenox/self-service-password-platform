from unittest.mock import patch

from django.test import SimpleTestCase

from plugins.sms.vonage.provider import VonageSMSProvider
from utils.config.config_manager import ConfigManager


class VonagePluginTests(SimpleTestCase):
    def test_default_region_sends_to_the_global_api_with_digits_only(self):
        provider = VonageSMSProvider()
        provider.config = ConfigManager()
        provider.config._config = {'sms': {'vonage': {
            'api_key': 'fixture-key', 'api_secret': 'fixture-secret', 'sender': '+12065550199',
        }}}
        result = {'message_uuid': '11111111-2222-3333-4444-555555555555'}
        with patch('plugins.sms.vonage.provider.post_json', return_value=result) as send:
            self.assertEqual(provider.send_expiry_notice('+12065550128', template_id='test', expires_at=''), 'sent')
        send.assert_called_once()
        self.assertEqual(send.call_args.args, ('api.nexmo.com', '/v1/messages'))
        payload = send.call_args.kwargs['payload']
        self.assertEqual((payload['from'], payload['to']), ('12065550199', '12065550128'))
