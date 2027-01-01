from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase

from apps.control.config_documents import module_example, section_insertions
from utils import plugins
from utils.config import get_config
from utils.config.managed import describe_managed_fields
from utils.sms.factory import SMSFactory


class PluginConfigDocumentTests(SimpleTestCase):
    def setUp(self):
        self.rows = [row for row in describe_managed_fields(get_config())
                     if row['module_id'] == 'sms.twilio']
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.package = self.root / 'plugins' / 'sms' / 'twilio'
        self.package.mkdir(parents=True)
        self.example = self.package / 'config.yaml.example'
        self.enterContext(patch.object(plugins, 'ROOT', self.root / 'plugins'))
        adapter = type('ExampleSMSProvider', (), {'__plugin__': plugins.Plugin('twilio', 'sms', self.package, {})})
        self.enterContext(patch.dict(SMSFactory._providers, {'twilio': adapter}))

    def test_plugin_example_uses_permitted_fields_and_keeps_existing_values(self):
        self.example.write_text(
            'sms:\n  provider: twilio\n  twilio:\n    account_sid: sample-account\n'
            '    api_key_sid: sample-key  # Public example\n    api_key_secret: sample-credential\n'
            '    unknown: private-sample\n', encoding='utf-8',
        )
        sample = module_example(self.rows)
        self.assertIn('# Public example', sample)
        self.assertEqual(yaml.safe_load(sample), {
            'sms': {'twilio': {'account_sid': 'sample-account', 'api_key_sid': 'sample-key'}},
        })

        original = 'sms:\n  twilio:\n    account_sid: existing-account  # Existing comment\n'
        lines = original.split('\n')
        for patch_info in section_insertions(original, self.rows, native=True)['patches']:
            lines.insert(patch_info['line'], patch_info['text'])
        result = '\n'.join(lines)
        self.assertIn('    account_sid: existing-account  # Existing comment\n', result)
        self.assertEqual(yaml.safe_load(result), {
            'sms': {'twilio': {'account_sid': 'existing-account', 'api_key_sid': 'sample-key', 'api_key_secret': ''}},
        })

    def test_missing_or_external_example_uses_generated_sample(self):
        generated = module_example(self.rows)
        self.assertEqual(yaml.safe_load(generated)['sms']['twilio']['account_sid'], '')
        target = self.root / 'outside.yaml.example'
        target.write_text('sms:\n  twilio:\n    account_sid: external-file\n', encoding='utf-8')
        try:
            self.example.symlink_to(target)
        except (NotImplementedError, OSError) as error:
            self.skipTest(f'Symbolic links are unavailable: {error}')
        self.assertEqual(module_example(self.rows), generated)
