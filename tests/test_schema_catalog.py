import json
from pathlib import Path
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase
from jsonschema import Draft7Validator

from utils.config.managed import ManagedField, _typed, managed_fields
from utils.config.schema_catalog import (
    DRAFT7, field_from_declaration, field_schema, field_ui_schema, schema_documents, validate_field,
)


class SchemaCatalogTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sample = Path(__file__).resolve().parents[1] / 'conf' / 'config.yaml.example'
        cls.fields = {field.path: field for field in managed_fields(yaml.safe_load(sample.read_text(encoding='utf-8')))}

    def test_every_builtin_field_uses_the_catalog(self):
        self.assertGreaterEqual(len(self.fields), 292)
        for path, field in self.fields.items():
            with self.subTest(path=path):
                self.assertIsNotNone(field._data_schema)
                Draft7Validator.check_schema(field_schema(field))

    def test_twilio_schema_preserves_credential_formats(self):
        hexadecimal = '0123456789aBcDeF' * 2
        for field_name, prefix in (
            ('account_sid', 'AC'), ('api_key_sid', 'SK'), ('messaging_service_sid', 'MG'),
        ):
            field = self.fields[f'sms.twilio.{field_name}']
            sid = prefix + hexadecimal
            self.assertTrue(validate_field(field, sid))
            for value in (prefix.lower() + hexadecimal, prefix + 'g' * 32, sid[:-1], sid + '0', sid + '\n', 34):
                with self.subTest(field=field_name, value=value):
                    self.assertFalse(validate_field(field, value))

        secret = self.fields['sms.twilio.api_key_secret']
        for value in ('!', '~' * 128):
            self.assertTrue(validate_field(secret, value))
        for value in ('', 'a b', 'a\n', 'é', '~' * 129, None):
            with self.subTest(field='api_key_secret', value=value):
                self.assertFalse(validate_field(secret, value))

    def test_builtin_fields_keep_directory_and_password_policy_validation(self):
        base_dn = self.fields['ldap.base_dn']
        self.assertTrue(validate_field(base_dn, ''))
        self.assertTrue(validate_field(base_dn, 'ou=staff,dc=example,dc=invalid'))
        self.assertFalse(validate_field(base_dn, 'not-a-dn'))

        patterns = self.fields['password_policy.forbidden_patterns']
        self.assertTrue(validate_field(patterns, ['example']))
        self.assertFalse(validate_field(patterns, ['  ']))
        self.assertFalse(validate_field(patterns, ['example'] * 201))

    def test_module_document_uses_native_paths_and_omits_secret_defaults(self):
        documents = schema_documents()
        appearance = documents['appearance']
        self.assertEqual(appearance['dataSchema']['$schema'], DRAFT7)
        properties = appearance['dataSchema']['properties']['branding']['properties']
        self.assertEqual(properties['name']['maxLength'], 120)
        self.assertEqual(appearance['uiSchema']['fields']['branding.name']['kind'], 'text')
        for field in self.fields.values():
            if field.secret:
                schema = field_schema(field)
                self.assertTrue(schema['writeOnly'])
                self.assertNotIn('default', schema)

    def test_schema_keeps_yaml_integer_types_and_existing_text_rules(self):
        field = self.fields['password_policy.min_length']
        self.assertEqual(field.default, field_schema(field)['default'])
        self.assertTrue(validate_field(field, 12))
        for value in (12.0, True, '12', 7, 257):
            with self.subTest(value=value):
                self.assertFalse(validate_field(field, value))

        secret = self.fields['ldap.login_password']
        self.assertTrue(validate_field(secret, ' fixture value '))
        for value in ('', '   ', 'fixture\nvalue', 'x' * 4097):
            self.assertFalse(validate_field(secret, value))

    def test_legacy_and_named_realm_choices_keep_instance_semantics(self):
        raw = {
            'security': {'rate_limiting': {'default_max_attempts': {}}},
            'realms': {'research': {'label': 'Research'}, 'staff': {'label': 'Staff'}},
            'sms': {'tencent': {'sdk_app_id': 123}},
        }
        fields = {field.path: field for field in managed_fields(raw)}
        self.assertIn('security.rate_limiting.default_max_attempts.max_attempts', fields)
        self.assertNotIn('security.rate_limiting.default_max_attempts', fields)
        self.assertTrue(validate_field(fields['approvals.realms'], ['research']))
        self.assertFalse(validate_field(fields['approvals.realms'], ['unknown']))
        self.assertFalse(validate_field(fields['approvals.realms'], []))
        self.assertEqual(field_ui_schema(fields['realms.research.ldap.host'])['path'], 'realms.research.ldap.host')
        self.assertEqual(fields['realms.research.label'].default, 'research')
        self.assertEqual(field_schema(fields['sms.tencent.sdk_app_id'])['type'], 'integer')
        self.assertFalse(validate_field(fields['sms.tencent.sdk_app_id'], '123'))

    def test_recovery_schema_keeps_legacy_lists_and_rejects_equivalent_duplicate_groups(self):
        field = self.fields['recovery.reset']
        for value in ([], ['sms', 'totp'], [['email', 'totp'], ['passkey']]):
            with self.subTest(value=value):
                self.assertTrue(validate_field(field, value))
        for value in ('email', ['unknown'], ['email', ['totp']], [['email', 'totp'], ['totp', 'email']]):
            with self.subTest(value=value):
                self.assertFalse(validate_field(field, value))

    def test_plugin_projection_has_no_deployed_defaults_and_keeps_custom_validation(self):
        field = ManagedField(
            'extensions.fixture.target', 'Fixture target', 'choice', choices=(('safe', 'Allowed'), ('other', 'Other')),
            default='fixture-runtime-default', validator=lambda value: value == 'safe',
        )
        schema = field_schema(field)
        self.assertEqual(schema['enum'], ['safe', 'other'])
        self.assertTrue(_typed(field, 'other'))
        self.assertFalse(validate_field(field, 'other'))
        self.assertTrue(validate_field(field, 'safe'))
        self.assertNotIn('fixture-runtime-default', json.dumps((schema, field_ui_schema(field))))

    def test_export_mutation_does_not_change_later_validation(self):
        field = self.fields['branding.name']
        schema = field_schema(field)
        schema['maxLength'] = 1
        self.assertTrue(validate_field(field, 'Valid name'))
        self.assertEqual(field_schema(field)['maxLength'], 120)

    def test_visibility_and_widgets_are_declared_by_the_catalog(self):
        fields = {
            field.path: field for field in managed_fields({'realms': {'research': {}, 'staff': {}}})
        }
        ldap_path = 'realms.research.ldap.openldap.authentication'
        condition = field_ui_schema(fields[ldap_path])['visibleWhen']
        self.assertEqual(condition, {'path': 'realms.research.ldap.type', 'equals': 'openldap'})
        condition['equals'] = 'mutated'
        self.assertEqual(field_ui_schema(fields[ldap_path])['visibleWhen']['equals'], 'openldap')
        self.assertEqual(field_ui_schema(fields['notifications.expiry.schedule.time'])['visibleWhen'], {
            'path': 'notifications.expiry.schedule.enabled', 'equals': True,
        })
        self.assertNotIn('visibleWhen', field_ui_schema(fields['notifications.expiry.schedule.enabled']))
        aws_secret = field_ui_schema(fields['sms.aws.secret_access_key'])
        self.assertEqual(aws_secret['visibleWhen'], {'path': 'sms.provider', 'equals': 'aws'})
        self.assertEqual(aws_secret['ui:widget'], 'password')
        self.assertEqual(field_ui_schema(fields['notifications.templates.change.body'])['ui:widget'], 'textarea')

    def test_registered_sms_plugin_inherits_provider_visibility_and_secret_widget(self):
        field = ManagedField('sms.fixture.access_token', 'Fixture token', secret=True)
        with patch('utils.config.sms_provider_contracts.sms_provider_extensions', return_value={'fixture': object()}):
            ui = field_ui_schema(field)
        self.assertEqual(ui['visibleWhen'], {'path': 'sms.provider', 'equals': 'fixture'})
        self.assertEqual(ui['ui:widget'], 'password')

    def test_trusted_extension_can_declare_validation_and_ui_for_its_own_fields(self):
        schema = {'type': 'string', 'minLength': 3}
        ui = {'kind': 'text', 'label': 'Fixture label', 'ui:widget': 'textarea',
              'ui:options': {'inline': True, 'searchable': 'invalid', 'unrecognized': True},
              'visibleWhen': {'path': 'extensions.fixture.enabled', 'equals': True}}
        field = field_from_declaration('extensions.fixture.message', schema, ui,
                                       instance_path='realms.staff.extensions.fixture.message')
        schema['minLength'] = 100
        ui['visibleWhen']['equals'] = False
        self.assertTrue(validate_field(field, 'example'))
        self.assertFalse(validate_field(field, 'a'))
        self.assertEqual(field_ui_schema(field)['ui:widget'], 'textarea')
        self.assertNotIn('ui:options', field_ui_schema(field))
        self.assertEqual(field_ui_schema(field)['visibleWhen'], {
            'path': 'realms.staff.extensions.fixture.enabled', 'equals': True,
        })

    def test_array_widget_hints_are_data_driven_and_preserve_validation(self):
        fields = {field.path: field for field in managed_fields({
            'app': {'allowed_hosts': ['example.org']}, 'realms': {'research': {}, 'staff': {}},
        })}
        for path in ('realms.research.providers', 'approvals.realms'):
            field = fields[path]
            ui = field_ui_schema(field)
            self.assertEqual(ui['ui:widget'], 'multiSelect')
            self.assertEqual(ui['ui:options'], {'searchable': True, 'clearable': True, 'showSelectedTags': True})
            schema = field_schema(field)
            self.assertTrue(schema['uniqueItems'])
            self.assertTrue(schema['items']['enum'])
        for path in ('approvals.operations', 'realms.research.notifications.approvals.channels'):
            field = fields[path]
            ui = field_ui_schema(field)
            self.assertEqual(ui['ui:widget'], 'checkboxes')
            self.assertEqual(ui['ui:options'], {'inline': True})
            self.assertTrue(field_schema(field)['uniqueItems'])
        for path in ('app.allowed_hosts', 'realms.research.oauth_providers.oidc.allowed_email_domains'):
            field = fields[path]
            self.assertEqual(field_ui_schema(field)['ui:widget'], 'tags')
            self.assertEqual(field_schema(field)['items']['type'], 'string')

    def test_approval_channels_use_registered_capabilities_and_keep_saved_ids(self):
        choices = (('approver_chat', 'Corporate chat'),)
        with patch('utils.config.managed_notifications.approval_notice_choices', return_value=choices):
            fields = {field.path: field for field in managed_fields({'realms': {'research': {}}})}
        field = fields['realms.research.notifications.approvals.channels']
        self.assertEqual(field_ui_schema(field)['choices'], [['approver_chat', 'Corporate chat']])
        self.assertEqual(field_schema(field)['items']['enum'], ['approver_chat'])
        self.assertTrue(validate_field(field, ['approver_chat']))
        self.assertTrue(validate_field(field, []))
        self.assertFalse(validate_field(field, ['approver_chat', 'approver_chat']))
        self.assertFalse(validate_field(field, ['unknown']))
