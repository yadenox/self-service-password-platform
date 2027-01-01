import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from django.utils.translation import override

from apps.control.config_text import builtin_adapter, field_choices, field_help, field_label, oauth_label
from apps.control.config_reference import display_field_hint
from apps.control.presentation import group_label
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.extensions import ConfigExtension
from utils.config.login import login_fields, validate_login
from utils.config.managed import ManagedField, describe_managed_fields
from utils.config.provider_locale import localize_extension
from utils.config.schema_catalog import field_ui_schema
from utils.config.schema_i18n import (
    LOCALE_ROOT, _installed_messages, check_locale_coverage, check_plugin_locale_coverage, load_messages,
    localized_message, schema_field_text, schema_text,
)
from utils.config.schema_manifest import check_plugin_schema, module_locale_path, schema_manifest
from utils.plugins import discover
from utils.oauth.factory import OAuthFactory


class SchemaLocaleTests(SimpleTestCase):
    def test_login_options_and_button_help_follow_the_registered_providers(self):
        default = OAuthFactory.provider_class('oidc')
        login = replace(default.login, label='合作伙伴登录', admin_label='')
        extension = ConfigExtension('合作伙伴登录', _localized_label={'zh-hans': '合作伙伴登录', 'en': 'Partner sign-in'})
        added = type('RegisteredProvider', (), {'login': login, 'config_extension': extension})
        with patch.object(OAuthFactory, '_providers', {'oidc': default, 'partner': added}):
            rows = {field.path: field_ui_schema(field) for field in login_fields()}
            self.assertNotIn('login.labels.ding', rows)
            self.assertEqual({path for path in rows if path.startswith('login.labels.')}, {
                'login.labels.directory', 'login.labels.oidc', 'login.labels.partner',
            })
            self.assertEqual({key for key, _ in rows['login.primary']['choices']}, {'auto', 'directory', 'oidc', 'partner'})
            for language, name in (('zh-hans', '合作伙伴登录'), ('en', 'Partner sign-in')):
                with self.subTest(language=language), override(language):
                    self.assertEqual(dict(field_choices(rows['login.primary']))['partner'], name)
                    button = rows['login.labels.partner']
                    self.assertIn(name, field_label(button))
                    self.assertIn(name, field_help(button))
                    self.assertEqual(field_label({**button, 'label': 'Site label'}), 'Site label')
                    self.assertEqual(field_help({**button, 'help_text': 'Site help'}), 'Site help')
                    for help_text in (field_help(rows['login.order']), display_field_hint(rows['login.order'])):
                        self.assertIn('partner', help_text)
                        self.assertNotIn('ding', help_text)
            with override('en'):
                self.assertEqual(dict(field_choices(rows['login.primary']))['oidc'], 'Enterprise single sign-on')
                self.assertEqual(field_help(rows['login.labels.oidc']), 'Leave blank to use “Enterprise single sign-on”.')

            config = ConfigManager()
            config._config = {'login': {'primary': 'partner', 'order': ['partner', 'directory'],
                                        'labels': {'partner': 'Partner', 'directory': 'Work'}}}
            validate_login(config)
            config._config['login']['labels']['ding'] = 'Removed'
            with self.assertRaises(ConfigurationError) as error:
                validate_login(config)
            self.assertEqual(error.exception.field, 'login.labels.ding')

    def test_both_bundled_languages_cover_the_manifest_and_the_field_declarations(self):
        check_locale_coverage()
        manifest = schema_manifest()
        for entry in (*manifest['categories'], *manifest['modules']):
            for language in ('zh-hans', 'en'):
                with self.subTest(key=entry['labelKey'], language=language):
                    self.assertTrue(schema_text('common', entry['labelKey'], language=language))
        self.assertEqual(schema_text('common', 'category.directory', language='en'), 'Directory services')
        self.assertEqual(schema_text('common', 'category.authentication', language='zh-hans'), '身份认证')

    def test_twilio_owns_its_field_and_module_translations(self):
        for language in ('en', 'zh-hans'):
            with self.subTest(language=language):
                path = module_locale_path('sms.twilio', language)
                self.assertEqual(path.parent.parent.name, 'twilio')
                messages = load_messages(path)
                key = 'field.sms.twilio.api_key_secret.label'
                self.assertEqual(schema_field_text('sms.twilio.api_key_secret', 'label', language=language),
                                 messages[key])
                self.assertEqual(schema_text('common', 'module.sms.twilio', language=language),
                                 messages['module.sms.twilio'])

    def test_adapter_translation_uses_registration_metadata(self):
        plugin = next(item for item in discover('sms') if item.id == 'twilio')
        packaged = type('PackagedAdapter', (), {'__module__': 'custom.entrypoint', '__plugin__': plugin})
        legacy = type('UnregisteredAdapter', (), {'__module__': 'utils.sms.providers.twilio_provider'})
        with patch('apps.control.config_text._providers', return_value={'twilio': packaged, 'other': packaged}):
            self.assertTrue(builtin_adapter('sms', 'twilio'))
            self.assertFalse(builtin_adapter('sms', 'other'))
        with patch('apps.control.config_text._providers', return_value={'twilio': legacy}):
            self.assertFalse(builtin_adapter('sms', 'twilio'))

    def test_deployment_only_saml_metadata_translates_from_its_package(self):
        from utils.oauth import OAuthFactory

        login = OAuthFactory.login_for('saml')
        with override('en'):
            self.assertEqual(oauth_label('saml', login.mapping_label), 'SAML directory binding')
            attribute = next(field for field in login.required if field.name == 'directory_attribute')
            self.assertEqual(oauth_label('saml', attribute.label), 'Directory binding attribute')

    def test_plugin_locale_check_uses_only_the_selected_packages_files(self):
        source = Path(__file__).parent / 'fixtures' / 'plugins' / 'sms' / 'sequoia_relay'
        plugin = SimpleNamespace(kind='sms', id='sequoia_relay', path=source)
        document = check_plugin_schema(plugin)
        check_plugin_locale_coverage(plugin, document)
        package = Path(self.enterContext(TemporaryDirectory()))
        legacy = SimpleNamespace(kind='sms', id=plugin.id, path=package)
        legacy_document = {key: value for key, value in document.items() if key != 'manifest'}
        check_plugin_locale_coverage(legacy, legacy_document)
        locales = package / 'locales'
        locales.mkdir()
        (locales / 'en.json').write_bytes((source / 'locales' / 'en.json').read_bytes())
        with self.assertRaisesRegex(ValueError, 'Missing schema language pack'):
            check_plugin_locale_coverage(legacy, document)
        source_zh_hans = load_messages(source / 'locales' / 'zh-hans.json')
        messages = {key: value for key, value in source_zh_hans.items() if not key.endswith('.choice.primary')}
        (locales / 'zh-hans.json').write_text(json.dumps(messages), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Incomplete schema language pack'):
            check_plugin_locale_coverage(legacy, document)

    def test_manifest_requires_implicit_group_translations_in_both_checks(self):
        source = Path(__file__).parent / 'fixtures' / 'plugins' / 'sms' / 'sequoia_relay'
        plugin = SimpleNamespace(kind='sms', id='sequoia_relay', path=source)
        document = check_plugin_schema(plugin)
        definition = document['manifest']
        module = document['id']
        missing = 'field.sms.sequoia_relay.route.group'
        fixture = Path(self.enterContext(TemporaryDirectory()))
        locales = fixture / 'locales'
        locales.mkdir()
        for language in ('en', 'zh-hans'):
            messages = dict(load_messages(source / 'locales' / f'{language}.json'))
            self.assertIn(missing, messages)
            del messages[missing]
            (locales / f'{language}.json').write_text(json.dumps(messages), encoding='utf-8')
        selected = SimpleNamespace(kind=plugin.kind, id=plugin.id, path=fixture)
        with self.assertRaisesRegex(ValueError, 'route\\.group'):
            check_plugin_locale_coverage(selected, document)

        def locale_path(language, identifier):
            return (LOCALE_ROOT / language / 'common.json' if identifier == 'common'
                    else locales / f'{language}.json')

        with (patch('utils.config.schema_catalog.schema_documents', return_value={module: document}),
              patch('utils.config.schema_i18n.schema_manifest',
                    return_value={'categories': [], 'modules': [definition]}),
              patch('utils.config.schema_i18n.plugin_module_for_label', return_value=module),
              patch('utils.config.schema_i18n._locale_path', side_effect=locale_path)):
            with self.assertRaisesRegex(ValueError, 'route\\.group'):
                check_locale_coverage()

    def test_unaggregated_directory_fields_use_their_plugin_locale(self):
        package = Path(self.enterContext(TemporaryDirectory()))
        directory = package / 'locales'
        directory.mkdir()
        path = 'ldap.locale_fixture.mode'
        messages = {f'field.{path}.label': 'Connection mode', f'field.{path}.help': 'Choose a connection mode.',
                    f'field.{path}.choice.secure': 'Secure connection', f'field.{path}.group': 'Connection settings'}
        (directory / 'en.json').write_text(json.dumps(messages), encoding='utf-8')
        field = ManagedField('mode', '连接方式', kind='choice', choices=(('secure', '安全连接'),),
                             help_text='选择连接方式。', group='连接选项')
        extension = localize_extension(ConfigExtension('Fixture directory', realm_fields=(field,)),
                                       source=package / 'schema.json', section='ldap.locale_fixture')
        named = replace(extension.realm_fields[0], path=f'realms.branch.{path}')
        row = field_ui_schema(named)
        with override('en'):
            self.assertEqual(field_label(row), 'Connection mode')
            self.assertEqual(field_help(row), 'Choose a connection mode.')
            self.assertEqual(field_choices(row), (('secure', 'Secure connection'),))
            self.assertEqual(group_label({**row, 'category': 'directory', 'realm': 'branch',
                                          'module_label': '连接选项'}), 'Connection settings')

    def test_region_base_language_english_and_source_fallback(self):
        catalogs = {
            'es-mx': {'field.title': 'Título regional'},
            'es': {'field.title': 'Título'},
            'en': {'field.help': 'Instructions'},
            'zh-hans': {'field.help': '说明', 'field.note': '注意'},
        }
        self.assertEqual(localized_message(catalogs, 'field.title', language='es-MX'), 'Título regional')
        self.assertEqual(localized_message(catalogs, 'field.title', language='es-AR'), 'Título')
        self.assertEqual(localized_message(catalogs, 'field.help', language='es-AR'), 'Instructions')
        self.assertEqual(localized_message(catalogs, 'field.note', language='es-AR'), '注意')
        self.assertEqual(localized_message(catalogs, 'field.help', language='zh-CN'), '说明')
        self.assertEqual(localized_message(catalogs, 'field.unknown', language='en', fallback='Existing'), 'Existing')
        self.assertEqual(schema_text('common', 'category.notifications', language='en-US'), 'Notifications')
        self.assertIsNone(schema_text('../../locales/en/common', 'ui.realm_group', language='en'))

    def test_load_messages_rejects_malformed_duplicate_and_empty_entries(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'fixture.json'
            cases = (
                '[]', '{}', '{"field.title":""}', '{"field.title":true}',
                '{"field.title":"first","field.title":"second"}', '{"field.choice./callback":"Unsupported key"}',
            )
            for contents in cases:
                with self.subTest(contents=contents):
                    path.write_text(contents, encoding='utf-8')
                    with self.assertRaises(ValueError):
                        load_messages(path)
            path.write_text('{"field.title":"Label"}', encoding='utf-8')
            messages = load_messages(path)
            self.assertEqual(messages['field.title'], 'Label')
            with self.assertRaises(TypeError):
                messages['field.title'] = 'Replacement'

    def test_installed_language_pack_supplies_only_its_schema_translations(self):
        plugins = []
        self.addCleanup(_installed_messages.cache_clear)
        for language, label in (('fr', 'Hôte principal'), ('en', 'Ignored override')):
            path = Path(self.enterContext(TemporaryDirectory()))
            directory = path / 'schemas'
            directory.mkdir()
            (directory / 'ldap.json').write_text(json.dumps({'field.ldap.host.label': label}), encoding='utf-8')
            plugins.append(SimpleNamespace(id=language, path=path))
        with patch('utils.i18n.locale_plugins.locale_plugins', return_value=plugins):
            self.assertEqual(schema_field_text('ldap.host', 'label', language='fr-CA'), 'Hôte principal')
            self.assertEqual(schema_field_text('ldap.host', 'label', language='en'), 'Primary directory host')
            self.assertEqual(schema_field_text('ldap.port', 'label', language='fr'),
                             schema_field_text('ldap.port', 'label', language='en'))

    def test_canonical_realm_fields_and_explicit_choice_keys_keep_values_stable(self):
        with override('en'):
            self.assertEqual(schema_field_text('realms.staff.ldap.host', 'label'), 'Primary directory host')
            self.assertEqual(schema_field_text('realms.staff.directory_login', 'label'),
                             schema_field_text('auth.directory_login', 'label'))
            row = {'path': 'oauth.redirect_url_prefix', 'choices': (
                ('/resetPassword', '重置密码'), ('/unlockAccount', '解锁账号'),
            )}
            self.assertEqual(tuple(key for key, _ in field_choices(row)), ('/resetPassword', '/unlockAccount'))
            self.assertTrue(schema_field_text(row['path'], 'choice', option='/resetPassword'))

    def test_values_and_custom_labels_never_enter_gettext(self):
        custom = 'tenant-supplied marker'
        rows = {item['path']: item for item in describe_managed_fields({
            'realms': {'east': {'label': custom}}, 'branding': {'name': custom},
        })}
        with override('en'), patch('apps.control.config_text.gettext') as translate:
            app_title = rows['branding.name']
            self.assertEqual(field_label(app_title), 'Service name')
            self.assertEqual(app_title['value'], custom)
            self.assertEqual(field_label({**app_title, 'label': custom}), custom)
            self.assertEqual(field_help({**app_title, 'help_text': custom}), custom)
            self.assertEqual(field_choices(rows['approvals.realms']), (('east', custom),))
            self.assertEqual(field_choices({'path': 'login.primary', 'choices': (('oidc', custom),)}), (('oidc', custom),))
            plugin = {**app_title, 'path': 'extensions.fixture.title', 'label': custom}
            self.assertEqual(field_label(plugin), custom)
            translate.assert_not_called()
        with override('en'), patch('apps.control.presentation.gettext') as translate:
            self.assertEqual(group_label(rows['realms.east.ldap.host']), 'Directory realm east · Connection settings')
            self.assertEqual(group_label({
                **rows['realms.east.ldap.host'], 'path': 'extensions.fixture.host',
                'category': 'extensions', 'module_label': custom,
            }), custom)
            translate.assert_not_called()
