from unittest.mock import patch

from django.test import SimpleTestCase

from plugins.sms.infobip.provider import InfobipSMSProvider
from utils.config.config_manager import ConfigManager


class InfobipPluginTests(SimpleTestCase):
    def test_a_pending_receipt_requires_the_expected_status_code(self):
        provider = InfobipSMSProvider()
        provider.config = ConfigManager()
        provider.config._config = {'sms': {'infobip': {
            'api_host': 'fixture.api.infobip.com', 'sender': 'Fixture', 'api_key': 'fixture-key',
        }}}
        status = {'groupId': 1, 'groupName': 'PENDING', 'id': 7, 'name': 'PENDING_ACCEPTED'}
        message = {'destination': '12065550128', 'messageId': 'fixture-id', 'status': status}
        with patch('plugins.sms.infobip.provider.post_json', return_value={'messages': [message]}) as send:
            self.assertEqual(provider.send_expiry_notice('+12065550128', template_id='test', expires_at=''), 'unknown')
            send.assert_called_once()
            status['id'] = 26
            self.assertEqual(provider.send_expiry_notice('+12065550128', template_id='test', expires_at=''), 'sent')
