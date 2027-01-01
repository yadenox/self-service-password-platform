import json
import sys
from copy import deepcopy
from importlib import invalidate_caches
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase
from django.utils.translation import override

from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.extensions import ConfigExtension, LoginCredentials, discover_provider_classes, extension_fields
from utils.config.managed import ManagedField, describe_managed_fields, managed_fields
from utils.config.provider_locale import localize_extension
from utils.config.provider_schema import sms_extension_from_schema
from utils.config.schema_catalog import DRAFT7, field_ui_schema, validate_field
from utils.config.schema_export import build_config_schema
from utils.config.sms_provider_contracts import sms_provider_values, sms_setup_references, validate_sms_provider
from utils.sms.base_provider import BaseSMSProvider
from utils.sms.factory import SMSFactory
from utils.sms.providers._network import NetworkSMSProvider


_PROVIDER = 'schema_sms_fixture'
_SECTION = f'sms.{_PROVIDER}'
_PACKAGE = 'isolated_sms_plugins'


class ProviderSchemaTests(SimpleTestCase):
    def setUp(self):
        self.source = Path(self.enterContext(TemporaryDirectory())) / f'{_PROVIDER}_provider.schema.json'
        self.document = {
            'id': _SECTION,
            'dataSchema': {'$schema': DRAFT7, 'type': 'object', 'properties': {
                'sms': {'type': 'object', 'properties': {_PROVIDER: {
                    'type': 'object', 'title': 'Schema SMS fixture', 'required': ['sender', 'token'], 'properties': {
                        'sender': {'type': 'string', 'pattern': r'^sender-[0-9]+(?![\s\S])'},
                        'token': {'type': 'string', 'minLength': 4, 'writeOnly': True},
                        'weight': {'type': 'integer', 'minimum': 1, 'maximum': 50},
                    },
                }}},
            }},
            'uiSchema': {'fields': {
                f'{_SECTION}.sender': {'label': 'SMS sender', 'kind': 'text'},
                f'{_SECTION}.token': {'label': 'SMS credential', 'kind': 'text', 'ui:widget': 'password',
                                     'required_on_target_change': True},
                f'{_SECTION}.weight': {'label': 'Routing weight', 'kind': 'integer'},
            }},
            'provider': {'credential_targets': ['sender'], 'capabilities': ['verification', 'recovery'],
                         'e164_numbers': True},
        }
        self.config = ConfigManager()
        self.values = {'sender': 'sender-707', 'token': 'fixture-credential', 'weight': 24}
        self.config._config = {'sms': {'provider': _PROVIDER, _PROVIDER: self.values}}

    def load_extension(self):
        self.source.write_text(json.dumps(self.document), encoding='utf-8')
        return sms_extension_from_schema(_PROVIDER, source=self.source)

    def install_plugin(self, *, catalog=False, provider_id=_PROVIDER):
        root = self.source.parent / ('plugins' if catalog else _PACKAGE)
        plugin = (root / 'sms' if catalog else root) / provider_id
        plugin.mkdir(parents=True)
        (plugin / '__init__.py').touch()
        declaration = ('    config_extension = object()\n'
                       '    @staticmethod\n'
                       '    def validate_values(path, values):\n'
                       "        if values.get('weight') == 1:\n"
                       "            raise ConfigurationError(path + '.weight', 'Unsupported routing weight.')\n"
                       if catalog else
                       "    config_extension = sms_extension_from_schema(provider_type, source=Path(__file__).with_name('schema.json'))\n")
        (plugin / 'provider.py').write_text(
            'from pathlib import Path\n'
            'from utils.config.config_manager import ConfigurationError\n'
            'from utils.config.provider_schema import sms_extension_from_schema\n'
            'from utils.sms.providers._network import NetworkSMSProvider\n\n'
            'class ExampleProvider(NetworkSMSProvider):\n'
            "    provider_name = 'Schema SMS fixture'\n"
            f'    provider_type = {provider_id!r}\n'
            f'{declaration}'
            '    def _submit(self, number, text, values, *, authentication):\n'
            "        return 'fixture-message-id'\n",
            encoding='utf-8',
        )
        document = json.dumps(self.document).replace(_PROVIDER, provider_id)
        (plugin / 'schema.json').write_text(document, encoding='utf-8')
        locales = plugin / 'locales'
        locales.mkdir()
        if catalog:
            manifest = {'apiVersion': 1, 'id': provider_id, 'kind': 'sms', 'version': '1.0.0',
                        'capabilities': self.document['provider']['capabilities']}
            (plugin / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            return root, locales

        (root / '__init__.py').touch()
        self.enterContext(patch.object(sys, 'path', [str(root.parent), *sys.path]))
        invalidate_caches()

        def cleanup_modules():
            for name in tuple(sys.modules):
                if name == _PACKAGE or name.startswith(f'{_PACKAGE}.'):
                    sys.modules.pop(name)
            invalidate_caches()

        self.addCleanup(cleanup_modules)
        return root, locales

    def write_locale(self, directory, language, messages):
        (directory / f'{language}.json').write_text(json.dumps(messages), encoding='utf-8')

    def test_new_sms_plugin_catalog_applies_its_schema_without_python_field_registration(self):
        from apps.control.schema_fields import describe_schema_fields
        from utils import plugins
        from utils.sms import factory

        root, locales = self.install_plugin(catalog=True)
        self.write_locale(locales, 'en', {f'field.{_SECTION}.sender.label': 'Registered SMS sender'})
        broken = 'broken_sms_fixture'
        _, broken_locales = self.install_plugin(catalog=True, provider_id=broken)
        bad_source = broken_locales.parent / 'schema.json'
        bad_document = json.loads(bad_source.read_text(encoding='utf-8'))
        properties = bad_document['dataSchema']['properties']['sms']['properties'][broken]['properties']
        properties['token']['minLength'] = 'invalid-size'
        bad_source.write_text(json.dumps(bad_document), encoding='utf-8')
        self.config._config['sms'][broken] = {'token': 'fixture-credential'}
        with patch.object(plugins, 'ROOT', root), patch.dict(SMSFactory._providers), patch.dict(SMSFactory.rejected):
            factory._register_builtin_providers()
            self.assertNotIn(broken, SMSFactory._providers)
            self.assertIn(broken, SMSFactory.rejected)
            self.assertNotIn('invalid-size', SMSFactory.rejected[broken])
            with self.assertRaisesRegex(ConfigurationError, 'sms.provider'):
                validate_sms_provider(self.config, 'verification', provider_name=broken)
            provider = SMSFactory.create_provider(_PROVIDER, capability='verification')
            provider.config = self.config
            self.assertEqual(provider.send_verification_code('+12065550128', '654321'),
                             (True, 'fixture-message-id'))
            self.assertEqual(type(provider).__plugin__.path, locales.parent)
            self.assertEqual(sms_setup_references(_PROVIDER, provider.config_extension), {
                'sender': ('SSPP_SMS_SCHEMA_SMS_FIXTURE_SENDER', False),
                'token': ('SSPP_SMS_SCHEMA_SMS_FIXTURE_TOKEN', False),
                'weight': ('SSPP_SMS_SCHEMA_SMS_FIXTURE_WEIGHT', True),
            })
            with patch.dict(self.values, {'weight': 1}):
                with self.assertRaisesRegex(ConfigurationError, f'{_SECTION}.weight'):
                    validate_sms_provider(self.config, 'verification')
            with override('en'):
                result = describe_schema_fields(yaml.safe_dump(self.config.to_dict()), self.config)
            self.assertEqual(result['uiSchema']['fields'][f'{_SECTION}.sender']['label'], 'Registered SMS sender')
            self.assertTrue(result['dataSchema']['properties'][f'{_SECTION}.token']['writeOnly'])
            self.assertFalse(any(path.startswith(f'sms.{broken}.') for path in result['dataSchema']['properties']))
            self.assertNotIn(self.values['token'], json.dumps(result))

    def test_required_config_cannot_omit_its_ui_declaration(self):
        group = self.document['dataSchema']['properties']['sms']['properties'][_PROVIDER]
        group['allOf'] = [{'required': ['weight']}]
        self.document['uiSchema']['fields'].pop(f'{_SECTION}.weight')
        with self.assertRaisesRegex(ValueError, 'required SMS field must have a UI field declaration'):
            self.load_extension()

    def test_verification_template_cannot_reference_an_undeclared_field_or_a_credential(self):
        for name in ('not_declared', 'token'):
            with self.subTest(field=name):
                self.document['provider']['verification_template_field'] = name
                with self.assertRaisesRegex(ValueError, 'verification template must refer to a declared public field'):
                    self.load_extension()

    def test_inactive_sms_section_can_be_repaired_before_enablement(self):
        from utils.config import get_config
        from utils.config.django_runtime import build_runtime_settings

        config = ConfigManager()
        config._config = deepcopy(get_config().to_dict())
        config._config['sms'].update(provider='twilio', enabled=False, twilio={
            'account_sid': False, 'api_key_sid': 'SK' + '2' * 32,
            'api_key_secret': 'fixture-only-key', 'messaging_service_sid': 'MG' + '3' * 32,
        })
        build_runtime_settings(config, {'APP_ENV': 'dev'})
        fields = {row['path']: row for row in describe_managed_fields(config)}
        self.assertEqual(fields['sms.twilio.account_sid']['status'], 'invalid')
        self.assertIsNone(fields['sms.twilio.api_key_secret']['value'])
        config._config['sms']['enabled'] = True
        with self.assertRaisesRegex(ConfigurationError, r'sms\.twilio\.account_sid'):
            build_runtime_settings(config, {'APP_ENV': 'dev'})

    def test_write_only_targets_may_chain_but_cannot_escape_the_provider_or_cycle(self):
        group = self.document['dataSchema']['properties']['sms']['properties'][_PROVIDER]
        group['properties']['second_token'] = {'type': 'string', 'writeOnly': True}
        fields = self.document['uiSchema']['fields']
        fields[f'{_SECTION}.second_token'] = {
            'label': 'Second credential', 'kind': 'text', 'credential_targets': [f'{_SECTION}.token'],
        }
        extension = self.load_extension()
        second = next(field for field in extension.project_fields(self.config) if field.path.endswith('.second_token'))
        self.assertEqual(second.credential_targets, (f'{_SECTION}.token',))
        fields[f'{_SECTION}.token']['credential_targets'] = [f'{_SECTION}.second_token']
        with self.assertRaisesRegex(ValueError, 'form a cycle'):
            self.load_extension()
        fields[f'{_SECTION}.token']['credential_targets'] = ['sms.somewhere_else.sender']
        with self.assertRaisesRegex(ValueError, 'in their provider section'):
            self.load_extension()

    def test_schema_values_supply_public_defaults_and_allow_an_optional_empty_credential(self):
        group = self.document['dataSchema']['properties']['sms']['properties'][_PROVIDER]
        group['properties']['weight']['default'] = 7
        group['properties']['optional_token'] = {'type': 'string', 'writeOnly': True}
        self.document['uiSchema']['fields'][f'{_SECTION}.optional_token'] = {'label': 'Optional key', 'kind': 'text'}
        self.values.pop('weight')
        self.values['optional_token'] = ''
        with patch.dict(SMSFactory._providers):
            class Provider(NetworkSMSProvider):
                provider_name = 'Fixture'
                provider_type = _PROVIDER
                config_extension = self.load_extension()

                def _submit(self, number, text, values, *, authentication):
                    raise AssertionError('The configuration test does not send messages.')

            SMSFactory.register_provider(_PROVIDER, Provider)
            self.assertEqual(sms_provider_values(self.config, _PROVIDER), {**self.values, 'weight': 7})
            with patch.dict(self.values, {'token': ''}):
                with self.assertRaisesRegex(ConfigurationError, f'{_SECTION}.token'):
                    sms_provider_values(self.config, _PROVIDER)

    def test_installed_package_owns_its_schema_and_language_packs(self):
        from apps.control.config_text import field_choices, field_help, field_label
        from apps.control.presentation import group_label
        from apps.control.schema_fields import describe_schema_fields

        properties = self.document['dataSchema']['properties']['sms']['properties'][_PROVIDER]['properties']
        properties['mode'] = {'type': 'string', 'enum': ['normal']}
        self.document['uiSchema']['fields'][f'{_SECTION}.mode'] = {
            'label': 'Delivery mode', 'kind': 'choice', 'choices': [['normal', 'Normal']],
            'choiceKeys': {'normal': 'delivery.normal'},
        }
        self.values['mode'] = 'normal'
        _, locales = self.install_plugin()
        self.write_locale(locales, 'en', {
            'module.label': 'SMS partner', 'group.title': 'SMS partner settings',
            f'field.{_SECTION}.sender.label': 'Sender ID',
            f'field.{_SECTION}.sender.help': 'Use the registered sender ID.',
            'delivery.normal': 'Standard delivery',
        })
        self.write_locale(locales, 'zh-hans', {
            'module.label': '短信合作方', 'group.title': '短信合作方设置',
            f'field.{_SECTION}.sender.label': '发件标识', f'field.{_SECTION}.token.label': '发件令牌',
        })
        self.write_locale(locales, 'de', {f'field.{_SECTION}.sender.label': 'Absenderkennung'})
        (locales / 'unregistered.json').write_text('invalid JSON', encoding='utf-8')

        with patch('utils.i18n.LANGUAGES', [('zh-hans', '简体中文'), ('en', 'English'), ('de', 'Deutsch')]):
            provider_class = dict(discover_provider_classes(_PACKAGE, BaseSMSProvider))[_PROVIDER]
        with patch.dict(SMSFactory._providers):
            SMSFactory.register_provider(_PROVIDER, provider_class)
            provider = SMSFactory.create_provider(_PROVIDER, capability='verification')
            provider.config = self.config
            self.assertEqual(provider.send_verification_code('+12065550128', '654321'),
                             (True, 'fixture-message-id'))
            rows = {row['path']: row for row in describe_managed_fields(self.config)}
            sender, token, mode = (rows[f'{_SECTION}.{name}'] for name in ('sender', 'token', 'mode'))
            self.assertIsNone(token['value'])
            for language, expected, group in (
                ('en', 'Sender ID', 'SMS partner settings'),
                ('zh-hans', '发件标识', '短信合作方设置'),
                ('de', 'Absenderkennung', 'SMS partner settings'),
            ):
                with self.subTest(language=language), override(language):
                    self.assertEqual(field_label(sender), expected)
                    self.assertEqual(field_help(sender), 'Use the registered sender ID.')
                    self.assertEqual(dict(field_choices(mode))['normal'], 'Standard delivery')
                    self.assertIn(group, group_label(sender))
                    projected = describe_schema_fields(yaml.safe_dump(self.config.to_dict()), self.config)
                    self.assertEqual(projected['uiSchema']['fields'][sender['path']]['label'], expected)
                    native_group = next(item for item in projected['uiSchema']['groups'] if sender['path'] in item['fields'])
                    self.assertIn(group, native_group['label'])
                    self.assertNotIn(self.values['token'], json.dumps(projected))
            with override('en'):
                self.assertEqual(field_label(token), 'SMS credential')
            with override('zh-hans'):
                self.assertEqual(field_label(token), '发件令牌')
                self.assertEqual(dict(field_choices(rows['sms.provider']))[_PROVIDER], '短信合作方')

    def test_discovery_preserves_flat_modules_and_rejects_duplicate_provider_ids(self):
        root, _ = self.install_plugin()
        support = root / 'support'
        support.mkdir()
        (support / '__init__.py').write_text('raise AssertionError("Module without provider.py was loaded")\n',
                                             encoding='utf-8')
        (root / 'legacy_provider.py').write_text(
            'from utils.sms.providers._network import NetworkSMSProvider\n'
            'class LegacyProvider(NetworkSMSProvider):\n'
            "    provider_name = 'Legacy SMS'\n"
            "    provider_type = 'legacy'\n"
            '    def _submit(self, number, text, values, *, authentication):\n'
            "        return 'legacy-message-id'\n",
            encoding='utf-8',
        )
        self.assertEqual(set(dict(discover_provider_classes(_PACKAGE, BaseSMSProvider))), {_PROVIDER, 'legacy'})
        source = (root / 'legacy_provider.py').read_text(encoding='utf-8').replace("'legacy'", repr(_PROVIDER))
        (root / f'{_PROVIDER}_provider.py').write_text(source, encoding='utf-8')
        invalidate_caches()
        rejected = []
        providers = dict(discover_provider_classes(_PACKAGE, BaseSMSProvider, on_error=rejected.append))
        self.assertEqual(set(providers), {'legacy'})
        self.assertEqual(rejected, [_PROVIDER])

    def test_configuration_and_oauth_extensions_share_language_lookup(self):
        from apps.control.config_text import field_label

        _, locales = self.install_plugin()
        self.write_locale(locales, 'en', {
            'field.extensions.example.region.label': 'Configuration region',
            'field.oauth_providers.example.region.label': 'Sign-in region',
        })
        source = locales.parent / 'provider.py'
        for scope, extension_type, text in (
            ('extensions.example', ConfigExtension, 'Configuration region'),
            ('oauth_providers.example', LoginCredentials, 'Sign-in region'),
        ):
            extension = localize_extension(extension_type('Example', realm_fields=(ManagedField('region', '区域'),)),
                                           source=source, section=scope)
            field, = extension_fields(f'realms.research.{scope}', extension, extension.realm_fields)
            with self.subTest(scope=scope), override('en'):
                self.assertEqual(field_label(field_ui_schema(field)), text)

    def test_flat_provider_uses_only_its_own_language_directory(self):
        from apps.control.config_text import field_label

        sibling = self.source.with_name(f'{_PROVIDER}_provider.locales')
        sibling.mkdir()
        self.write_locale(sibling, 'en', {f'field.{_SECTION}.sender.label': 'Flat adapter sender'})
        other = self.source.with_name('locales')
        other.mkdir()
        self.write_locale(other, 'en', {f'field.{_SECTION}.sender.label': 'Unrelated sender'})
        extension = self.load_extension()
        sender, *_ = extension_fields(_SECTION, extension, extension.fields)
        with override('en'):
            self.assertEqual(field_label(field_ui_schema(sender)), 'Flat adapter sender')

    def test_extension_registers_and_reuses_schema_for_setup_and_ui(self):
        extension = self.load_extension()

        class SchemaSMSProvider(NetworkSMSProvider):
            provider_name = 'Schema SMS fixture'
            provider_type = _PROVIDER
            config_extension = extension

            def _submit(self, number, text, values, *, authentication):
                self.submitted = (number, values, authentication)
                return 'fixture-message-id'

        with patch.dict(SMSFactory._providers):
            SMSFactory.register_provider(_PROVIDER, SchemaSMSProvider)
            self.assertEqual(validate_sms_provider(self.config, 'recovery').credential_targets, ('sender',))
            fields = {field.path: field for field in managed_fields(self.config)}
            sms_credential = fields[f'{_SECTION}.token']
            self.assertEqual(sms_credential.credential_targets, (f'{_SECTION}.sender',))
            self.assertTrue(sms_credential.required_on_target_change)
            hints = field_ui_schema(sms_credential)
            self.assertEqual(hints['ui:widget'], 'password')
            self.assertEqual(hints['visibleWhen'], {'path': 'sms.provider', 'equals': _PROVIDER})
            self.assertEqual(sms_setup_references(_PROVIDER, extension)['weight'],
                             ('SSPP_SMS_SCHEMA_SMS_FIXTURE_WEIGHT', True))
            self.assertFalse(sms_setup_references(_PROVIDER, extension)['token'][1])
            provider = SMSFactory.create_provider(_PROVIDER, capability='verification')
            provider.config = self.config
            self.assertEqual(provider.send_verification_code('+12065550128', '654321'), (True, 'fixture-message-id'))
            self.assertEqual(provider.submitted, ('+12065550128', self.values, True))

            schema = build_config_schema(allow_environment=False)
            sender = schema['properties']['sms']['properties'][_PROVIDER]['properties']['sender']
            self.assertEqual(sender['pattern'], r'^sender-[0-9]+(?![\s\S])')
            self.assertNotIn(self.values['token'], json.dumps(schema))

    def test_selection_and_sends_use_required_and_exact_field_rules(self):
        extension = self.load_extension()
        for key, value in (('sender', 'sender-707\n'), ('weight', 51), ('weight', 1.0), ('token', '')):
            with self.subTest(key=key), patch.dict(self.values, {key: value}):
                field = next(field for field in extension.fields if field.path == key)
                self.assertFalse(validate_field(field, value))
                with self.assertRaises(ConfigurationError) as raised:
                    extension.validate(self.config, _SECTION, capability='verification')
                self.assertEqual(raised.exception.field, f'{_SECTION}.{key}')

        self.values.pop('token')
        self.assertIsNone(extension.validate(self.config, _SECTION))
        with self.assertRaises(ConfigurationError) as raised:
            extension.validate(self.config, _SECTION, capability='recovery')
        self.assertEqual(raised.exception.field, f'{_SECTION}.token')
        self.assertNotIn('fixture-credential', str(raised.exception))

    def test_rejects_unbound_secret_or_secret_default(self):
        with patch.dict(self.document['provider'], {'credential_targets': ['token']}):
            with self.assertRaisesRegex(ValueError, 'bound to declared public fields'):
                self.load_extension()
        field = self.document['dataSchema']['properties']['sms']['properties'][_PROVIDER]['properties']['token']
        with patch.dict(field, {'default': 'fixture-key'}):
            with self.assertRaisesRegex(ValueError, 'cannot have a default'):
                self.load_extension()
        self.document['uiSchema']['fields'].pop(f'{_SECTION}.token')
        with self.assertRaisesRegex(ValueError, 'must have a UI field declaration'):
            self.load_extension()

    def test_twilio_uses_its_schema_to_reject_an_invalid_sender_target_before_network(self):
        from utils.sms.providers.twilio_provider import TwilioSMSProvider

        provider = TwilioSMSProvider()
        provider.config = self.config
        options = {'account_sid': 'AC' + '1' * 32, 'api_key_sid': 'SK' + '2' * 32,
                   'api_key_secret': 'test-credential', 'messaging_service_sid': 'MG' + '3' * 32}
        self.config._config['sms']['twilio'] = options
        provider.validate_config()
        with patch.dict(options, {'account_sid': options['account_sid'] + '\n'}):
            with patch('requests.post') as submit:
                self.assertFalse(provider.send_verification_code('+12065550128', '654321')[0])
            submit.assert_not_called()
