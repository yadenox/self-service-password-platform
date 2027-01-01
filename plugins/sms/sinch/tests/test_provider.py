from unittest.mock import patch

from django.test import SimpleTestCase

from plugins.sms.sinch.provider import SinchSMSProvider
from utils.config.config_manager import ConfigManager


class SinchPluginTests(SimpleTestCase):
    def test_acceptance_requires_an_explicit_time_zone(self):
        provider = SinchSMSProvider()
        provider.config = ConfigManager()
        provider.config._config = {'sms': {'sinch': {
            'project_id': 'fixture-project', 'app_id': 'fixture-app', 'sender': 'Fixture',
            'key_id': 'fixture-key', 'key_secret': 'fixture-secret',
        }}}
        token = {'token_type': 'Bearer', 'access_token': 'fixture-token'}
        accepted = {'message_id': 'fixture-message', 'accepted_time': '2030-08-20T17:31:00'}
        with patch('plugins.sms.sinch.provider.post_json', side_effect=[token, accepted]) as post:
            self.assertEqual(provider.send_expiry_notice('+12065550128', template_id='test', expires_at=''), 'unknown')
        self.assertEqual([call.args[0] for call in post.call_args_list],
                         ['auth.sinch.com', 'us.conversation.api.sinch.com'])
