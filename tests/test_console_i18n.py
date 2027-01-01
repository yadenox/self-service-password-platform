from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from apps.control.approval_models import ApprovalRequest
from apps.control.config_documents import document_tools
from apps.control.config_forms import ManagedSettingsForm
from apps.control.config_reference import example_notes
from apps.control.config_text import field_choices
from apps.control.models import ControlIdentity
from apps.control.permissions import bootstrap_roles, grant_role
from apps.control.presentation import group_label, provider_label
from utils.config import get_config
from utils.config.managed import describe_managed_fields
from utils.graph_mail import GRAPH_BACKEND


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True, CONSOLE_MFA_REQUIRED=False)
class ConsoleI18nTests(TestCase):
    def setUp(self):
        self.enterContext(override(settings.LANGUAGE_CODE))
        cache.clear()
        self.addCleanup(cache.clear)

    def sign_in(self, role='system'):
        bootstrap_roles()
        password = 'offline-console-test-password'
        user = get_user_model().objects.create_user('console-i18n-admin', password=password)
        if role == 'system':
            grant_role(user, 'system')
        else:
            grant_role(user, role, 'default')
        if role == 'approver':
            ControlIdentity.objects.create(user=user, realm='default', stable_id='reviewer-directory-id')
        response = self.client.post(reverse('console_login'), {'username': user.username, 'password': password})
        self.assertRedirects(response, reverse('console_home'))

    def test_form_labels_and_sign_in_failure_follow_the_current_language(self):
        url = reverse('console_login')
        self.assertEqual(str(self.client.get(url).context['form'].fields['username'].label), '管理员账号')

        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        self.assertEqual(str(self.client.get(url).context['form'].fields['username'].label), 'Administrator account')
        response = self.client.post(url, {'username': 'unknown-admin', 'password': 'invalid-password'})
        self.assertContains(response, 'The username or password is incorrect', status_code=401)

        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'zh-hans'
        self.assertEqual(str(self.client.get(url).context['form'].fields['username'].label), '管理员账号')

    def test_approval_labels_follow_locale_without_translating_record_values(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        self.sign_in('approver')
        row = ApprovalRequest.objects.create(
            realm='default', requester='待审批', stable_id='approval-subject',
            operation=ApprovalRequest.Operation.RESET, expires_at=timezone.now() + timedelta(minutes=10),
        )
        page = self.client.get(reverse('console_approvals'))
        self.assertEqual(page.status_code, 200)
        item = page.context['page'][0]
        self.assertEqual(item.console_operation, 'Reset password')
        self.assertEqual(item.console_status, 'Pending approval')
        self.assertEqual(item.operation, ApprovalRequest.Operation.RESET)
        self.assertEqual(item.requester, '待审批')
        row.refresh_from_db()
        self.assertEqual(row.status, ApprovalRequest.Status.PENDING)

    def test_settings_use_translated_group_names_and_stable_group_ids(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        self.sign_in()
        response = self.client.get(reverse('console_settings'))
        self.assertEqual(response.status_code, 200)
        groups = {group['id']: group['label'] for group in response.context['groups']}
        self.assertEqual(groups['default.ldap'], 'Default directory · Connection settings')
        self.assertEqual(response.context['document_tools']['labels']['ldap.host'], 'Primary directory host')
        self.assertContains(response, 'Replace service account password')
        self.assertContains(response, 'Enter the service account password for the new connection target.')

        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'zh-hans'
        response = self.client.get(reverse('console_settings'))
        groups = {group['id']: group['label'] for group in response.context['groups']}
        self.assertEqual(groups['default.ldap'], '默认目录 · 连接设置')
        self.assertEqual(response.context['document_tools']['labels']['ldap.host'], '主目录地址')

    def test_built_in_field_metadata_changes_language_without_changing_source_text(self):
        config = get_config().to_dict()
        config['realms'] = {'research': {'label': '显示名称'}}
        config['branding'] = {'name': '服务名称'}
        rows = describe_managed_fields(config)
        by_path = {row['path']: row for row in rows}
        teams = by_path['realms.research.notifications.office.teams.client_secret']
        slack = by_path['realms.research.notifications.office.slack.workspace_id']
        entra = by_path['realms.research.oauth_providers.entra.directory_attribute']
        name = by_path['branding.name']
        mode = by_path['branding.title_mode']
        custom = {**teams, 'path': 'realms.research.extensions.example.credential'}

        zh = document_tools(rows, native=True)
        with override('en'):
            en = document_tools(rows, native=True)
            form = ManagedSettingsForm([name, mode, teams, slack, entra, custom])
            self.assertEqual(form.fields[name['path']].label, 'Service name')
            self.assertIn('custom title mode', form.fields[name['path']].help_text)
            self.assertEqual(form.initial[name['path']], '服务名称')
            self.assertEqual(dict(form.fields[mode['path']].choices)['custom'], 'Custom title')
            self.assertEqual(form.fields[teams['path']].label, 'Teams bot client secret')
            self.assertIn('switching tenants', form.fields[teams['path']].help_text)
            self.assertEqual(form.fields[slack['path']].label, 'Slack workspace ID')
            self.assertEqual(form.fields[entra['path']].label, 'Directory binding attribute')
            self.assertIn('tenant GUID and user object GUID', form.fields[entra['path']].help_text)
            self.assertEqual(form.fields[custom['path']].label, teams['label'])
            self.assertEqual(dict(field_choices(by_path['approvals.realms']))['research'], '显示名称')
            self.assertEqual(group_label(by_path['realms.research.ldap.host']), 'Directory realm research · Connection settings')
            self.assertEqual(group_label(by_path['realms.research.oauth_providers.larksuite.tenant_key']),
                             'Directory realm research · Lark')
            self.assertEqual(group_label(by_path['realms.research.oauth_providers.wework.corp_id']),
                             'Directory realm research · WeCom')
            self.assertEqual(provider_label('wework', '企业微信', kind='office'), 'WeCom')
            self.assertEqual(provider_label('wework', '租户通知', kind='office'), '租户通知')
        self.assertEqual(
            {row['id']: row['text'] for row in en['sections']},
            {row['id']: row['text'] for row in zh['sections']},
        )
        self.assertEqual(en['labels'][teams['path']], 'Teams bot client secret')
        self.assertEqual(zh['labels'][teams['path']], 'Teams 机器人客户端密钥')
        for path in ('mfa.radius.secret', 'mfa.radius.port'):
            self.assertEqual(en['hints'][path], example_notes('en')[path])

    def test_integrations_show_lark_and_entra_requirements_in_english(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        self.sign_in()
        response = self.client.get(reverse('console_integrations'))
        self.assertContains(response, 'Register this URL as the Lark web app home page.')
        lark = next(platform for platform in response.context['platforms'] if platform['id'] == 'larksuite')
        self.assertEqual(dict(lark['credential_fields'])['tenant_key'], 'Lark tenant identifier')
        self.assertEqual(lark['mapping'], ('Verified Lark User ID',))
        self.assertEqual(lark['config_key'], 'oauth_providers.larksuite')
        self.assertFalse(lark['can_test_token'])
        entra = next(platform for platform in response.context['platforms'] if platform['id'] == 'entra')
        self.assertEqual(dict(entra['credential_fields']), {
            'tenant_id': 'Tenant ID', 'client_id': 'Client ID', 'client_secret': 'Client secret',
        })
        self.assertIn('Directory binding attribute', entra['missing'])
        self.assertEqual(entra['mapping'], ('Microsoft Entra ID directory binding',))
        self.assertFalse(entra['can_test_token'])

        slack = next(platform for platform in response.context['platforms'] if platform['id'] == 'slack')
        self.assertEqual(dict(slack['credential_fields'])['workspace_id'], 'Slack workspace ID')
        self.assertEqual(slack['mapping'], ('Slack workspace and user ID binding',))
        lineworks = next(platform for platform in response.context['platforms'] if platform['id'] == 'lineworks')
        self.assertEqual(dict(lineworks['credential_fields'])['tenant_id'], 'LINE WORKS tenant ID')
        self.assertEqual(lineworks['mapping'], ('LINE WORKS tenant and user ID binding',))

    @override_settings(PUBLIC_ORIGIN='https://testserver', SSPP_MANAGED_CONFIG=False)
    def test_saml_integrations_show_dedicated_acs_and_public_metadata_only(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        self.sign_in()
        config = get_config()
        with patch.dict(config._config, {
            'oauth': {**config.get_dict('oauth'), 'redirect_url_prefix': '/not-an-oauth-callback'},
            'oauth_providers': {**config.get_dict('oauth_providers'), 'saml': {
                'sp_entity_id': 'urn:fixture:sspp', 'sp_signing_private_key': 'private-key-fixture',
            }},
        }):
            response = self.client.get(reverse('console_integrations'))
        self.assertContains(response, 'Assertion Consumer Service (ACS) URL')
        self.assertNotContains(response, 'private-key-fixture')
        provider = next(platform for platform in response.context['platforms'] if platform['id'] == 'saml')
        self.assertEqual(provider['protocol'], 'saml')
        links = dict(provider['links'])
        self.assertEqual(links['Assertion Consumer Service (ACS) URL'], 'https://testserver/sso/saml/default/acs')
        self.assertEqual(links['Service provider metadata URL'], 'https://testserver/sso/saml/default/metadata')
        self.assertEqual(links['Service provider entity ID'], 'urn:fixture:sspp')
        self.assertFalse(provider['credential_fields'])
        self.assertFalse(provider['can_test_token'])

    @override_settings(EMAIL_BACKEND=GRAPH_BACKEND)
    def test_configuration_center_reports_graph_without_exposing_its_credentials(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        self.sign_in()
        response = self.client.get(reverse('console_settings'), {'group': 'email'})
        self.assertContains(response, 'Email is delivered through Microsoft Graph.')
        self.assertNotContains(response, 'SSPP_GRAPH_CLIENT_SECRET')

    def test_diagnostics_show_radius_status_without_its_connection_details(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        self.sign_in('operator')
        config = get_config()
        with patch.dict(config._config, {'mfa': {**config.get_dict('mfa'), 'radius': {
            'enabled': True, 'host': 'radius-fixture.invalid', 'secret': 'fixture-radius-secret',
        }}}):
            response = self.client.get(reverse('console_diagnostics'))
        self.assertContains(response, 'Additional RADIUS verification')
        self.assertIs(dict(response.context['rows'])['Additional RADIUS verification'], True)
        self.assertNotContains(response, 'radius-fixture.invalid')
        self.assertNotContains(response, 'fixture-radius-secret')

    def test_approval_notice_fields_are_realm_scoped_and_start_disabled(self):
        config = get_config().to_dict()
        config['realms'] = {'research': {'label': 'Research'}, 'staff': {'label': 'Staff'}}
        with override('en'):
            rows = {row['path']: row for row in describe_managed_fields(config)}
            for realm in ('research', 'staff'):
                section = f'realms.{realm}.notifications.approvals'
                self.assertEqual(rows[f'{section}.channels']['value'], [])
                self.assertEqual(rows[f'{section}.reviewers']['value'], [])
                self.assertEqual(dict(field_choices(rows[f'{section}.channels'])), {
                    'slack': 'Slack', 'teams': 'Microsoft Teams',
                })
                self.assertEqual(group_label(rows[f'{section}.reviewers']), f'Directory realm {realm} · Approval notifications')
            self.assertNotIn('notifications.approvals.channels', rows)

    def test_directory_check_failure_localizes_the_json_message(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        self.sign_in()
        with patch('apps.control.config_directory._probe_directory', return_value=None):
            response = self.client.post(reverse('console_config_directory_check'))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {
            'success': False, 'realm': 'default',
            'message': 'The directory connection, employee search base, or service account group check failed. '
                       'Check the running configuration.',
        })

    def test_signed_in_default_brand_follows_locale_and_custom_brand_is_preserved(self):
        templates = deepcopy(settings.TEMPLATES)
        templates[0]['OPTIONS']['context_processors'].append('apps.password_manager.branding.branding')
        self.enterContext(override_settings(TEMPLATES=templates))
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        self.sign_in()
        url = reverse('console_home')
        config = get_config()
        app = config.get_dict('app')
        with patch.dict(config._config, {'app': {**app, 'title': '账号自助服务'}, 'branding': {}}):
            self.assertEqual(self.client.get(url).context['brand']['name'], 'Account Self-Service')
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'zh-hans'
            self.assertEqual(self.client.get(url).context['brand']['name'], '账号自助服务')

        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        with patch.dict(config._config, {'branding': {'name': '北辰服务'}}):
            self.assertEqual(self.client.get(url).context['brand']['name'], '北辰服务')
