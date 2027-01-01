from importlib import import_module

from django.test import SimpleTestCase

from apps.password_manager.office_notifications import OfficeChannel, office_message_adapters


class PluginTests(SimpleTestCase):
    def test_existing_channel_uses_the_installed_adapter(self):
        plugin = import_module('plugins.notifications.feishu.provider')
        legacy = import_module('apps.password_manager.office_message_providers.feishu_provider')
        adapter = office_message_adapters()['feishu']
        self.assertIs(legacy, plugin)
        self.assertIs(adapter, plugin.FeishuMessageAdapter)
        channel = OfficeChannel('feishu', 'officeMemberId', {})
        self.assertEqual(channel.capabilities, adapter.message_extension.capabilities)
        self.assertTrue(channel.supports_office_links)
