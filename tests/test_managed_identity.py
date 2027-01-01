import json
from copy import deepcopy
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.control.audit_models import AuditEvent
from apps.control.permissions import bootstrap_roles, grant_role
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.managed import describe_managed_fields, merge_overrides, safe_diff, validate_overrides
from utils.config.managed_identity import identity_fields
from utils.config.realms import current_realm, use_realm
from utils.config.recovery import recovery_policy
from utils.ldap.adapter import LDAPAdapter
from utils.ldap.errors import LDAPErrorCode, LDAPException


def directory_fixture():
    data = deepcopy(get_config().to_dict())
    data['auth'] = {'providers': [], 'directory_login': True}
    data['control'] = {'enabled': True, 'database': {'engine': 'sqlite', 'name': '/tmp/sspp-managed-identity-test.sqlite3'}}
    data['recovery'] = {
        'reset': [], 'unlock': ['recovery_code'], 'directory': {'email_attribute': 'mail'},
    }
    ldap = {
        **data['ldap'], 'host': 'primary-staff.example.invalid',
        'login_user': 'directory-test-account', 'login_password': 'directory-fixture-secret',
        'security': {
            **data['ldap']['security'], 'protected_users': ['break-glass-user'],
            'protected_groups': ['cn=system,ou=groups,dc=example,dc=invalid'],
        },
    }
    providers = {
        'wework': {'corp_id': 'corp-fixture', 'agent_id': 1001, 'agent_secret': 'wework-fixture-secret'},
        'ding': {'corp_id': 'ding-corp', 'app_key': 'ding-key', 'app_id': 1002, 'app_secret': 'ding-fixture-secret'},
        'feishu': {'app_id': 'feishu-app', 'app_secret': 'feishu-fixture-secret'},
        'oidc': {
            'issuer': 'https://issuer.example.invalid/issuer', 'client_id': 'oidc-client',
            'allowed_email_domains': ['example.invalid'], 'client_secret': 'oidc-fixture-secret',
        },
    }
    data['realms'] = {
        'staff': {'ldap': ldap, 'oauth_providers': providers, 'providers': ['wework']},
        'branch': {
            'ldap': {**ldap, 'type': 'openldap', 'host': 'primary-branch.example.invalid',
                     'login_user': 'uid=readonly,ou=services,dc=example,dc=invalid'},
            'oauth_providers': {'wework': {'corp_id': 'branch-corp', 'agent_id': ''}},
            'providers': [],
        },
    }
    return data


class ManagedIdentitySchemaTests(SimpleTestCase):
    def setUp(self):
        self.baseline = ConfigManager()
        self.baseline._config = directory_fixture()

    def test_fields_bind_to_existing_realms_and_pin_external_identities(self):
        with use_realm('branch', config=self.baseline):
            fields = {field.path: field for field in identity_fields(self.baseline)}
            self.assertEqual(self.baseline.current_realm(), 'branch')
            partial = identity_fields(self.baseline)
            for _ in range(5):
                next(partial)
            self.assertEqual(self.baseline.current_realm(), 'branch')
        staff = fields['realms.staff.providers']
        self.assertEqual(
            set(dict(staff.choices)), {'wework', 'ding', 'feishu', 'oidc', 'larksuite', 'entra', 'slack', 'lineworks'},
        )
        self.assertIn('wework', dict(fields['realms.branch.providers'].choices))
        self.assertFalse(fields['realms.staff.ldap.ad.authentication'].read_only)
        self.assertFalse(fields['realms.branch.ldap.openldap.authentication'].read_only)
        self.assertTrue(fields['realms.branch.oauth_providers.wework.agent_secret'].secret)
        entra = 'realms.staff.oauth_providers.entra.'
        self.assertEqual(fields[entra + 'client_secret'].credential_targets, tuple(
            entra + name for name in ('tenant_id', 'client_id', 'directory_attribute')
        ))
        self.assertNotIn('entra', staff.default)
        self.assertNotIn('slack', staff.default)
        self.assertNotIn('lineworks', staff.default)
        self.assertNotIn('realms.unregistered.providers', fields)

        public = {row['path']: row for row in describe_managed_fields(self.baseline)}
        self.assertEqual(public['realms.staff.oauth_providers.wework.agent_id']['value'], 1001)
        self.assertEqual(public['realms.branch.ldap.type']['value'], 'openldap')

    def test_discovered_directory_adapter_uses_its_authentication_default(self):
        from utils.config.schema_catalog import field_schema, field_ui_schema, validate_field
        from utils.ldap.factory import LDAPFactory
        from utils.ldap.openldap_adapter import OpenLDAPAdapter

        class PartnerDirectory(OpenLDAPAdapter):
            authentication_methods = ('simple', 'ntlm')

        self.enterContext(patch.dict(LDAPFactory._adapters))
        LDAPFactory.register_adapter('partner', PartnerDirectory)
        fields = {field.path: field for field in identity_fields(self.baseline)}
        prefix = 'realms.staff.ldap.'
        self.assertIn('partner', dict(fields[prefix + 'type'].choices))
        binding = fields[prefix + 'partner.authentication']
        self.assertEqual(binding.default, 'ntlm')
        self.assertEqual(field_schema(binding), {'type': 'string'})
        self.assertNotIn('visibleWhen', field_ui_schema(binding))
        self.assertIn('visibleWhen', field_ui_schema(fields[prefix + 'openldap.authentication']))
        tls_version = fields[prefix + 'partner.tls.version']
        self.assertTrue(validate_field(tls_version, 'TLSv1.2'))
        self.assertFalse(validate_field(tls_version, 'invalid'))

    def test_login_modules_without_yaml_are_editable_and_disabled_until_configured(self):
        data = self.baseline._config['realms']['branch']
        data.pop('oauth_providers', None)
        prefix = 'realms.branch.'
        fields = {field.path: field for field in identity_fields(self.baseline)}
        choices = dict(fields[prefix + 'providers'].choices)
        for provider in ('wework', 'feishu', 'oidc', 'ding', 'entra', 'slack', 'lineworks'):
            self.assertIn(provider, choices)
            with self.assertRaises(ConfigurationError):
                validate_overrides(self.baseline, {prefix + 'providers': [provider]}, {'APP_ENV': 'dev'})
        self.assertTrue(fields[prefix + 'oauth_providers.feishu.app_secret'].secret)
        edits = {prefix + 'providers': ['feishu'], prefix + 'oauth_providers.feishu.app_id': 'cli_example',
                 prefix + 'oauth_providers.feishu.app_secret': 'temporary-example',
                 prefix + 'oauth_providers.feishu.tenant_key': 'exampletenant'}
        updated, _ = validate_overrides(self.baseline, edits, {'APP_ENV': 'dev'})
        self.assertEqual(updated.get(prefix + 'oauth_providers.feishu.tenant_key'), 'exampletenant')
        self.assertNotIn('oauth_providers', data)
        self.assertEqual(updated.get('realms.staff'), self.baseline.get('realms.staff'))

    def test_expiry_scope_follows_directory_and_rejects_unrelated_dn(self):
        prefix = 'realms.staff.'
        path = prefix + 'notifications.expiry.base_dn'
        root = 'dc=example,dc=invalid'
        edits = {prefix + 'ldap.base_dn': root, path: 'ou=staff,' + root}
        updated, _ = validate_overrides(self.baseline, edits, {'APP_ENV': 'dev'})
        self.assertEqual(updated.get(path), edits[path])
        for value in ('dc=other,dc=invalid', 'invalid'):
            with self.assertRaises(ConfigurationError):
                validate_overrides(self.baseline, {**edits, path: value}, {'APP_ENV': 'dev'})

    def test_ad_channel_binding_can_be_changed_and_is_checked_by_runtime(self):
        field = 'realms.staff.ldap.ad.channel_binding'
        ldap = self.baseline._config['realms']['staff']['ldap']
        ldap['ad'].pop('channel_binding', None)
        public = {row['path']: row for row in describe_managed_fields(self.baseline)}
        self.assertEqual(public[field]['value'], 'auto')
        self.assertFalse(public[field]['read_only'])
        updated, _ = validate_overrides(self.baseline, {field: 'disabled'}, {'APP_ENV': 'dev'})
        self.assertEqual(updated.get(field), 'disabled')
        ldap['ad']['channel_binding'] = 'ReQuIrEd'
        public = {row['path']: row for row in describe_managed_fields(self.baseline)}
        self.assertEqual(public[field]['value'], 'ReQuIrEd')
        with self.assertRaises(ConfigurationError):
            validate_overrides(self.baseline, {field: 'unknown-mode'}, {'APP_ENV': 'dev'})

    def test_new_login_can_reuse_pinned_identifiers_and_multiple_credentials(self):
        from dataclasses import replace

        from utils.config.managed import managed_fields
        from utils.oauth.factory import OAuthFactory
        from utils.oauth.login import LoginDeclarationError, OAuthField
        from utils.oauth.providers.feishu_provider import FeishuProvider

        class Partner(FeishuProvider):
            login = replace(FeishuProvider.login, label='Partner', client_markers=(), required=(
                OAuthField('app_id', '应用 ID', application_id=True),
                OAuthField('secret', '应用密钥'), OAuthField('token', '访问令牌'),
            ))
            config_extension = login.application_credentials('secret', 'token', targets=('app_id',))

        self.enterContext(patch.dict(OAuthFactory._providers))
        OAuthFactory.register_provider('partner', Partner)
        with self.assertRaises(LoginDeclarationError):
            Partner.login.application_credentials('secret', targets=('other',))
        self.baseline._config['realms']['staff']['oauth_providers']['partner'] = {'app_id': 'partner-id'}
        fields = {field.path: field for field in managed_fields(self.baseline)}
        prefix = 'realms.staff.oauth_providers.partner.'
        self.assertFalse(fields[prefix + 'app_id'].read_only)
        for key in ('secret', 'token'):
            self.assertTrue(fields[prefix + key].secret)
            self.assertEqual(fields[prefix + key].credential_targets, (prefix + 'app_id',))
            self.assertTrue(fields['realms.branch.oauth_providers.partner.' + key].secret)

    def test_builtin_credentials_preserve_versioned_target_order_per_realm(self):
        from utils.config.extensions import provider_extensions

        extensions = provider_extensions('oauth')
        fields = {field.path: field for field in identity_fields(self.baseline)}
        for provider, secret, targets in (
            ('feishu', 'app_secret', ('app_id',)),
            ('wework', 'agent_secret', ('corp_id', 'agent_id')),
            ('ding', 'app_secret', ('corp_id', 'app_key', 'app_id')),
            ('oidc', 'client_secret', ('issuer', 'client_id', 'backchannel_origin', 'tenant_claim',
                                       'tenant_value', 'token_endpoint_auth_method')),
        ):
            with self.subTest(provider=provider):
                self.assertEqual(extensions[provider].credential_targets, targets)
                prefix = f'realms.staff.oauth_providers.{provider}.'
                self.assertEqual(fields[prefix + secret].credential_targets, tuple(prefix + t for t in targets))

    def test_application_rotation_requires_fresh_material_and_preserves_other_realms(self):
        for provider, identifier, new_id, secret in (
            ('feishu', 'app_id', 'new-app', 'app_secret'),
            ('wework', 'agent_id', 5012, 'agent_secret'),
            ('wework', 'corp_id', 'other-corp', 'agent_secret'),
            ('oidc', 'issuer', 'https://other.example.invalid', 'client_secret'),
            ('oidc', 'backchannel_origin', 'https://other.example.invalid', 'client_secret'),
            ('oidc', 'client_id', 'new-client', 'client_secret'),
            ('ding', 'app_key', 'new-key', 'app_secret'),
        ):
            prefix = f'realms.staff.oauth_providers.{provider}.'
            with self.subTest(provider=provider):
                change = {prefix + identifier: new_id}
                for extra in ({}, {prefix + secret: self.baseline.get(prefix + secret)}):
                    with self.assertRaises(ConfigurationError) as error:
                        validate_overrides(self.baseline, {**change, **extra}, {'APP_ENV': 'dev'})
                    self.assertEqual(error.exception.field, prefix + secret)
                config, _ = validate_overrides(self.baseline, {**change, prefix + secret: 'fresh-fixture'},
                                               {'APP_ENV': 'dev'})
                self.assertEqual(config.get(prefix + identifier), new_id)
                self.assertEqual(config.get('realms.branch'), self.baseline.get('realms.branch'))

    def test_rotation_changes_only_the_selected_existing_credential(self):
        path = 'realms.staff.oauth_providers.oidc.client_secret'
        replacement = ' replacement-${VAR}-credential '
        merged, _ = validate_overrides(self.baseline, {path: replacement}, {'APP_ENV': 'dev'})
        self.assertEqual(merged.get(path), replacement)
        self.assertEqual(self.baseline.get(path), 'oidc-fixture-secret')
        rows = {row['path']: row for row in describe_managed_fields(self.baseline, {path: replacement})}
        self.assertTrue(rows[path]['secret'])
        self.assertIsNone(rows[path]['value'])
        self.assertIsNone(rows[path]['default'])
        rendered = json.dumps(list(rows.values()) + safe_diff(self.baseline, {}, {path: replacement}))
        for secret in (replacement, 'oidc-fixture-secret', 'directory-fixture-secret', 'wework-fixture-secret'):
            self.assertNotIn(secret, rendered)
        with self.assertRaises(ConfigurationError):
            merge_overrides(self.baseline, {path: '   '})

    def test_malformed_issuer_cannot_be_disclosed_or_activated(self):
        self.baseline._config['realms']['staff']['oauth_providers']['oidc']['issuer'] = (
            'https://identity:fixture-endpoint-credential@issuer.example.invalid/issuer'
        )
        rows = {row['path']: row for row in describe_managed_fields(self.baseline)}
        self.assertIsNone(rows['realms.staff.oauth_providers.oidc.issuer']['value'])
        with self.assertRaises(ConfigurationError):
            validate_overrides(self.baseline, {'realms.staff.providers': ['oidc']}, {'APP_ENV': 'dev'})
        self.assertNotIn('fixture-endpoint-credential', json.dumps(rows))

    def test_recovery_updates_preserve_inherited_policy_siblings(self):
        grouped = [['email', 'recovery_code'], ['recovery_code']]
        merged, _ = validate_overrides(self.baseline, {
            'realms.staff.recovery.reset': grouped,
            'realms.staff.directory_login': False,
        }, {'APP_ENV': 'dev'})
        with use_realm('staff', config=merged):
            self.assertEqual(merged.get('recovery.reset'), grouped)
            self.assertEqual(recovery_policy('reset', config=merged), (('email', 'recovery_code'), ('recovery_code',)))
            self.assertEqual(merged.get('recovery.unlock'), ['recovery_code'])
            self.assertEqual(merged.get('recovery.directory.email_attribute'), 'mail')
            self.assertFalse(merged.directory_login_enabled())
        with use_realm('branch', config=merged):
            self.assertEqual(merged.get('recovery.reset'), [])
            self.assertTrue(merged.directory_login_enabled())
        path = 'realms.staff.recovery.reset'
        for value in (['email', ['recovery_code']], [['email', 'email']], ['mock']):
            with self.subTest(value=value), self.assertRaises(ConfigurationError):
                merge_overrides(self.baseline, {path: value})

    def test_yaml_edits_exclude_the_gateway_connection_settings(self):
        from apps.control.config_yaml import ConfigYamlError, dump_managed_yaml, parse_managed_yaml
        rows = describe_managed_fields(self.baseline)
        self.assertEqual({r['path'] for r in rows if r['read_only']}, {
            'sms.http.endpoint', 'sms.http.allow_private', 'sms.http.auth_mode',
            'sms.http.auth_endpoint', 'sms.http.auth_username', 'sms.http.auth_secret',
        })
        doc = dump_managed_yaml(rows)
        self.assertNotIn('部署只读', doc)
        self.assertEqual(parse_managed_yaml(doc, rows), {})
        with self.assertRaises(ConfigYamlError):
            parse_managed_yaml('sms:\n  http:\n    endpoint: https://gateway.example.invalid/send\n', rows)
        self.assertNotIn('realms.staff.oauth.user_identifier_mapping.oidc.primary', [r['path'] for r in rows])
        changes = {
            'realms.staff.oauth.user_identifier_mapping.feishu.primary': 'biz_mail',
            'realms.staff.oauth.user_identifier_mapping.feishu.fallback': ['email'],
            'realms.staff.oauth_providers.oidc.allowed_email_domains': ['other.invalid'],
            'realms.staff.recovery.directory.email_attribute': 'otherMail',
            'realms.staff.recovery.directory.sms_attribute': 'mobile',
            'notifications.expiry.schedule.realms': ['staff'],
        }
        updated, _ = validate_overrides(self.baseline, changes, {'APP_ENV': 'dev'})
        for key, value in changes.items():
            self.assertEqual(updated.get(key), value)

    def test_unregistered_fields_still_rejected(self):
        changes = {
            'realms.staff.ldap.password_file': '/not-a-setting',
            'realms.staff.providers': ['mock'],
            'realms.unregistered.ldap.connection_timeout': 1,
        }
        for path, value in changes.items():
            with self.subTest(path=path), self.assertRaises(ConfigurationError):
                merge_overrides(self.baseline, {path: value})

    def test_protection_additions_cannot_remove_deployed_entries(self):
        users = 'realms.staff.ldap.security.protected_users'
        groups = 'realms.staff.ldap.security.protected_groups'
        existing_group = self.baseline.get(groups)[0]
        with self.assertRaises(ConfigurationError):
            merge_overrides(self.baseline, {users: ['another-user']})
        with self.assertRaises(ConfigurationError):
            merge_overrides(self.baseline, {groups: [existing_group, 'invalid-group-name']})
        changed = merge_overrides(self.baseline, {users: ['break-glass-user', 'another-user']})
        self.assertEqual(changed.get(users), ['break-glass-user', 'another-user'])

    def test_legacy_directory_paths_and_preferred_provider_retain_existing_behavior(self):
        data = self.baseline.to_dict()
        legacy = ConfigManager()
        realm = data.pop('realms')['staff']
        legacy._config = {**data, **realm, 'auth': {'provider': 'wework', 'providers': []}}
        fields = {row['path']: row for row in describe_managed_fields(legacy)}
        self.assertEqual(fields['auth.providers']['value'], ['wework'])
        self.assertEqual(fields['auth.providers']['group'], '默认目录 · 认证入口')
        self.assertEqual(fields['oauth.home_url']['group'], '站点地址与回调')
        self.assertEqual(fields['ldap.type']['group'], '默认目录 · 连接设置')
        self.assertIn('ldap.login_password', fields)
        with self.assertRaises(ConfigurationError):
            merge_overrides(legacy, {'auth.providers': []})
        updated = merge_overrides(legacy, {'auth.providers': ['feishu'], 'auth.directory_login': True})
        self.assertEqual(updated.enabled_providers(), ['feishu'])
        self.assertTrue(updated.directory_login_enabled())


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
class DirectoryConnectionCheckTests(TestCase):
    password = 'directory-test-console-password'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch.object(get_config(), '_config', directory_fixture()))
        bootstrap_roles()
        self.admin = get_user_model().objects.create_user('directory-admin', password=self.password)
        grant_role(self.admin, 'system')
        self.operator = get_user_model().objects.create_user('directory-operator', password=self.password)
        grant_role(self.operator, 'operator', 'staff')
        self.url = reverse('console_config_directory_check')
        self.adapter = MagicMock()
        self.adapter.__enter__.return_value = self.adapter
        self.adapter.ldap_type = 'openldap'
        self.adapter.login_user = 'uid=readonly,ou=services,dc=example,dc=invalid'
        self.adapter._dn_key.side_effect = LDAPAdapter._dn_key
        self.adapter.probe_base.return_value = True
        self.adapter.get_service_account_groups.return_value = (True, [])
        self.adapter.connection_info.return_value = {'role': 'primary'}
        self.factory = self.enterContext(patch('apps.control.config_directory.LDAPFactory.create_adapter'))
        self.realms = []

        def create(**options):
            self.realms.append(current_realm())
            return self.adapter

        self.factory.side_effect = create

    def login(self, user):
        client = Client(enforce_csrf_checks=True)
        path = reverse('console_login')
        self.assertEqual(client.get(path).status_code, 200)
        response = self.post(client, {'username': user.username, 'password': self.password}, url=path)
        self.assertEqual(response.status_code, 302)
        return client

    def post(self, client, fields, *, url=None):
        csrf = client.cookies[settings.CSRF_COOKIE_NAME].value
        return client.post(url or self.url, fields, HTTP_X_CSRFTOKEN=csrf)

    def test_requires_global_system_role_post_csrf_and_enabled_management(self):
        client = self.login(self.operator)
        self.assertEqual(self.post(client, {}).status_code, 403)
        client = self.login(self.admin)
        self.assertEqual(client.get(self.url).status_code, 405)
        self.assertEqual(client.post(self.url).status_code, 403)
        with self.settings(SSPP_MANAGED_CONFIG=False):
            self.assertEqual(self.post(client, {}).status_code, 404)
        self.factory.assert_not_called()

    def test_only_declared_realms_and_active_configuration_are_probed(self):
        client = self.login(self.admin)
        for invalid in ({'realm': 'unregistered'}, {'realm': ['staff', 'branch']}, {'host': 'other.invalid'},
                        {'login_password': 'different'}):
            self.assertEqual(self.post(client, invalid).status_code, 400)
        self.factory.assert_not_called()

        self.adapter.connection_info.return_value = {'role': 'replica'}
        response = self.post(client, {'realm': 'branch'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['realm'], 'branch')
        self.assertEqual(response.json()['endpoint'], 'replica')
        self.assertEqual(self.realms, ['branch'])
        self.factory.assert_called_once_with(read_only=True)
        self.adapter.probe_base.assert_called_once()
        self.adapter.get_service_account_groups.assert_called_once()
        self.assertTrue(AuditEvent.objects.filter(realm='branch', data__operation='config_directory_check',
                                                  data__status='success').exists())

    def test_failure_is_sanitized_and_repeated_checks_are_limited(self):
        client = self.login(self.admin)
        sensitive = 'fixture-secret-ldap-bind-error'
        self.adapter.probe_base.side_effect = LDAPException(LDAPErrorCode.BIND_FAILED, sensitive)
        for _ in range(5):
            response = self.post(client, {})
            self.assertNotContains(response, sensitive, status_code=503)
        limited = self.post(client, {})
        self.assertEqual(limited.status_code, 429)
        self.assertGreater(int(limited.headers['Retry-After']), 0)
        self.assertEqual(self.realms, ['staff'] * 5)
        records = AuditEvent.objects.filter(realm='staff', data__operation='config_directory_check')
        self.assertTrue(records.filter(data__status='failure').exists())
        self.assertTrue(records.filter(data__status='denied').exists())
        self.assertNotIn(sensitive, str(list(records.values('data'))))

    def test_manual_check_applies_strict_service_account_validation(self):
        client = self.login(self.admin)
        self.adapter.login_user = 'cn=Manager,dc=company,dc=com'
        response = self.post(client, {'realm': 'branch'})
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json()['success'])
        self.assertNotIn(self.adapter.login_user, response.content.decode())
        self.adapter.get_service_account_groups.assert_not_called()
