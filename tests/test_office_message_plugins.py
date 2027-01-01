import json
import re
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase
from django.utils.translation import override

from apps.control.schema_fields import describe_schema_fields
from apps.password_manager.office_notifications import (
    OfficeChannel, OfficeMessageAdapter, OfficeMessageExtension, notice_channel_labels, office_message_adapters,
    office_message_rejections, validate_office_notifications,
)
from utils import plugins
from utils.config.approval_notices import approval_notice_choices, validate_approval_notices
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.extensions import validate_extension_destination_changes
from utils.config.managed import ManagedField, describe_managed_fields, managed_fields, merge_overrides
from utils.config.schema_manifest import DRAFT7
from utils.plugins import Plugin


_EXTENSION = OfficeMessageExtension(
    label='Fixture', capabilities=frozenset({'expiry'}), recipient_pattern=re.compile(r'person'),
    credential_fields=(ManagedField('application', 'Application'),), scope_fields=('application',),
)
_PLUGIN_SOURCE = """
import re

from apps.password_manager.office_notifications import OfficeMessageAdapter, OfficeMessageExtension


class FixtureAdapter(OfficeMessageAdapter):
    message_extension = OfficeMessageExtension(recipient_pattern=re.compile('person'))

    def deliver(self, recipient, message):
        return 'accepted', ''
"""


class _LegacyAdapter(OfficeMessageAdapter):
    message_extension = _EXTENSION

    def deliver(self, recipient, message):
        return 'accepted', ''


class _PluginAdapter(_LegacyAdapter):
    message_extension = _EXTENSION


class _InconsistentAdapter(_LegacyAdapter):
    message_extension = _EXTENSION


class OfficeMessagePluginRegistrationTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        office_message_adapters.cache_clear()
        self.addCleanup(office_message_adapters.cache_clear)

    def package(self, name, capabilities, *, mutate=None, provider=None):
        section = f'notifications.office.{name}'
        path = self.root / 'notifications' / name
        path.mkdir(parents=True)
        manifest = {'apiVersion': 1, 'kind': 'notifications', 'id': name, 'version': '1.0.0',
                    'capabilities': list(capabilities), 'label': 'Fixture'}
        rules = {
            'recipient_attribute': {'type': 'string', 'maxLength': 64, 'default': ''},
            'application': {'type': 'string', 'default': ''},
        }
        fields = {f'{section}.recipient_attribute': {'kind': 'text', 'label': 'Recipient attribute'},
                  f'{section}.application': {'kind': 'text', 'label': 'Application'}}
        if mutate:
            mutate(rules, fields, section)
        group = {'type': 'object', 'properties': rules}
        schema = {
            'id': section,
            'dataSchema': {
                '$schema': DRAFT7, 'type': 'object', 'properties': {
                    'notifications': {'type': 'object', 'properties': {
                        'office': {'type': 'object', 'properties': {name: group}},
                    }},
                },
            },
            'uiSchema': {'fields': fields},
            'provider': {} if any(rule.get('writeOnly') for rule in rules.values())
            else {'identity_fields': ['application']},
        }
        (path / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        (path / 'schema.json').write_text(json.dumps(schema), encoding='utf-8')
        if provider is not None:
            (path / 'provider.py').write_text(provider, encoding='utf-8')
        return Plugin(name, 'notifications', path, manifest)

    def test_file_plugins_take_precedence_and_keep_unrelated_legacy_providers(self):
        migrated = self.package('migrated', ('expiry',))
        mismatch = self.package('mismatch', ('operation',))

        def plugins(kind, base, failed):
            self.assertEqual(kind, 'notifications')
            self.assertIs(base, OfficeMessageAdapter)
            failed('broken')
            return [('migrated', _PluginAdapter), ('mismatch', _InconsistentAdapter)]

        def legacy(package, base, *, on_error, exclude):
            self.assertEqual(package, 'apps.password_manager.office_message_providers')
            self.assertIs(base, OfficeMessageAdapter)
            self.assertEqual(set(exclude), {'migrated', 'mismatch', 'broken'})
            return [('legacy', _LegacyAdapter)]

        self.assertEqual(office_message_adapters.cache_info().currsize, 0)
        with (patch.object(_PluginAdapter, '__plugin__', migrated, create=True),
              patch.object(_PluginAdapter, 'message_extension', _EXTENSION),
              patch.object(_InconsistentAdapter, '__plugin__', mismatch, create=True),
              patch('utils.plugins.provider_classes', side_effect=plugins),
              patch('apps.password_manager.office_notifications.discover_provider_classes', side_effect=legacy)):
            self.assertEqual(office_message_adapters(), {'migrated': _PluginAdapter, 'legacy': _LegacyAdapter})
            self.assertEqual(set(office_message_rejections()), {'broken', 'mismatch'})
        self.assertEqual(office_message_adapters.cache_info().currsize, 1)

    def test_approval_requires_a_manifest_and_a_synchronous_callback(self):
        extension = replace(_EXTENSION, capabilities=frozenset({'approval'}))

        class ApprovalPlugin(_PluginAdapter):
            message_extension = extension

            def deliver_approval(self, recipient, message, label, url):
                return 'accepted', ''

        class MissingCallback(_PluginAdapter):
            message_extension = extension

        class AsyncCallback(ApprovalPlugin):
            message_extension = extension

            async def deliver_approval(self, recipient, message, label, url):
                raise AssertionError('registration must not invoke the callback')

        class WrongSignature(ApprovalPlugin):
            message_extension = extension

            def deliver_approval(self, recipient, message, url):
                raise AssertionError('registration must not invoke the callback')

        class LegacyApproval(ApprovalPlugin):
            __plugin__ = None
            message_extension = extension

        plugins = [('approver', ApprovalPlugin), ('missing', MissingCallback), ('async_callback', AsyncCallback),
                   ('wrong', WrongSignature), ('expiry_only', _PluginAdapter)]
        for name, implementation in plugins:
            manifest = self.package(name, ('expiry' if name == 'expiry_only' else 'approval',))
            self.enterContext(patch.object(implementation, '__plugin__', manifest, create=True))
        self.enterContext(patch.object(_PluginAdapter, 'message_extension', _EXTENSION))
        config = ConfigManager()
        config._config = {'notifications': {
            'approvals': {'reviewers': ['reviewer'], 'channels': ['approver']},
            'office': {'approver': {'recipient_attribute': 'officeMemberId', 'application': 'personal-app'}},
        }}
        with (patch('utils.plugins.provider_classes', return_value=plugins),
              patch('apps.password_manager.office_notifications.discover_provider_classes',
                    return_value=[('legacy_approval', LegacyApproval)])):
            self.assertEqual(approval_notice_choices(), (('approver', 'Fixture'),))
            self.assertEqual(set(office_message_rejections()), {'missing', 'async_callback', 'wrong', 'legacy_approval'})
            reviewers, channels = validate_approval_notices(config, 'default')
            self.assertEqual(reviewers, ['reviewer'])
            self.assertEqual(channels[0].delivery_identity('person'), ('application=personal-app', 'person'))

    def test_approval_recipient_collation_is_declared_by_the_channel(self):
        member_id = 'AAAAAAAA-FFFF-4444-8888-AAAAAAAAAAAA'
        lower = member_id.lower()
        teams = OfficeChannel('teams', 'member', {})
        self.assertEqual(teams.approval_recipient_forms(member_id), (lower, (member_id, lower, member_id)))
        self.assertEqual(teams.approval_recipient_forms('a:conversation'), (None, ()))
        slack = OfficeChannel('slack', 'member', {})
        self.assertEqual(slack.approval_recipient_forms('U12345'), ('U12345', ('U12345',)))

    def test_expiry_fallback_preserves_the_existing_builtin_priority(self):
        names = list(notice_channel_labels('expiry'))
        self.assertEqual(names[:5], ['email', 'sms', 'wework', 'ding', 'feishu'])
        self.assertEqual(names[5:], sorted(names[5:]))

    def test_schema_only_fields_project_to_both_forms_and_reach_the_adapter(self):
        def fields(properties, ui, section):
            properties['token'] = {'type': 'string', 'minLength': 4, 'writeOnly': True}
            properties['options'] = {'type': 'object', 'properties': {'repeat': {'type': 'integer'}}}
            ui[f'{section}.token'] = {'label': 'Credential', 'kind': 'text', 'secret': True,
                                     'required_on_target_change': True,
                                     'credential_targets': [f'{section}.application']}
            ui[f'{section}.options'] = {'label': 'Options', 'kind': 'json'}

        package = self.package('example', ('expiry',), mutate=fields, provider=_PLUGIN_SOURCE)
        locales = package.path / 'locales'
        locales.mkdir()
        (locales / 'en.json').write_text(json.dumps({
            'field.notifications.office.example.options.label': 'Automation options',
        }), encoding='utf-8')
        self.enterContext(patch.object(plugins, 'ROOT', self.root))
        self.enterContext(patch('apps.password_manager.office_notifications.discover_provider_classes',
                                return_value=[]))
        config = ConfigManager()
        config._config = {'notifications': {'office': {
            'expiry': {'enabled': True},
            'example': {'recipient_attribute': 'customMemberId', 'application': 'application-a',
                        'token': 'private-fixture-token', 'options': {'repeat': 2}},
        }}}
        section = 'notifications.office.example'
        with override('en'):
            managed = {field['path']: field for field in describe_managed_fields(config)}
            native = describe_schema_fields(config.to_dict(), config)
            self.assertEqual(native['uiSchema']['fields'][f'{section}.options']['label'], 'Automation options')
        self.assertEqual(managed[f'{section}.options']['value'], {'repeat': 2})
        self.assertEqual(native['data'][f'{section}.options'], {'repeat': 2})
        self.assertIsNone(managed[f'{section}.token']['value'])
        self.assertNotIn(f'{section}.token', native['data'])

        overrides = {f'{section}.application': 'application-b'}
        changed = merge_overrides(config, overrides)
        with self.assertRaisesMessage(ConfigurationError, f'{section}.token'):
            validate_extension_destination_changes(config, changed, overrides, managed_fields(config))
        overrides[f'{section}.token'] = 'replacement-fixture-token'
        changed = merge_overrides(config, overrides)
        validate_extension_destination_changes(config, changed, overrides, managed_fields(config))

        _, channels = validate_office_notifications(config, 'default')
        self.assertEqual(channels[0].delivery_identity('person'), ('application=application-a', 'person'))
        self.assertEqual(channels[0].credentials['options'], {'repeat': 2})
        with self.assertRaisesMessage(ConfigurationError, f'{section}.options'):
            invalid = merge_overrides(config, {})
            invalid._config['notifications']['office']['example']['options'] = {'repeat': 'invalid'}
            validate_office_notifications(invalid, 'default')

    def test_schema_with_unsafe_credential_declaration_only_disables_that_plugin(self):
        def fields(properties, ui, section):
            properties['token'] = {'type': 'string', 'writeOnly': True}
            ui[f'{section}.token'] = {'label': 'Credential', 'kind': 'text',
                                     'credential_targets': ['oauth_providers.oidc.client_id'],
                                     'required_on_target_change': True}

        def nested_secret(properties, ui, section):
            properties['options'] = {'type': 'object', 'properties': {'secret': {'type': 'string', 'writeOnly': True}}}
            ui[f'{section}.options'] = {'label': 'Options', 'kind': 'json'}

        self.package('healthy', ('expiry',), provider=_PLUGIN_SOURCE)
        self.package('outside', ('expiry',), mutate=fields, provider=_PLUGIN_SOURCE)
        self.package('nested', ('expiry',), mutate=nested_secret, provider=_PLUGIN_SOURCE)
        self.enterContext(patch.object(plugins, 'ROOT', self.root))
        with patch('apps.password_manager.office_notifications.discover_provider_classes', return_value=[]):
            self.assertEqual(list(office_message_adapters()), ['healthy'])
            self.assertEqual(set(office_message_rejections()), {'outside', 'nested'})
