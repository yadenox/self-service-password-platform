import json
import os
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_KINDS = ('authentication', 'sms', 'notifications', 'directory')
FIELD = 'form_contract_note'
LOCALES = {
    'en': ('Deployment note', 'An optional note for this integration.'),
    'zh-hans': ('部署备注', '填写这项集成的备注，可留空。'),
}


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json(path, document):
    path.write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')


class PluginFormContractTests(TestCase):
    def test_plugin_schema_only_fields_appear_in_the_form(self):
        project = Path(self.enterContext(TemporaryDirectory(prefix='sspp-plugin-form-')))
        for directory in ('apps', 'conf/schemas', 'config', 'plugins', 'utils'):
            shutil.copytree(ROOT / directory, project / directory,
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.env', '.env.*'))
        for filename in ('conf/config.yaml.example', 'tests/__init__.py', 'tests/settings.py',
                         'tests/offline.py', 'tests/test_plugin_form_contract.py'):
            target = project / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / filename, target)
        environment = {key: value for key, value in os.environ.items()
                       if key.upper() in {'PATH', 'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR'}}
        environment['DJANGO_SETTINGS_MODULE'] = 'tests.settings'
        check = subprocess.run([
            sys.executable, '-I', '-B', '-X', 'utf8', '-c',
            'import sys, unittest; sys.path.insert(0, "."); unittest.main(module=None)',
            'tests.test_plugin_form_contract.PluginFormContractTests.check_projection',
        ], cwd=project, env=environment, capture_output=True, encoding='utf-8', timeout=90)
        self.assertEqual(check.returncode, 0, check.stderr + check.stdout)

    def check_projection(self):
        declared_fields = set()
        added_fields = {}
        for kind in PLUGIN_KINDS:
            manifests = sorted((ROOT / 'plugins' / kind).glob('*/manifest.json'))
            self.assertTrue(manifests, kind)
            editable = []
            for manifest in manifests:
                name = read_json(manifest)['id']
                schema = manifest.with_name('schema.json')
                document = read_json(schema)
                if document.get('provider', {}).get('deploymentOnly') is True:
                    continue
                editable.append(name)
                section = document['id']
                path = f'{section}.{FIELD}'
                group = document['dataSchema']
                for key in section.split('.'):
                    group = group['properties'][key]
                properties = group['properties']
                ui = document['uiSchema']['fields']
                self.assertNotIn(FIELD, properties, section)
                self.assertNotIn(path, ui, section)
                declared_fields.update(ui)
                properties[FIELD] = {'type': 'string', 'maxLength': 120}
                ui[path] = {'kind': 'text', 'label': 'Note', 'help_text': 'Optional note.'}
                write_json(schema, document)
                for locale, (label, help_text) in LOCALES.items():
                    pack = manifest.parent / 'locales' / f'{locale}.json'
                    messages = read_json(pack)
                    messages.update({f'field.{path}.label': label, f'field.{path}.help': help_text})
                    write_json(pack, messages)
                added_fields[path] = f'Example deployment for {name}'
            self.assertTrue(editable, kind)

        from tests.offline import install_network_guard

        install_network_guard()
        import django

        django.setup()
        from django.utils.translation import override

        from apps.control.schema_fields import describe_schema_fields
        from utils.config import get_config

        config = get_config()
        raw = deepcopy(config.to_dict())
        for path, value in added_fields.items():
            target = raw
            *keys, leaf = path.split('.')
            for key in keys:
                target = target.setdefault(key, {})
            target[leaf] = value
        for locale, (label, help_text) in LOCALES.items():
            with self.subTest(locale=locale), override(locale):
                result = describe_schema_fields(raw, config)
                properties = result['dataSchema']['properties']
                fields = result['uiSchema']['fields']
                grouped_paths = {path for group in result['uiSchema']['groups'] for path in group['fields']}
                expected = declared_fields | added_fields.keys()
                for name, projection in (('dataSchema', properties), ('uiSchema', fields), ('groups', grouped_paths)):
                    with self.subTest(projection=name):
                        self.assertEqual(expected - set(projection), set())
                for path, value in added_fields.items():
                    with self.subTest(path=path):
                        self.assertEqual(properties.get(path), {
                            'type': 'string', 'maxLength': 120, 'title': label, 'description': help_text,
                        })
                        self.assertEqual((fields[path]['kind'], fields[path]['label'], fields[path]['help_text']),
                                         ('text', label, help_text))
                        self.assertEqual(result['data'].get(path), value)
                        self.assertTrue(result['sources'][path]['removable'])
