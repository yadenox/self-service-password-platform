import json
import subprocess
import sys
from abc import ABC, abstractmethod
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from utils import plugins


class ProviderBase(ABC):
    @abstractmethod
    def run(self):
        raise NotImplementedError


_PROVIDER = """
from pathlib import Path
from tests.test_plugins import ProviderBase
from .helpers import VALUE

Path(__file__).with_name('loaded').touch()

class Adapter(ProviderBase):
    def run(self):
        return VALUE
"""


class PluginDiscoveryTests(TestCase):
    def setUp(self):
        temporary = self.enterContext(TemporaryDirectory())
        self.root = Path(temporary).resolve() / 'plugins'
        self.root.mkdir()
        self.enterContext(patch.object(plugins, 'ROOT', self.root))
        self.addCleanup(plugins._scan_root.cache_clear)

    def package(self, kind, name, *, manifest=None, provider=_PROVIDER, schema='{}', root=None):
        directory = (root if root is not None else self.root) / kind / name
        directory.mkdir(parents=True)
        data = {'apiVersion': 1, 'id': name, 'kind': kind, 'version': '1.0.0', 'capabilities': []}
        data.update(manifest or {})
        (directory / 'manifest.json').write_text(json.dumps(data), encoding='utf-8')
        if kind != 'locales':
            if schema is not None:
                (directory / 'schema.json').write_text(schema, encoding='utf-8')
            if provider is not None:
                (directory / 'provider.py').write_text(provider, encoding='utf-8')
            (directory / 'helpers.py').write_text('VALUE = "local helper"\n', encoding='utf-8')
        return directory

    def test_metadata_can_be_discovered_in_a_process_without_django_or_config(self):
        self.package('locales', 'en', manifest={'label': 'English'})
        path = self.package('directory', 'fixture')
        check = (
            'import sys; from pathlib import Path; from utils import plugins; '
            'plugins.ROOT = Path(sys.argv[1]); '
            'assert plugins.discover("locales")[0].label == "English"; '
            'assert plugins.discover("directory")[0].id == "fixture"; '
            'assert not plugins.issues("directory"); '
            'assert not any(n == "django" or n.startswith(("django.", "utils.config")) for n in sys.modules)'
        )
        result = subprocess.run([sys.executable, '-B', '-c', check, str(self.root)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((path / 'loaded').exists())

    def test_provider_loading_is_lazy_and_keeps_the_metadata_cache_isolated(self):
        path = self.package('directory', 'fixture', manifest={'capabilities': ['lookup']})
        fixture, = plugins.discover('directory')
        fixture.manifest['capabilities'].clear()
        self.assertEqual(plugins.discover('directory')[0].capabilities, ('lookup',))
        with patch.object(plugins, '_read_object', wraps=plugins._read_object) as read:
            self.assertEqual(plugins.discover('directory')[0].version, '1.0.0')
            self.assertEqual(plugins.issues('directory'), {})
            read.assert_not_called()

        found = plugins.provider_classes('directory', ProviderBase)
        self.assertFalse((path / 'loaded').exists())
        (name, adapter), = tuple(found)
        self.assertTrue((path / 'loaded').exists())
        self.assertEqual(name, 'fixture')
        self.assertEqual(adapter().run(), 'local helper')
        self.assertEqual(adapter.__plugin__.path, path)
        self.assertEqual(adapter.__plugin__.capabilities, ('lookup',))
        self.assertIs(dict(plugins.provider_classes('directory', ProviderBase))['fixture'], adapter)

    def test_distinct_plugin_roots_load_independent_packages_and_optional_modules(self):
        first = self.package('authentication', 'fixture')
        (first / 'console.py').write_text('from .helpers import VALUE\n', encoding='utf-8')
        plugin, = plugins.discover('authentication')
        console = plugins.load_module(plugin, 'console')
        self.assertEqual(console.VALUE, 'local helper')
        self.assertFalse((first / 'loaded').exists())
        self.assertIs(plugins.load_module(plugin, 'console'), console)
        self.assertIsNone(plugins.load_module(plugin, 'missing'))
        self.assertIsNone(plugins.load_module(plugin, '../outside'))
        self.assertIsNone(plugins.load_module(plugin, 'package.other'))

        second_root = self.root.with_name('second-root')
        second = self.package('authentication', 'fixture', root=second_root)
        (second / 'helpers.py').write_text('VALUE = "different helper"\n', encoding='utf-8')
        (second / 'console.py').write_text('from .helpers import VALUE\n', encoding='utf-8')
        with patch.object(plugins, 'ROOT', second_root):
            other, = plugins.discover('authentication')
            self.assertEqual(plugins.load_module(other, 'console').VALUE, 'different helper')
            self.assertIsNone(plugins.load_module(plugin, 'console'))

    def test_metadata_rejects_invalid_records_without_loading_healthy_neighbors(self):
        self.package('mfa', 'good')
        self.package('mfa', 'alternate', manifest={'id': 'duplicate'})
        self.package('mfa', 'duplicate')
        self.package('mfa', 'mismatch', manifest={'id': 'another'})
        self.package('mfa', 'bad-version', manifest={'version': 'private-version-details'})
        self.package('mfa', 'bad-api', manifest={'apiVersion': True})
        self.package('mfa', 'bad-kind', manifest={'kind': 'sms'})
        self.package('mfa', 'bad-id', manifest={'id': '../private'})
        self.package('mfa', 'bad-capabilities', manifest={'capabilities': ['otp', 'otp']})
        self.package('mfa', 'missing-provider', provider=None)
        self.package('mfa', 'missing-schema', schema=None)
        self.package('mfa', 'invalid-schema', schema='{"x": Infinity}')
        self.package('mfa', 'overflow-schema', schema='{"x": 1e10000}')
        path = self.package('mfa', 'invalid-json')
        (path / 'manifest.json').write_text('{"nonfinite": NaN}', encoding='utf-8')
        path = self.package('mfa', 'duplicate-json')
        (path / 'manifest.json').write_text('{"id":"first","id":"second"}', encoding='utf-8')
        path = self.package('mfa', 'missing-manifest')
        (path / 'manifest.json').unlink()
        self.package('locales', 'zh-hans')

        self.assertEqual(tuple(plugin.id for plugin in plugins.discover('mfa')), ('good',))
        self.assertEqual(plugins.issues('mfa'), {
            'alternate': 'duplicate_id', 'duplicate': 'duplicate_id', 'mismatch': 'id_mismatch',
            'bad-version': 'invalid_version', 'bad-api': 'unsupported_api_version', 'bad-kind': 'kind_mismatch',
            'bad-id': 'invalid_id', 'bad-capabilities': 'invalid_capabilities',
            'missing-provider': 'missing_provider', 'missing-schema': 'missing_schema',
            'invalid-schema': 'invalid_schema', 'overflow-schema': 'invalid_schema',
            'invalid-json': 'invalid_manifest', 'duplicate-json': 'invalid_manifest',
            'missing-manifest': 'missing_manifest',
        })
        self.assertEqual(plugins.issues('locales'), {'zh-hans': 'invalid_label'})
        self.assertEqual(plugins.discover('../escape'), ())
        self.assertEqual(plugins.issues('../escape'), {})

    def test_symlinks_cannot_read_outside_plugin_category_or_resource_directory(self):
        external_root = self.root.with_name('external')
        external = self.package('mfa', 'outbound', root=external_root)
        resource = self.package('mfa', 'resource')
        manifest = self.package('mfa', 'metadata')
        try:
            (self.root / 'mfa' / 'outbound').symlink_to(external, target_is_directory=True)
            (resource / 'provider.py').unlink()
            (resource / 'provider.py').symlink_to(external / 'provider.py')
            (manifest / 'manifest.json').unlink()
            (manifest / 'manifest.json').symlink_to(external / 'manifest.json')
            (self.root / 'notifications').symlink_to(external, target_is_directory=True)
        except OSError:
            self.skipTest('Symbolic links are unavailable')
        self.assertEqual(plugins.discover('mfa'), ())
        self.assertEqual(plugins.issues('mfa'), {name: 'outside_root' for name in ('outbound', 'resource', 'metadata')})
        self.assertEqual(plugins.issues('notifications'), {'notifications': 'outside_root'})
        self.assertFalse((external / 'loaded').exists())

    def test_provider_errors_are_reported_by_id_and_do_not_stop_other_plugins(self):
        self.package('mfa', 'valid')
        self.package('mfa', 'ambiguous', provider=_PROVIDER + '\nclass OtherAdapter(Adapter):\n    pass\n')
        self.package('mfa', 'abstract', provider='from tests.test_plugins import ProviderBase\n'
                                               'class Adapter(ProviderBase):\n    pass\n')
        self.package('mfa', 'broken', provider='raise RuntimeError("do not disclose this value")\n')
        self.package('mfa', 'exits', provider='raise SystemExit("do not disclose this value")\n')
        failed = Mock()
        self.assertEqual([name for name, _ in plugins.provider_classes('mfa', ProviderBase, failed)], ['valid'])
        self.assertEqual([call.args for call in failed.call_args_list],
                         [('abstract',), ('ambiguous',), ('broken',), ('exits',)])
        self.assertEqual(plugins.issues('mfa'), {})

    def test_sms_legacy_lookup_is_sorted_and_excludes_claimed_ids_before_import(self):
        self.package('sms', 'migrated')
        self.package('sms', 'invalid', provider=None)
        staged = self.package('sms', 'staged')
        (staged / 'manifest.json').unlink()
        failed = Mock()
        legacy_classes = iter((('zulu', ProviderBase), ('staged', ProviderBase), ('alpha', ProviderBase)))
        with patch('utils.config.extensions.discover_provider_classes', return_value=legacy_classes) as legacy:
            found = tuple(plugins.provider_classes('sms', ProviderBase, failed))
        self.assertEqual(tuple(name for name, _ in found), ('alpha', 'migrated', 'staged', 'zulu'))
        legacy.assert_called_once_with('utils.sms.providers', ProviderBase, exclude={'migrated', 'invalid'}, on_error=failed)
        self.assertCountEqual([call.args for call in failed.call_args_list], [('invalid',), ('staged',)])
