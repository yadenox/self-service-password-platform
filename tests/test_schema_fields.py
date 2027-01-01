import json
from copy import deepcopy
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase
from django.utils.translation import override

from apps.control.config_yaml import ConfigYamlError
from apps.control.schema_fields import describe_schema_fields, validate_schema_changes
from utils.config import get_config
from utils.config.extensions import ConfigExtension
from utils.config.managed import ManagedField, describe_managed_fields
from utils.config.schema_catalog import schema_documents
from utils.config.schema_i18n import schema_text
from utils.config.schema_manifest import module_metadata, schema_manifest
from utils.config.sms_provider_contracts import SMSConfigExtension
from utils.sms.base_provider import BaseSMSProvider
from utils.sms.factory import SMSFactory


class _FormSMSProvider(BaseSMSProvider):
    provider_name = 'Form fixture SMS'
    provider_type = 'formsms'
    config_extension = SMSConfigExtension(
        'Form fixture SMS',
        fields=(
            ManagedField('account', 'Account'),
            ManagedField('credential', 'Credential', secret=True),
            ManagedField('prefix', 'SMS prefix', 'textarea'),
        ),
        credential_targets=('account',),
        capabilities=frozenset({'verification'}),
    )

    def send_verification_code(self, mobile, code, template_params=None):
        return False, 'Fixture does not send'

    def query_send_status(self, message_id):
        return False, 'Fixture does not send'


class NativeSchemaFieldTests(SimpleTestCase):
    def setUp(self):
        self.running = get_config()
        self.raw = deepcopy(self.running.to_dict())

    def project(self):
        return describe_schema_fields(yaml.safe_dump(self.raw, allow_unicode=True), self.running)

    def changes(self, changes, remove=()):
        return validate_schema_changes(self.raw, self.running, changes, list(remove))

    def test_projects_localized_modules_and_types_from_the_file(self):
        self.raw['password_policy']['min_length'] = 18
        self.raw['password_policy'].pop('require_digits', None)
        with override('zh-hans'):
            chinese = self.project()
        with override('en'):
            english = self.project()
        path = 'password_policy.min_length'
        rule = english['dataSchema']['properties'][path]
        self.assertEqual(rule['type'], 'integer')
        self.assertEqual(rule['minimum'], 8)
        self.assertEqual(english['data'][path], 18)
        state = english['sources'][path]
        self.assertEqual((state['source'], state['configured'], state['removable']), ('deployment', True, True))
        self.assertTrue(english['data']['password_policy.require_digits'])
        self.assertEqual(english['sources']['password_policy.require_digits']['source'], 'default')
        self.assertEqual(chinese['dataSchema']['properties'][path]['title'], '最短密码长度')
        self.assertNotEqual(rule['title'], '最短密码长度')
        policy = next(group for group in english['uiSchema']['groups'] if group['id'] == 'password-policy')
        chinese_policy = next(group for group in chinese['uiSchema']['groups'] if group['id'] == 'password-policy')
        self.assertIn(path, policy['fields'])
        self.assertNotEqual(policy['categoryLabel'], chinese_policy['categoryLabel'])
        ldap_ui = schema_documents()['ldap']['uiSchema']['fields']
        self.assertEqual(english['uiSchema']['fields']['ldap.ad.authentication']['visibleWhen'],
                         ldap_ui['ldap.ad.authentication']['visibleWhen'])
        self.assertEqual(english['uiSchema']['fields']['ldap.login_password']['ui:widget'],
                         ldap_ui['ldap.login_password']['ui:widget'])

    def test_navigation_follows_the_manifest_and_preserves_legacy_groups(self):
        categories = {item['id']: item for item in schema_manifest()['categories']}
        with override('en'):
            groups = self.project()['uiSchema']['groups']
            for group in groups:
                category = categories[group['category']]
                self.assertEqual(group['categoryLabel'], schema_text('common', category['labelKey']))
                self.assertEqual(group['categoryIcon'], category['icon'])
                self.assertEqual(group['categoryOrder'], category['order'])

        sorting = [(group['categoryOrder'], group['order']) for group in groups]
        self.assertEqual(sorting, sorted(sorting))
        by_path = {path: group for group in groups for path in group['fields']}
        old_rows = {row['path']: row for row in describe_managed_fields(self.running)}
        for path, group_id, legacy_category in (
            ('app.title', 'appearance', 'site'),
            ('approvals.enabled', 'approvals', 'policy'),
            ('auth.directory_login', 'default.auth', 'directory'),
            ('oauth.user_identifier_mapping.ding.primary', 'default.oauth_providers.ding', 'directory'),
            ('notifications.approvals.channels', 'approval-notices', 'notifications'),
            ('sms.bird.sender', 'sms.bird', 'notifications'),
        ):
            with self.subTest(path=path):
                self.assertEqual(by_path[path]['id'], group_id)
                self.assertEqual(old_rows[path]['module_id'], group_id)
                self.assertEqual(old_rows[path]['category'], legacy_category)
                module = module_metadata(path)
                self.assertEqual(by_path[path]['category'], module['category'])
                self.assertEqual(by_path[path]['order'], module['order'])

    def test_all_realms_are_available_and_realm_labels_use_literal_yaml_safely(self):
        ldap = self.raw.pop('ldap')
        self.raw['realms'] = {
            'east': {'label': '站点与品牌', 'ldap': ldap},
            'west': {'label': '${REALM_DISPLAY:private-realm-fallback}', 'ldap': deepcopy(ldap)},
        }
        with override('en'), patch.dict('os.environ', REALM_DISPLAY='private-real-name'):
            response = self.project()
        groups = {group['id']: group for group in response['uiSchema']['groups']}
        self.assertEqual(groups['east.ldap']['realmLabel'], '站点与品牌')
        self.assertEqual(groups['west.ldap']['realmLabel'], 'west')
        self.assertEqual(groups['east.ldap']['realm'], 'east')
        self.assertEqual(groups['west.ldap']['realm'], 'west')
        for name in ('east', 'west'):
            self.assertIn(f'realms.{name}.ldap.host', groups[f'{name}.ldap']['fields'])
        self.assertIsNone(groups['appearance']['realm'])
        self.assertIsNone(groups['appearance']['realmLabel'])
        for private in ('private-realm-fallback', 'private-real-name'):
            self.assertNotIn(private, json.dumps(response))

    def test_masks_literal_secrets_and_references_without_echoing_values(self):
        self.raw['ldap']['login_password'] = '${FIXTURE_LDAP_SECRET:fixture-ldap-fallback}'
        self.raw['branding']['organization'] = '${FIXTURE_NAME:fixture-name-fallback}'
        self.raw['branding']['name'] = 'Staff ${FIXTURE_SUFFIX:fixture-suffix-fallback}'
        self.raw['notifications']['email']['host_password'] = 'fixture-literal-smtp-password'
        self.raw['branding']['footer'] = {'copyright': 'Copy of fixture-literal-smtp-password'}
        with patch.dict('os.environ', {
            'FIXTURE_LDAP_SECRET': 'fixture-resolved-ldap-password',
            'FIXTURE_NAME': 'fixture-resolved-organization',
            'FIXTURE_SUFFIX': 'fixture-resolved-suffix',
        }):
            response = self.project()
        sources = response['sources']
        self.assertEqual(sources['ldap.login_password']['source'], 'environment')
        self.assertEqual(sources['ldap.login_password']['reference'], '${FIXTURE_LDAP_SECRET}')
        self.assertTrue(sources['ldap.login_password']['configured'])
        self.assertTrue(response['dataSchema']['properties']['ldap.login_password']['writeOnly'])
        self.assertEqual(response['uiSchema']['fields']['ldap.login_password']['ui:widget'], 'password')
        self.assertEqual(sources['branding.organization']['reference'], '${FIXTURE_NAME}')
        self.assertNotIn('reference', sources['branding.name'])
        for field in ('ldap.login_password', 'notifications.email.host_password', 'branding.organization',
                      'branding.name', 'branding.footer.copyright'):
            self.assertNotIn(field, response['data'])
        serialized = json.dumps(response)
        for marker in ('fixture-ldap-fallback', 'fixture-name-fallback', 'fixture-suffix-fallback',
                       'fixture-resolved-', 'fixture-literal-smtp-password'):
            self.assertNotIn(marker, serialized)
        self.assertNotIn('app.secret_key', response['dataSchema']['properties'])

    def test_comparison_can_hide_a_value_private_only_in_the_other_file(self):
        self.raw['branding']['name'] = 'future-private-value'
        next_raw = deepcopy(self.raw)
        next_raw['ldap']['login_password'] = 'future-private-value'
        next_raw['branding']['name'] = 'Updated portal'
        standalone = self.project()
        self.assertEqual(standalone['data']['branding.name'], 'future-private-value')
        compared = describe_schema_fields(self.raw, self.running, private_from=next_raw)
        self.assertNotIn('future-private-value', json.dumps(compared))
        self.assertTrue(compared['sources']['branding.name']['redacted'])

    def test_credential_hints_cover_only_long_literal_application_secrets(self):
        oidc_path = 'oauth_providers.oidc.client_secret'
        wework_path = 'oauth_providers.wework.agent_secret'
        token_path = 'notifications.office.slack.bot_token'
        password_path = 'ldap.login_password'
        self.raw['oauth_providers']['oidc'] = {'client_id': 'client-identifier', 'client_secret': 'abcd12345678wxyz'}
        self.raw['oauth_providers']['wework']['agent_secret'] = 'dcba87654321zyxw'
        self.raw['notifications'].setdefault('office', {})['slack'] = {'bot_token': 'literal-long-bot-token'}
        self.raw['ldap']['login_password'] = 'literal-long-directory-password'
        response = self.project()
        sources = response['sources']
        self.assertEqual(sources[oidc_path]['credential_hint'], 'abcd****wxyz')
        self.assertEqual(sources[wework_path]['credential_hint'], 'dcba****zyxw')
        self.assertEqual(response['data']['oauth_providers.oidc.client_id'], 'client-identifier')
        for path in (oidc_path, wework_path, token_path, password_path):
            self.assertNotIn(path, response['data'])
            self.assertTrue(sources[path]['configured'])
        for path in (token_path, password_path):
            self.assertEqual(sources[path]['credential_hint'], '********')
        for value in ('abcd12345678wxyz', 'dcba87654321zyxw', 'literal-long-bot-token', 'literal-long-directory-password'):
            self.assertNotIn(value, json.dumps(response))

        for value, hint in (('abcd1234567wxyz', '********'), ('${FIXTURE_SECRET:literal-secret-fallback}', None),
                            ('head${FIXTURE_SECRET}tail', '********'), ('', None)):
            with self.subTest(value=value), patch.dict('os.environ', FIXTURE_SECRET='fake-resolved-client-secret'):
                self.raw['oauth_providers']['oidc']['client_secret'] = value
                response = self.project()
                self.assertEqual(response['sources'][oidc_path].get('credential_hint'), hint)
                self.assertNotIn('fake-resolved-client-secret', json.dumps(response))

        for value in ('abcd${BAD-NAME}tail', 'prefix${', '${LOWER-CASE_NAME:fallback-value}'):
            with self.subTest(value=value):
                self.raw['oauth_providers']['oidc']['client_secret'] = value
                response = self.project()
                source = response['sources'][oidc_path]
                self.assertEqual(source['source'], 'deployment')
                self.assertEqual(source['credential_hint'], '********')
                self.assertNotIn('reference', source)

    def test_plugin_environment_references_show_only_their_names_in_each_realm(self):
        oauth = {'feishu': {'app_secret': '${DEPLOYMENT_FEISHU_SECRET:plain-fallback-value}'}, 'wework': {
            'corp_id': '${WEWORK_CORP_ID}', 'agent_id': '${WEWORK_AGENT_ID}', 'agent_secret': '${WEWORK_AGENT_SECRET}',
        }}
        fields = {
            'feishu.app_secret': 'DEPLOYMENT_FEISHU_SECRET', 'wework.corp_id': 'WEWORK_CORP_ID',
            'wework.agent_id': 'WEWORK_AGENT_ID', 'wework.agent_secret': 'WEWORK_AGENT_SECRET',
        }
        self.raw['realms'] = {'branch': {'ldap': self.raw.pop('ldap'), 'oauth_providers': oauth}}
        with patch.dict('os.environ', {name: 'resolved-private-value' for name in fields.values()}):
            response = self.project()
        for suffix, reference in fields.items():
            path = f'realms.branch.oauth_providers.{suffix}'
            source = response['sources'][path]
            self.assertEqual(source['reference'], '${' + reference + '}')
            self.assertTrue(source['configured'])
            self.assertNotIn('credential_hint', source)
            self.assertNotIn(path, response['data'])
        tenant = response['sources']['realms.branch.oauth_providers.feishu.tenant_key']
        self.assertFalse(tenant['configured'])
        self.assertNotIn('credential_hint', tenant)
        self.assertNotIn('plain-fallback-value', json.dumps(response))
        self.assertNotIn('resolved-private-value', json.dumps(response))

    def test_dynamic_directory_realms_and_legacy_recovery_policies(self):
        ldap = self.raw.pop('ldap')
        self.raw['realms'] = {'branch': {'label': '${BRANCH_NAME:fallback-branch}', 'ldap': ldap}}
        self.raw['recovery']['reset'] = ['email', 'sms']
        with patch.dict('os.environ', BRANCH_NAME='resolved-branch'):
            response = self.project()
        paths = response['dataSchema']['properties']
        field = 'realms.branch.recovery.reset'
        self.assertIn(field, paths)
        self.assertNotIn('ldap.host', paths)
        self.assertEqual(response['data'][field], [['email', 'sms']])
        self.assertEqual(response['sources'][field]['source'], 'inherited')
        self.assertEqual(paths[field]['items']['items']['type'], 'string')
        recovery = schema_documents()['recovery']['dataSchema']['properties']['recovery']['properties']['reset']
        grouped = next(branch for branch in recovery['anyOf'] if branch['items']['type'] == 'array')
        self.assertEqual(paths[field]['items'], grouped['items'])
        self.assertEqual([method for method, _ in response['uiSchema']['fields'][field]['choices']],
                         grouped['items']['items']['enum'])
        groups = {group['id']: group for group in response['uiSchema']['groups']}
        self.assertTrue(any(group['realm'] == 'branch' and field in group['fields'] for group in groups.values()))
        self.assertNotIn('fallback-branch', json.dumps(response))
        self.assertNotIn('resolved-branch', json.dumps(response))
        self.assertEqual(self.changes({field: [['email'], ['sms', 'totp']]}),
                         ({field: [['email'], ['sms', 'totp']]}, []))
        with self.assertRaises(ConfigYamlError):
            self.changes({field: ['email', 'sms']})
        with self.assertRaises(ConfigYamlError):
            self.changes({'realms.stale.recovery.reset': []})

    def test_registered_extensions_are_visible_and_secret_subtrees_are_omitted(self):
        fields = (
            ManagedField('endpoint', 'Endpoint'),
            ManagedField('mode', 'Mode', 'choice', choices=(('demo', 'Demo'), ('live', 'Live'))),
            ManagedField('options', 'Options', 'json', validator=lambda value: isinstance(value, dict)),
            ManagedField('transport_key', 'Transport key', secret=True),
        )
        extension = ConfigExtension('Example integration', fields=fields, credential_targets=('endpoint',))
        self.raw['extensions'] = {'example': {
            'endpoint': 'fixture.example.invalid', 'mode': 'demo',
            'options': {'nested': {'apiKey': 'embedded-unknown-secret'}},
            'transport_key': 'synthetic-private-key', 'undeclared': 'unlisted-value',
        }}
        with patch('utils.config.extensions.module_extensions', return_value=(('example', extension),)):
            response = self.project()
            self.assertEqual(self.changes({'extensions.example.mode': 'live'}), ({'extensions.example.mode': 'live'}, []))
            with self.assertRaises(ConfigYamlError):
                self.changes({'extensions.example.undeclared': 'not-allowed'})
        self.assertEqual(response['data']['extensions.example.endpoint'], 'fixture.example.invalid')
        self.assertEqual(response['uiSchema']['fields']['extensions.example.transport_key']['credential_targets'],
                         ['extensions.example.endpoint'])
        self.assertNotIn('extensions.example.options', response['data'])
        serialized = json.dumps(response)
        for value in ('embedded-unknown-secret', 'synthetic-private-key', 'unlisted-value'):
            self.assertNotIn(value, serialized)

    def test_sms_options_and_conditions_include_newly_registered_providers(self):
        self.raw['sms']['provider'] = 'vonage'
        with patch.dict(SMSFactory._providers, {'formsms': _FormSMSProvider}):
            response = self.project()

        self.assertIn('formsms', response['dataSchema']['properties']['sms.provider']['enum'])
        fields = response['uiSchema']['fields']
        self.assertEqual(fields['sms.formsms.account']['visibleWhen'], {'path': 'sms.provider', 'equals': 'formsms'})
        self.assertEqual(fields['sms.formsms.credential']['ui:widget'], 'password')
        self.assertEqual(fields['sms.formsms.prefix']['ui:widget'], 'textarea')
        module = next(group for group in response['uiSchema']['groups'] if group['id'] == 'sms.formsms')
        self.assertIn('sms.formsms.account', module['fields'])

    def test_changes_are_typed_whitelisted_and_explicit(self):
        self.raw['ldap']['managed_targets'] = [{'host': 'alternate.example.invalid'}]
        self.assertEqual(self.changes({
            'password_policy.min_length': 17,
            'notifications.email.host_password': '   ',
            'ldap.login_password': ' replacement ',
        }, ['app.title']), ({
            'password_policy.min_length': 17,
            'ldap.login_password': ' replacement ',
        }, ['app.title']))
        self.assertTrue(self.project()['dataSchema']['properties']['ldap.managed_targets']['readOnly'])

        for changes, remove in (
            ({'app.secret_key': 'secret'}, []),
            ({'ldap.managed_targets': []}, []),
            ({}, ['ldap.managed_targets']),
            ({}, ['missing-unknown-field']),
            ({'password_policy.min_length': True}, []),
            ({'password_policy.min_length': 10.0}, []),
            ({'password_policy.min_length': '10'}, []),
            ({'password_policy.min_length': 3}, []),
            ({'recovery.unlock': [['unknown']]}, []),
            ({'ldap.type': 'spreadsheet'}, []),
            ({'ldap.login_password': None}, []),
            ({'app.title': 'Duplicate intent'}, ['app.title']),
            ({}, ['app.title', 'app.title']),
        ):
            with self.subTest(changes=changes, remove=remove), self.assertRaises(ConfigYamlError):
                self.changes(changes, remove)
