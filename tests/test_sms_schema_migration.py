import json
import sys
from copy import deepcopy
from pathlib import Path
from shutil import copytree, ignore_patterns
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase
from django.utils.translation import override

from apps.control.schema_fields import describe_schema_fields
from utils import plugins
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.sms_provider_contracts import sms_provider_extension
from utils.sms.base_provider import BaseSMSProvider
from utils.sms.factory import SMSFactory


class SMSSchemaMigrationTests(SimpleTestCase):
    def test_runtime_checks_preserve_optional_aws_token_and_provider_constraints(self):
        config = ConfigManager()
        config._config = {'sms': {'aws': {
            'region': 'us-east-1', 'origination_identity': '+12025550123',
            'access_key_id': 'AKIA' + 'A' * 16, 'secret_access_key': 's' * 40, 'session_token': '',
        }, 'azure': {
            'resource_name': 'sample-resource', 'sender': '+12025550123', 'access_key': 'YQ==',
        }}}
        aws = sms_provider_extension('aws')
        values = config._config['sms']['aws']
        runtime = aws.validate(config, 'sms.aws', capability='verification')
        self.assertEqual(runtime['session_token'], '')
        for key, value in (('access_key_id', 'ASIA' + 'A' * 16), ('region', 'us-test-99')):
            path = 'session_token' if key == 'access_key_id' else 'region'
            with self.subTest(key=key), patch.dict(values, {key: value}):
                with self.assertRaisesRegex(ConfigurationError, rf'sms\.aws\.{path}'):
                    aws.validate(config, 'sms.aws', capability='verification')

        azure = sms_provider_extension('azure')
        with self.assertRaisesRegex(ConfigurationError, r'sms\.azure\.access_key'):
            azure.validate(config, 'sms.azure', capability='verification')

    def test_existing_plugin_projects_a_field_added_only_to_schema_and_locales(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        path = 'sms.bird.queue_priority'
        shipped = SMSFactory._providers['bird'].__plugin__.path
        package = root / 'sms' / 'bird'
        copytree(shipped, package, ignore=ignore_patterns('__pycache__', 'tests'))
        source = package / 'schema.json'
        document = json.loads(source.read_text(encoding='utf-8'))
        definition = {'type': 'integer', 'minimum': 1, 'maximum': 4, 'default': 3}
        document['dataSchema']['properties']['sms']['properties']['bird']['properties']['queue_priority'] = definition
        document['uiSchema']['fields'][path] = {'label': 'Priority', 'kind': 'integer', 'yaml_first': True}
        source.write_text(json.dumps(document), encoding='utf-8')
        labels = {'en': 'Queue priority', 'zh-hans': '队列优先级'}
        for locale, label in labels.items():
            source = package / 'locales' / f'{locale}.json'
            locale_document = json.loads(source.read_text(encoding='utf-8'))
            locale_document[f'field.{path}.label'] = label
            source.write_text(json.dumps(locale_document, ensure_ascii=False), encoding='utf-8')

        with patch.dict(SMSFactory._providers):
            SMSFactory._providers.pop('bird')
            with patch.object(plugins, 'ROOT', root):
                adapter = next(adapter for name, adapter in plugins.provider_classes('sms', BaseSMSProvider) if name == 'bird')
                self.assertNotIn('config_extension', vars(adapter))
                SMSFactory.register_provider('bird', adapter)
            namespace = adapter.__module__.split('.', 1)[0]

            def remove_fixture_modules():
                for name in tuple(sys.modules):
                    if name == namespace or name.startswith(namespace + '.'):
                        sys.modules.pop(name)

            self.addCleanup(remove_fixture_modules)
            values = {'sender': 'Example', 'api_key': 'bk_us1_fixture'}
            raw = deepcopy(get_config().to_dict())
            raw['sms'].update(provider='bird', bird=values)
            config = ConfigManager()
            config._config = raw

            for locale, label in labels.items():
                with self.subTest(locale=locale), override(locale):
                    result = describe_schema_fields(raw, config)
                    self.assertEqual(result['dataSchema']['properties'][path], {
                        'type': 'integer', 'minimum': 1, 'maximum': 4, 'title': label,
                    })
                    self.assertEqual(result['data'][path], 3)
                    self.assertEqual(result['uiSchema']['fields'][path]['label'], label)
                    self.assertEqual(result['uiSchema']['fields'][path]['visibleWhen'], {
                        'path': 'sms.provider', 'equals': 'bird',
                    })
                    self.assertNotIn(values['api_key'], json.dumps(result))

            extension = sms_provider_extension('bird')
            runtime = extension.validate(config, 'sms.bird', capability='verification')
            self.assertEqual((runtime['region'], runtime['queue_priority']), ('us1', 3))
            with patch.dict(values, {'queue_priority': 5}):
                with self.assertRaisesRegex(ConfigurationError, r'sms\.bird\.queue_priority'):
                    extension.validate(config, 'sms.bird', capability='verification')
