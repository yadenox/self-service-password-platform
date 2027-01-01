from importlib import import_module

from django.test import SimpleTestCase

from apps.password_manager.office_notifications import office_message_adapters


class PluginTests(SimpleTestCase):
    def test_legacy_module_uses_the_installed_adapter(self):
        plugin = import_module('plugins.notifications.googlechat.provider')
        legacy = import_module('apps.password_manager.office_message_providers.googlechat_provider')
        adapter = office_message_adapters()['googlechat']
        self.assertIs(legacy, plugin)
        self.assertEqual(adapter.__module__, plugin.__name__)
        self.assertEqual(set(adapter.__plugin__.capabilities), set(adapter.message_extension.capabilities))
