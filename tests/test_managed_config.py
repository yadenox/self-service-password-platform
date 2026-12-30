import json
from copy import deepcopy
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.control.config_forms import ManagedSettingsForm
from apps.control.config_yaml import parse_managed_yaml
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.managed import describe_managed_fields, managed_fields, merge_overrides, safe_diff, validate_overrides
from utils.config.realms import use_realm


class ManagedConfigurationTests(SimpleTestCase):
    def setUp(self):
        self.baseline = deepcopy(get_config().to_dict())
        self.environ = {'APP_ENV': 'dev', 'APP_TITLE': 'private-environment-value'}

    def schema(self, overrides=None):
        return {row['path']: row for row in describe_managed_fields(self.baseline, overrides)}

    def test_login_settings_share_typed_form_and_yaml_validation(self):
        self.baseline['oauth_providers']['oidc'] = {
            'issuer': 'https://login.example.invalid', 'client_id': 'deployed-id',
            'allowed_email_domains': ['example.invalid'], 'client_secret': 'synthetic',
        }
        rows = self.schema()
        trust = 'oauth_providers.oidc.console_login'
        self.assertIs(rows[trust]['value'], False)
        self.assertEqual(rows['login.primary']['value'], 'auto')
        changes = {'login.labels.oidc': '公司统一登录', 'login.show_local_admin': False,
                   'login.primary': 'directory', 'login.order': ['oidc', 'directory']}
        selected = [rows[path] for path in changes]
        parsed = parse_managed_yaml(
            'login: {labels: {oidc: 公司统一登录}, show_local_admin: false, '
            'primary: directory, order: [oidc, directory]}', selected)
        self.assertEqual(parsed, changes)
        effective, _ = validate_overrides(self.baseline, {**parsed, trust: True}, self.environ)
        self.assertIs(effective.get(trust), True)
        for path, value in [('login.order', ['oidc', 'oidc']), ('login.primary', 'unknown'),
                            ('login.labels.oidc', 'x' * 49), (trust, 'false')]:
            with self.subTest(path=path), self.assertRaises(ConfigurationError):
                validate_overrides(self.baseline, {path: value}, self.environ)

    def test_business_changes_are_typed_and_leave_parsed_yaml_unchanged(self):
        original = deepcopy(self.baseline)
        overrides = {
            'app.title': '${APP_TITLE}',
            'branding.name': '员工服务',
            'branding.theme.primary_color': '#1240cc',
            'password_policy.min_length': 12,
            'password_policy.forbidden_patterns': ['offlinetest'],
            'auth.session_timeout': 180,
            'security.rate_limiting.user.max_attempts': 3,
        }
        with patch('utils.ldap.factory.LDAPFactory.create_adapter', side_effect=AssertionError('LDAP connection')):
            effective, runtime = validate_overrides(self.baseline, overrides, self.environ)
        for path, value in overrides.items():
            self.assertEqual(effective.get(path), value)
        self.assertEqual(runtime['SESSION_COOKIE_AGE'], 180)
        self.assertEqual(effective.get('ldap.host'), self.baseline['ldap']['host'])
        self.assertEqual(self.baseline, original)
        self.assertNotEqual(get_config().get('app.title'), '${APP_TITLE}')

    def test_form_and_yaml_share_normalization_and_report_the_source(self):
        self.baseline.pop('branding', None)
        self.baseline['password_policy']['min_length'] = 6
        rows = self.schema()
        name = 'branding.name'
        radius = rows['branding.theme.border_radius']
        self.assertEqual((radius['value'], radius['source']), (8, 'default'))
        legacy = rows['password_policy.min_length']
        self.assertEqual((legacy['current_value'], legacy['source'], legacy['status']), (6, 'deployment', 'invalid'))

        form = ManagedSettingsForm([rows[name]], {'config-branding.name': '  Fixture  '})
        self.assertTrue(form.is_valid())
        adjustments = {'branding.name': 'Fixture'}
        self.assertEqual(form.changes(), adjustments)
        self.assertEqual(parse_managed_yaml('branding: {name: "  Fixture  "}', [rows[name]]), adjustments)
        self.assertEqual(self.schema(adjustments)[name]['source'], 'managed')

    def test_managed_field_cannot_change_unapproved_runtime_setting(self):
        from utils.config.managed_runtime import managed_runtime_changes

        with self.assertRaises(ConfigurationError) as rejected:
            managed_runtime_changes({}, {'SECRET_KEY': 'unapproved'})
        self.assertEqual(rejected.exception.field, 'managed.runtime')

    def test_transport_origin_and_callback_reach_runtime(self):
        self.baseline['app'].pop('allowed_hosts', None)
        self.baseline['notifications'] = {'email': {'host': 'old.invalid', 'host_user': 'user',
                                                     'host_password': 'original'}}
        edits = {'oauth.home_url': 'https://portal.example.invalid', 'oauth.redirect_url_prefix': '/unlockAccount',
                 'notifications.email.host': 'new.invalid', 'notifications.email.port': 587,
                 'notifications.email.use_tls': True, 'notifications.email.use_ssl': False}
        with self.assertRaises(ConfigurationError) as error:
            validate_overrides(self.baseline, edits, self.environ)
        self.assertEqual(error.exception.field, 'notifications.email.host_password')
        edits['notifications.email.host_password'] = 'replacement'
        config, runtime = validate_overrides(self.baseline, edits, self.environ)
        self.assertEqual(config.get('oauth.redirect_url_prefix'), '/unlockAccount')
        self.assertEqual(runtime['PUBLIC_ORIGIN'], edits['oauth.home_url'])
        self.assertEqual(runtime['ALLOWED_HOSTS'], ['portal.example.invalid'])
        self.assertEqual(runtime['CSRF_TRUSTED_ORIGINS'], [edits['oauth.home_url']])
        self.assertEqual(runtime['EMAIL_HOST'], 'new.invalid')
        self.assertTrue(runtime['EMAIL_USE_TLS'])
        self.assertEqual(runtime['EMAIL_PORT'], 587)
        for invalid in ({'oauth.redirect_url_prefix': '/login'}, {'notifications.email.port': 70000},
                        {'notifications.email.use_ssl': True}, {'notifications.expiry.schedule.realms': ['absent']}):
            with self.subTest(invalid=invalid), self.assertRaises(ConfigurationError):
                validate_overrides(self.baseline, {**edits, **invalid}, self.environ)

    def test_base_and_override_lists_cannot_be_mutated_through_the_candidate(self):
        overrides = {'password_policy.forbidden_patterns': ['sample']}
        config = merge_overrides(self.baseline, overrides)
        config.get('password_policy.forbidden_patterns').append('additional')
        config.get_dict('ldap')['host'] = 'candidate-only.invalid'
        self.assertEqual(overrides['password_policy.forbidden_patterns'], ['sample'])
        self.assertNotEqual(self.baseline['ldap']['host'], 'candidate-only.invalid')

    def test_rejects_locked_paths_whole_sections_and_unknown_or_injected_fields(self):
        paths = (
            'APP_ENV', 'app.secret_key', 'app.debug', 'app.trust_proxy_headers',
            'control.database.name', 'cache.backend', 'cache.redis.url', 'ldap.unregistered',
            'webhooks.url', 'notifications.email.unknown',
            'password_policy.forbidden_password_file', 'password_policy.forbidden_regex',
            'security.session.check_user_agent', 'mock.enabled',
            'mock.scope.allowed_groups', 'app', 'realms.nonexistent.recovery.reset', 'unlisted-credential-token',
        )
        for path in paths:
            with self.subTest(path=path), self.assertRaises(ConfigurationError) as rejected:
                merge_overrides(self.baseline, {path: 'private-untrusted-value'})
            self.assertEqual(rejected.exception.field, 'managed.overrides')
            self.assertNotIn('private-untrusted-value', str(rejected.exception))
            self.assertNotIn('unlisted-credential-token', str(rejected.exception))

    def test_rejects_type_confusion_blank_credentials_and_unsupported_values(self):
        for path, value in (
            ('password_policy.min_length', True), ('password_policy.min_length', '12'),
            ('password_policy.require_uppercase', 1), ('app.landing_page', 'https://unexpected.invalid/'),
            ('app.title', 'bad\0title'), ('oauth_providers.wework.agent_secret', ''),
            ('notifications.expiry.days', ['7']), ('approvals.operations', ['reset', 'reset']),
            ('security.rate_limiting.ip.max_attempts', 0), ('branding.theme.primary_color', 'blue'),
            ('recovery.reset', {'unexpected': 'private-nested-value'}),
        ):
            with self.subTest(path=path), self.assertRaises(ConfigurationError) as rejected:
                merge_overrides(self.baseline, {path: value})
            self.assertEqual(rejected.exception.field, path)
            self.assertNotIn('private-nested-value', str(rejected.exception))

    def test_only_same_origin_static_image_paths_are_managed(self):
        for path in ('branding.logo', 'branding.favicon'):
            for value in ('img/logo.png', '/static/img/logo.PNG', 'img/site/favicon.ico', ''):
                with self.subTest(path=path, value=value):
                    self.assertEqual(merge_overrides(self.baseline, {path: value}).get(path), value)
            for value in (
                '/etc/print.png', '../private.png', '/static/img/../private.png', '/static/%2e%2e/private.png',
                'https://unexpected.invalid/main.png', '//unexpected.invalid/main.png', 'data:image/png;base64,a',
                '/static/site.svg', '/static/img/main.png?content=external', 'img\\main.png',
            ):
                with self.subTest(path=path, value=value), self.assertRaises(ConfigurationError):
                    merge_overrides(self.baseline, {path: value})

    def test_branding_choices_and_public_support_values_are_typed(self):
        overrides = {
            'branding.title_mode': 'organization',
            'branding.name': '账号自助服务',
            'branding.organization': '示例公司',
            'branding.account.display_name': False,
            'branding.account.domain_display': 'always',
            'branding.account.username_format': 'upn',
            'branding.account.show_login_method': False,
            'branding.office_client.show_switch_account': True,
            'branding.office_client.show_logout': False,
            'branding.support.email': 'support+accounts@example.invalid',
            'branding.support.phone': '+86 (010) 1234-5678',
        }
        effective, _ = validate_overrides(self.baseline, overrides, self.environ)
        rows = self.schema(overrides)
        for path, value in overrides.items():
            with self.subTest(path=path):
                self.assertEqual(effective.get(path), value)
                self.assertEqual(rows[path]['value'], value)
        for path, value in (
            ('branding.title_mode', ''), ('branding.title_mode', 'invalid'),
            ('branding.account.domain_display', True), ('branding.account.username_format', 'mail'),
            ('branding.account.display_name', 'false'), ('branding.office_client.show_logout', 0),
            ('branding.support.email', 'mailto:support@example.invalid'),
            ('branding.support.email', 'support@example.invalid?bcc=other@example.invalid'),
            ('branding.support.email', 'support@example.invalid\nBcc: nobody@example.invalid'),
            ('branding.support.phone', 'tel:+86123456'), ('branding.support.phone', 'javascript:123'),
        ):
            with self.subTest(path=path, value=value), self.assertRaises(ConfigurationError) as rejected:
                merge_overrides(self.baseline, {path: value})
            self.assertEqual(rejected.exception.field, path)

    def test_branding_value_inherits_per_realm_and_validates_custom_title(self):
        self.baseline['branding'] = {'name': '企业服务', 'account': {'show_login_method': True}}
        self.baseline['realms'] = {
            realm: {'ldap': deepcopy(self.baseline['ldap']), 'oauth_providers': deepcopy(self.baseline['oauth_providers'])}
            for realm in ('internal', 'contractors')
        }
        scope = 'realms.internal.branding'
        overrides = {f'{scope}.title_mode': 'custom', f'{scope}.account.show_login_method': False}
        effective, _ = validate_overrides(self.baseline, overrides, self.environ)
        self.assertIs(effective.get(f'{scope}.account.show_login_method'), False)
        self.assertIs(self.schema(overrides)[f'{scope}.account.show_login_method']['value'], False)
        self.assertIs(self.schema(overrides)['realms.contractors.branding.account.show_login_method']['value'], True)
        self.assertEqual(self.schema(overrides)[f'{scope}.name']['value'], '企业服务')
        del self.baseline['branding']['name']
        with self.assertRaises(ConfigurationError) as rejected:
            validate_overrides(self.baseline, overrides, self.environ)
        self.assertEqual(rejected.exception.field, f'{scope}.name')

    def test_yaml_branding_validation_applies_to_startup(self):
        for branding, field in (
            ({'title_mode': 'unsafe'}, 'branding.title_mode'),
            ({'office_client': {'show_logout': 'true'}}, 'branding.office_client.show_logout'),
            ({'account': {'domain_display': []}}, 'branding.account.domain_display'),
            ({'support': {'email': 'https://example.invalid'}}, 'branding.support.email'),
        ):
            with self.subTest(field=field), self.assertRaises(ConfigurationError) as rejected:
                self.baseline['branding'] = branding
                validate_overrides(self.baseline, {}, self.environ)
            self.assertEqual(rejected.exception.field, field)

    def test_editing_other_brand_fields_does_not_write_implicit_defaults(self):
        self.baseline['app']['title'] = '旧版自助中心'
        self.baseline['branding'] = {'name': '原站点品牌'}
        rows = [row for row in self.schema().values() if row['group'] == '站点与品牌']
        form = ManagedSettingsForm(rows)
        self.assertIsNone(form.initial['branding.title_mode'])
        self.assertEqual(form.fields['branding.title_mode'].choices[0][0], '')
        submitted = {
            form.add_prefix(path): '' if value is None else str(value) for path, value in form.initial.items()
        }
        submitted[form.add_prefix('branding.support.email')] = 'support@example.invalid'
        updated = ManagedSettingsForm(rows, submitted)
        self.assertTrue(updated.is_valid(), updated.errors)
        self.assertEqual(updated.changes(), {'branding.support.email': 'support@example.invalid'})
        self.assertIsNone(merge_overrides(self.baseline, updated.changes()).get('branding.title_mode'))
        submitted[form.add_prefix('branding.title_mode')] = 'auto'
        switched = ManagedSettingsForm(rows, submitted)
        self.assertTrue(switched.is_valid(), switched.errors)
        self.assertEqual(switched.changes()['branding.title_mode'], 'auto')

    def test_write_only_credentials_are_never_exposed_in_views_or_diffs(self):
        path = 'oauth_providers.wework.agent_secret'
        original = 'existing-do-not-return'
        replacement = 'new-do-not-return'
        self.baseline['oauth_providers']['wework']['agent_secret'] = original
        descriptor = self.schema({path: replacement})[path]
        self.assertTrue(descriptor['secret'])
        self.assertTrue(descriptor['configured'])
        self.assertTrue(descriptor['overridden'])
        self.assertIsNone(descriptor['value'])
        self.assertIsNone(descriptor['default'])
        diff = safe_diff(self.baseline, None, {path: replacement})
        self.assertEqual(diff, [{
            'path': path, 'label': descriptor['label'], 'secret': True, 'before': '已配置', 'after': '已配置',
        }])
        serialized = json.dumps({'schema': self.schema({path: replacement}), 'diff': diff}, ensure_ascii=False)
        self.assertNotIn(original, serialized)
        self.assertNotIn(replacement, serialized)
        self.assertNotIn(self.environ['APP_TITLE'], serialized)

    def test_invalid_nested_legacy_value_is_not_echoed_by_reading_schema(self):
        self.baseline['recovery']['reset'] = {'unknown_key': 'private-nested-legacy-data'}
        row = self.schema()['recovery.reset']
        self.assertIsNone(row['value'])
        self.assertIsNone(row['default'])
        self.assertNotIn('private-nested-legacy-data', json.dumps(row))

    def test_only_existing_realms_can_override_fields_and_inheritance_is_preserved(self):
        self.baseline['recovery'] = {
            'reset': ['email'], 'unlock': ['sms'], 'allow_personal_contacts': True,
            'directory': {'email_attribute': 'mail', 'sms_attribute': 'mobile'},
        }
        self.baseline['realms'] = {
            realm: {'ldap': deepcopy(self.baseline['ldap']), 'oauth_providers': deepcopy(self.baseline['oauth_providers'])}
            for realm in ('internal', 'contractors')
        }
        override = 'realms.internal.recovery.reset'
        candidate = merge_overrides(self.baseline, {override: ['totp']})
        with use_realm('internal', config=candidate):
            self.assertEqual(candidate.get('recovery.reset'), ['totp'])
            self.assertEqual(candidate.get('recovery.unlock'), ['sms'])
            self.assertEqual(candidate.get('recovery.directory.email_attribute'), 'mail')
            self.assertIs(candidate.get('recovery.allow_personal_contacts'), True)
        with use_realm('contractors', config=candidate):
            self.assertEqual(candidate.get('recovery.reset'), ['email'])
            self.assertEqual(candidate.get('recovery.unlock'), ['sms'])
        paths = {field.path for field in managed_fields(self.baseline)}
        self.assertIn(override, paths)
        self.assertNotIn('realms.third.recovery.reset', paths)
        self.assertNotIn('recovery', self.baseline['realms']['internal'])
        self.assertEqual(self.schema({override: ['totp']})['realms.internal.recovery.unlock']['value'], ['sms'])

    def test_legacy_nested_rate_defaults_remain_independent(self):
        self.baseline['security']['rate_limiting']['default_max_attempts'] = {'max_attempts': 4, 'window_seconds': 30}
        path = 'security.rate_limiting.default_max_attempts.max_attempts'
        effective, _ = validate_overrides(self.baseline, {path: 2}, self.environ)
        self.assertEqual(effective.get('security.rate_limiting.default_max_attempts'), {'max_attempts': 2, 'window_seconds': 30})
        self.assertEqual(self.baseline['security']['rate_limiting']['default_max_attempts']['max_attempts'], 4)

    def test_validates_password_policy_and_runtime_dependencies_in_full(self):
        for overrides, field in (
            ({'password_policy.min_length': 24, 'password_policy.max_length': 12}, 'password_policy.max_length'),
            ({'approvals.enabled': True}, 'approvals.enabled'),
            ({'notifications.email.host_password': 'replacement-only'}, 'notifications.email.host_user'),
        ):
            with self.subTest(field=field), self.assertRaises(ConfigurationError) as rejected:
                validate_overrides(self.baseline, overrides, self.environ)
            self.assertEqual(rejected.exception.field, field)
        self.baseline['password_policy']['forbidden_regex'] = ['(']
        with self.assertRaises(ConfigurationError) as rejected:
            validate_overrides(self.baseline, {'app.title': 'Managed title'}, self.environ)
        self.assertEqual(rejected.exception.field, 'password_policy.forbidden_regex')
