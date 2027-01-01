from unittest import TestCase

from plugins.sms.twilio.provider import TwilioSMSProvider
from utils.config.sms_provider_contracts import sms_provider_extension
from utils.sms import SMSFactory
from utils.sms.providers.twilio_provider import TwilioSMSProvider as LegacyTwilioSMSProvider


class TwilioPluginTests(TestCase):
    def test_plugin_and_legacy_import_refer_to_the_same_adapter(self):
        self.assertIs(LegacyTwilioSMSProvider, TwilioSMSProvider)
        self.assertIs(SMSFactory._providers['twilio'], TwilioSMSProvider)
        self.assertEqual(TwilioSMSProvider.__plugin__.id, 'twilio')
        extension = sms_provider_extension('twilio')
        self.assertEqual(extension.capabilities, {'verification', 'recovery', 'expiry', 'contact_notice'})
        self.assertEqual(extension.credential_targets, ('account_sid', 'api_key_sid', 'messaging_service_sid'))
