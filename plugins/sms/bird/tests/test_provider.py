from unittest.mock import patch

from django.test import SimpleTestCase

from plugins.sms.bird.provider import BirdSMSProvider
from utils.config.config_manager import ConfigManager


class BirdPluginTests(SimpleTestCase):
    def test_accepted_response_for_another_recipient_is_uncertain(self):
        provider = BirdSMSProvider()
        provider.config = ConfigManager()
        provider.config._config = {'sms': {'bird': {'api_key': 'bk_us1_fixture-key', 'sender': 'Fixture'}}}
        result = {'id': 'sms_RecipientOther', 'status': 'accepted', 'to': '+12065550199'}
        with patch('plugins.sms.bird.provider.post_json', return_value=result) as send:
            outcome = provider.send_expiry_notice('+12065550128', template_id='test', expires_at='')
        self.assertEqual(outcome, 'unknown')
        send.assert_called_once()
        self.assertEqual(send.call_args.kwargs['payload']['to'], '+12065550128')
