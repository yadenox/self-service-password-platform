from importlib import import_module

from django.test import SimpleTestCase

from apps.password_manager.office_notifications import OfficeChannel, office_message_adapters


class PluginTests(SimpleTestCase):
    def test_existing_channel_uses_the_installed_adapter(self):
        plugin = import_module('plugins.notifications.ding.provider')
        legacy = import_module('apps.password_manager.office_message_providers.ding_provider')
        adapter = office_message_adapters()['ding']
        self.assertIs(legacy, plugin)
        self.assertIs(adapter, plugin.DingTalkMessageAdapter)
        channel = OfficeChannel('ding', 'officeMemberId', {})
        self.assertEqual(channel.capabilities, adapter.message_extension.capabilities)
        self.assertTrue(channel.supports_office_links)
