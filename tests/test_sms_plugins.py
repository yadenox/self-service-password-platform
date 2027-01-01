import json
import sys
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase

from tests.offline import plugin_test_labels
from utils import plugins as plugin_loader
from utils.config.schema_catalog import DRAFT7
from utils.config.sms_provider_contracts import SchemaSMSConfigExtension, sms_provider_extensions
from utils.plugins import discover
from utils.sms.base_provider import BaseSMSProvider
from utils.sms.factory import SMSFactory


_BUNDLED_SMS = {
    'aliyun', 'aws', 'azure', 'bird', 'http', 'huawei', 'infobip', 'sinch', 'tencent', 'twilio', 'vonage',
}


class SMSPluginPackagingTests(SimpleTestCase):
    def test_bundled_adapters_keep_their_registry_and_legacy_module_identity(self):
        plugins = {plugin.id: plugin for plugin in discover('sms')}
        capabilities = sms_provider_extensions()
        self.assertGreaterEqual(plugins.keys(), _BUNDLED_SMS)
        self.assertIn('mock', SMSFactory.list_providers())
        self.assertNotIn('mock', plugins)
        self.assertNotIn('mock', capabilities)

        for name in sorted(_BUNDLED_SMS):
            with self.subTest(provider=name):
                plugin = plugins[name]
                provider = SMSFactory._providers[name]
                current = import_module(f'plugins.sms.{name}.provider')
                compat = import_module(f'utils.sms.providers.{name}_provider')
                self.assertIs(compat, current)
                self.assertIs(getattr(current, provider.__name__), provider)
                self.assertEqual(provider.__plugin__.path, plugin.path)
                self.assertIsInstance(provider.config_extension, SchemaSMSConfigExtension)
                self.assertTrue(all(field._data_schema for field in provider.config_extension.fields))
                self.assertEqual(capabilities[name].capabilities, frozenset(plugin.capabilities))
                self.assertTrue((plugin.path / 'README.md').is_file())
                example = yaml.safe_load((plugin.path / 'config.yaml.example').read_text(encoding='utf-8'))
                self.assertEqual(example['sms']['provider'], name)
                self.assertIsInstance(example['sms'][name], dict)

    def test_offline_runner_discovers_each_sms_plugin_test_module(self):
        labels = set(plugin_test_labels())
        for name in sorted(_BUNDLED_SMS):
            with self.subTest(provider=name):
                self.assertTrue(any(label.startswith(f'plugins.sms.{name}.tests.') for label in labels))

    def test_uninstalled_shim_is_ignored_and_real_legacy_providers_are_kept(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        root = directory / 'plugins'
        installed = root / 'sms' / 'migrated'
        installed.mkdir(parents=True)
        legacy = directory / 'legacy_sms_example'
        legacy.mkdir()
        (legacy / '__init__.py').touch()
        module_name = f'{legacy.name}.migrated_provider'
        (legacy / 'migrated_provider.py').write_text(
            'from utils.plugins import load_legacy_provider\nload_legacy_provider(__name__)\n', encoding='utf-8',
        )
        adapter = (
            'from utils.sms.providers._network import NetworkSMSProvider\n'
            'class FixtureSMSProvider(NetworkSMSProvider):\n'
            '    provider_name = "Fixture SMS"\n'
            '    provider_type = "fixture"\n'
            '    def _submit(self, number, text, values, *, authentication):\n'
            '        raise AssertionError("The registry test does not send messages")\n'
        )
        (legacy / 'traditional_provider.py').write_text(adapter, encoding='utf-8')
        (installed / 'provider.py').write_text(adapter, encoding='utf-8')
        (installed / 'manifest.json').write_text(json.dumps({
            'apiVersion': 1, 'kind': 'sms', 'id': 'migrated', 'version': '1.0.0', 'capabilities': ['verification'],
        }), encoding='utf-8')
        (installed / 'schema.json').write_text(json.dumps({
            'id': 'sms.migrated', 'dataSchema': {'$schema': DRAFT7, 'type': 'object'}, 'uiSchema': {'fields': {}},
        }), encoding='utf-8')
        self.enterContext(patch.object(sys, 'path', [str(directory), *sys.path]))
        self.enterContext(patch.object(plugin_loader, 'ROOT', root))
        self.enterContext(patch.dict(plugin_loader._COMPATIBILITY_PACKAGES, {'sms': legacy.name}))
        self.enterContext(patch.dict(plugin_loader._LEGACY_MODULES, {'sms': (legacy.name, '_provider')}))

        current = import_module(module_name)
        names = {legacy.name, current.__name__.split('.')[0]}

        def remove_fixture_modules():
            for name in tuple(sys.modules):
                if name.split('.')[0] in names:
                    sys.modules.pop(name, None)

        self.addCleanup(remove_fixture_modules)
        registered = dict(plugin_loader.provider_classes('sms', BaseSMSProvider))
        self.assertEqual(set(registered), {'migrated', 'traditional'})
        self.assertIs(registered['migrated'], current.FixtureSMSProvider)

        installed.rename(directory / 'uninstalled')
        plugin_loader._scan_root.cache_clear()
        for cached in (True, False):
            with self.subTest(cached=cached):
                if not cached:
                    sys.modules.pop(module_name)
                rejected = []
                with self.assertNoLogs('utils.config.extensions', 'WARNING'):
                    registered = dict(plugin_loader.provider_classes('sms', BaseSMSProvider, rejected.append))
                self.assertEqual(set(registered), {'traditional'})
                self.assertEqual(rejected, [])
