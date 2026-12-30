from copy import deepcopy
from unittest.mock import Mock, patch

from requests import Response
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.control.audit_models import AuditEvent
from apps.control.integration_probe import TokenProbeResult
from apps.control.permissions import bootstrap_roles, grant_role
from utils.config import get_config
from utils.config.config_manager import ConfigManager


_ORIGIN = 'https://password.example.test:9443'
_SECRET = 'offline-integration-secret'
_WEWORK = {'corp_id': 'corp-offline', 'agent_id': 123, 'agent_secret': _SECRET}
_PASSWORD = 'local-console-integration-password'


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=False, PUBLIC_ORIGIN=_ORIGIN)
class ConsoleIntegrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.config = get_config()
        self.data = deepcopy(self.config.to_dict())
        self.data.pop('realms', None)
        self.data['auth'].pop('provider', None)
        self.data['auth']['providers'] = ['wework']
        self.data['oauth_providers'] = {'wework': deepcopy(_WEWORK)}
        self.data['oauth'].pop('user_identifier_mapping', None)
        self.data['oauth']['redirect_url_prefix'] = '/resetPassword'
        self.enterContext(patch.object(self.config, '_config', self.data))
        self.url = reverse('console_integrations')

    def user(self, name, role, realm=None, client=None):
        bootstrap_roles()
        user = get_user_model().objects.create_user(name, password=_PASSWORD)
        grant_role(user, role, realm)
        client = self.client if client is None else client
        login = reverse('console_login')
        client.get(login)
        response = client.post(login, {
            'username': name, 'password': _PASSWORD,
            'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        })
        self.assertRedirects(response, reverse('console_home'))
        return user

    def _multi_realm(self):
        self.data['realms'] = {
            'east': {
                'label': '东区目录',
                'providers': ['wework', 'oidc'],
                'oauth_providers': {
                    'wework': {**_WEWORK, 'scope': 'snsapi_base'},
                    'oidc': {
                        'issuer': 'https://identity.example.test', 'client_id': 'client-offline',
                        'client_secret': 'offline-oidc-secret', 'allowed_email_domains': ['example.test'],
                    },
                },
                'oauth': {'user_identifier_mapping': {'wework': {'primary': 'userid', 'fallback': []}}},
            },
            'west': {
                'label': '西区目录',
                'providers': ['feishu'],
                'oauth_providers': {'feishu': {'app_id': 'cli_offline'}},
            },
        }

    @staticmethod
    def platform(response, provider):
        return next(item for item in response.context['platforms'] if item['id'] == provider)

    def test_admin_sees_runtime_links_and_readable_setup_for_unregistered_app(self):
        self.user('manager', 'system')
        response = self.client.get(self.url, HTTP_HOST='testserver')
        self.assertContains(response, '应用集成')
        self.assertContains(response, 'password.example.test')
        self.assertContains(response, f'{_ORIGIN}/')
        self.assertContains(response, '复制可信域名')
        self.assertNotContains(response, _SECRET)
        self.assertNotContains(response, 'corp-offline')
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(response.context['domain'], 'password.example.test')
        links = dict(self.platform(response, 'wework')['links'])
        self.assertEqual(links['授权回调 URL'], f'{_ORIGIN}/resetPassword')
        self.assertContains(response, f'<textarea id="setup-wework-callback" rows="2" readonly>{_ORIGIN}/resetPassword</textarea>')
        self.assertEqual(links['应用主页'], f'{_ORIGIN}/auth/wework?next=serviceCenter')
        self.assertEqual(links['重置密码菜单'], f'{_ORIGIN}/auth/wework?next=resetPassword')
        self.assertEqual(links['解锁账号菜单'], f'{_ORIGIN}/auth/wework?next=unlockAccount')
        self.assertEqual(links['安全中心菜单'], f'{_ORIGIN}/auth/wework?next=security')
        self.assertEqual(links['操作记录菜单'], f'{_ORIGIN}/auth/wework?next=history')
        self.assertEqual(links['修改密码菜单（需原密码）'], f'{_ORIGIN}/changePassword')
        feishu = self.platform(response, 'feishu')
        self.assertEqual(feishu['missing'], ['应用 ID', '应用 Secret'])
        self.assertFalse(feishu['enabled'])
        self.assertFalse(feishu['can_test_token'])
        self.assertEqual(dict(feishu['links'])['启用后的回调 URL'], f'{_ORIGIN}/resetPassword?entry=default.feishu')
        self.assertContains(response, '打开飞书开发者后台')

    def test_platform_checklists_copy_provider_specific_values_and_scope_codes(self):
        self._multi_realm()
        self.data['realms']['east']['providers'].extend(['ding', 'feishu'])
        self.data['realms']['east']['oauth_providers'].update({
            'ding': {'corp_id': 'never-render-ding-corp', 'app_id': 4321,
                     'app_key': 'never-render-ding-key', 'app_secret': 'never-render-ding-secret'},
            'feishu': {'app_id': 'never-render-feishu-id', 'app_secret': 'never-render-feishu-secret'},
        })
        self.data['realms']['east']['oauth']['user_identifier_mapping'].update({
            'ding': {'primary': 'orgEmail', 'fallback': ['mobile']},
            'feishu': {'primary': 'userid', 'fallback': ['mobile']},
        })
        self.user('checklist-manager', 'system')
        page = self.client.get(self.url, {'realm': 'east'})
        feishu = self.platform(page, 'feishu')
        groups = {title: dict((key, value) for key, _, value in fields) for title, fields, _ in feishu['setup_groups']}
        self.assertEqual(groups['应用功能 · 网页应用']['home'], f'{_ORIGIN}/auth/feishu?realm=east&next=serviceCenter')
        self.assertEqual(groups['安全设置'], {'callback': f'{_ORIGIN}/resetPassword?entry=east.feishu', 'origin': _ORIGIN})
        self.assertContains(page, '重定向 URL（必填）')
        self.assertContains(page, 'H5 可信域名（仅 JSAPI 使用）')
        self.assertContains(page, '「事件与回调」留空')
        self.assertContains(page, '获取用户受雇信息')
        self.assertContains(page, 'data-copy-field="setup-feishu-origin"')
        self.assertEqual({value for _, _, value in feishu['permission_codes']}, {
            'contact:contact.base:readonly', 'contact:user.employee:readonly',
            'contact:user.employee_id:readonly', 'contact:user.phone:readonly',
        })
        ding = self.platform(page, 'ding')
        self.assertEqual({value for _, _, value in ding['permission_codes']}, {
            'qyapi_base', 'qyapi_get_member', 'fieldEmail', 'fieldMobile',
        })
        self.assertContains(page, '应用首页地址及 PC 端首页地址')
        self.assertContains(page, 'data-copy-field="permission-ding-email"')
        self.assertContains(page, 'data-copy-field="menu-ding-1"')
        self.assertNotContains(page, 'never-render-')

    def test_feishu_email_permission_follows_primary_or_fallback_mapping(self):
        self.data['oauth']['user_identifier_mapping'] = {'feishu': {'primary': 'open_id', 'fallback': ['email']}}
        self.user('email-manager', 'system')
        page = self.client.get(self.url)
        self.assertContains(page, 'data-copy-field="permission-feishu-email"')
        feishu = self.platform(page, 'feishu')
        self.assertIn(('email', '获取用户邮箱信息（当前映射需要）', 'contact:user.email:readonly'), feishu['permission_codes'])
        self.assertNotContains(page, 'data-copy-field="permission-feishu-mobile"')

    def test_runtime_callback_matches_generated_link_for_selected_realm(self):
        self._multi_realm()
        self.data['oauth']['redirect_url_prefix'] = '/unlockAccount'
        self.user('manager', 'system')
        response = self.client.get(self.url, {'realm': 'east'})
        wework = self.platform(response, 'wework')
        self.assertTrue(wework['enabled'])
        self.assertFalse(wework['missing'])
        self.assertFalse(wework['invalid'])
        self.assertEqual(wework['mapping'], ('userid',))
        self.assertContains(response, 'snsapi_base')
        self.assertContains(response, '静默授权使用企业微信 UserID')
        callback = f'{_ORIGIN}/unlockAccount?entry=east.wework'
        links = dict(wework['links'])
        self.assertEqual(links['授权回调 URL'], callback)
        self.assertEqual(links['应用主页'], f'{_ORIGIN}/auth/wework?realm=east&next=serviceCenter')
        self.assertEqual(links['修改密码菜单（需原密码）'], f'{_ORIGIN}/changePassword?realm=east')
        self.assertEqual(dict(self.platform(response, 'oidc')['links'])['授权回调 URL'],
                         f'{_ORIGIN}/unlockAccount?entry=east.oidc')

        selected = Mock()
        selected.get_auth_config.return_value = {'provider_type': 'wework', 'redirect_url': callback}
        with patch('apps.password_manager.views._oauth_provider', return_value=selected):
            self.assertEqual(self.client.get(reverse('auth_wework'), {'realm': 'east', 'next': 'serviceCenter'}).status_code, 200)
        selected.get_auth_config.assert_called_once_with(_ORIGIN, callback)

    def test_access_follows_console_role_and_directory_scope(self):
        self._multi_realm()
        self.assertRedirects(self.client.get(self.url), reverse('console_login'))
        auditor = Client()
        self.user('auditor', 'auditor', 'east', auditor)
        self.assertNotContains(auditor.get(reverse('console_home')), self.url)
        self.assertEqual(auditor.get(self.url).status_code, 403)

        self.user('operator', 'operator', 'east')
        response = self.client.get(self.url)
        self.assertContains(response, '东区目录')
        self.assertNotContains(response, '西区目录')
        self.assertNotContains(response, '测试连接')
        self.assertNotContains(response, '打开此平台的设置')
        self.assertEqual(self.client.get(self.url, {'realm': 'west'}).status_code, 403)
        self.assertEqual(self.client.post(reverse('console_integration_check', args=['wework']), {'realm': 'east'}).status_code, 403)

        system = Client()
        self.user('manager', 'system', client=system)
        response = system.get(self.url, {'realm': 'west'})
        self.assertContains(response, '西区目录')
        self.assertTrue(self.platform(response, 'feishu')['enabled'])
        self.assertEqual(self.platform(response, 'feishu')['missing'], ['应用 Secret'])
        self.assertEqual(system.get(self.url, {'realm': 'absent'}).status_code, 404)

    @override_settings(SSPP_MANAGED_CONFIG=True)
    def test_settings_link_available_without_initial_provider_section(self):
        self.user('manager', 'system')
        baseline = ConfigManager()
        baseline._config = deepcopy(self.data)
        self.data['oauth_providers']['feishu'] = {'app_id': 'cli_missing_baseline', 'app_secret': 'never-render'}
        with patch('apps.control.integrations.get_yaml_baseline', return_value=baseline):
            response = self.client.get(self.url)
            self.assertNotContains(response, 'never-render')
            self.assertNotContains(response, '请先在部署配置中登记应用')
            enabled = self.platform(response, 'wework')
            unregistered = self.platform(response, 'feishu')
            self.assertTrue(enabled['pinned'])
            self.assertTrue(unregistered['pinned'])
            self.assertTrue(unregistered['can_test_token'])
            self.assertTrue(unregistered['settings_url'].startswith(reverse('console_settings')))
            self.assertEqual(self.client.get(enabled['settings_url']).status_code, 200)

    @override_settings(PUBLIC_ORIGIN='https://user:never-render@password.example.test')
    def test_unsafe_origin_and_callback_are_reported_without_reflection(self):
        self.data['oauth']['redirect_url_prefix'] = '/never-render'
        self.user('manager', 'system')
        response = self.client.get(self.url)
        self.assertContains(response, 'oauth.home_url')
        self.assertContains(response, 'oauth.redirect_url_prefix')
        self.assertNotContains(response, 'never-render')
        self.assertFalse(self.platform(response, 'wework')['links'])

    def test_connection_check_needs_post_csrf_and_known_runtime_configuration(self):
        client = Client(enforce_csrf_checks=True)
        self.user('manager', 'system', client=client)
        url = reverse('console_integration_check', args=['wework'])
        csrf = client.cookies['csrftoken'].value
        form = {'realm': 'default', 'csrfmiddlewaretoken': csrf}
        with patch('apps.control.integration_probe.probe_application_token', return_value=TokenProbeResult.SUCCESS) as check:
            self.assertEqual(client.get(url).status_code, 405)
            self.assertEqual(client.post(url, {'realm': 'default'}).status_code, 403)
            self.assertEqual(client.post(url, {**form, 'endpoint': 'https://elsewhere.invalid/'}).status_code, 400)
            self.assertEqual(client.post(url, {**form, 'agent_secret': 'draft-secret'}).status_code, 400)
            self.assertEqual(client.post(url, {**form, 'realm': 'unknown'}).status_code, 400)
            self.assertEqual(client.post(reverse('console_integration_check', args=['oidc']), form).status_code, 404)
            check.assert_not_called()
            success = client.post(url, form)
            self.assertEqual(success.status_code, 200, success.content)
            self.assertTrue(success.json()['success'])
            self.assertNotContains(success, _SECRET)
            check.assert_called_once_with(self.config, 'wework')

        records = AuditEvent.objects.filter(kind='admin', data__operation='app_integration_check')
        self.assertEqual(records.filter(data__status='success', realm='default').count(), 1)
        self.assertEqual(records.filter(data__status='denied').count(), 3)

    def test_limited_connection_check_never_sends_credentials(self):
        self.user('manager', 'system')
        url = reverse('console_integration_check', args=['wework'])
        with patch('apps.control.integrations._credential_attempt_allowed', return_value=(False, 42)), \
                patch('apps.control.integration_probe.probe_application_token') as check:
            response = self.client.post(url, {'realm': 'default'})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response['Retry-After'], '42')
        check.assert_not_called()

    @override_settings(SSPP_MANAGED_CONFIG=True)
    def test_registered_disabled_app_can_check_only_its_runtime_realm(self):
        self._multi_realm()
        self.data['realms']['west']['oauth_providers']['wework'] = deepcopy(_WEWORK)
        self.user('manager', 'system')
        baseline = ConfigManager()
        baseline._config = deepcopy(self.data)
        with patch('apps.control.integrations.get_yaml_baseline', return_value=baseline), \
                patch('apps.control.integration_probe.probe_application_token') as check:
            def probe(config, provider):
                self.assertEqual((config.current_realm(), provider), ('west', 'wework'))
                return TokenProbeResult.SUCCESS

            check.side_effect = probe
            platform = self.platform(self.client.get(self.url, {'realm': 'west'}), 'wework')
            self.assertFalse(platform['enabled'])
            self.assertTrue(platform['can_test_token'])
            response = self.client.post(reverse('console_integration_check', args=['wework']), {'realm': 'west'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        check.assert_called_once()
        self.assertEqual(AuditEvent.objects.filter(kind='admin', realm='west', data__operation='app_integration_check',
                                                   data__status='success').count(), 1)

    def test_probe_exception_and_failure_show_fixed_messages(self):
        self.user('manager', 'system')
        url = reverse('console_integration_check', args=['wework'])
        with patch('apps.control.integration_probe.probe_application_token',
                   side_effect=[RuntimeError(_SECRET), TokenProbeResult.FAILED]):
            failed = self.client.post(url, {'realm': 'default'})
            denied = self.client.post(url, {'realm': 'default'})
        self.assertEqual(failed.status_code, 503)
        self.assertIn('暂时无法完成应用令牌检测', failed.json()['message'])
        self.assertNotContains(failed, _SECRET, status_code=503)
        self.assertEqual(denied.status_code, 502)
        self.assertIn('未取得应用令牌', denied.json()['message'])
        self.assertEqual(AuditEvent.objects.filter(kind='admin', data__operation='app_integration_check',
                                                   data__status='failure').count(), 2)

    def test_feishu_policy_error_has_fixed_guidance_without_platform_payload(self):
        self.data['oauth_providers']['feishu'] = {'app_id': 'cli_offline', 'app_secret': 'private-feishu-credential'}
        self.user('feishu-policy-manager', 'system')
        url = reverse('console_integration_check', args=['feishu'])
        payload = Response()
        payload.status_code = 200
        payload._content = b'{"code":21001,"msg":"upstream message","log_id":"private-platform-log-id"}'
        payload._content_consumed = True
        with patch('apps.control.integration_probe.HTTPAdapter.send', return_value=payload) as send:
            result = self.client.post(url, {'realm': 'default'})
        send.assert_called_once()
        self.assertEqual(result.status_code, 502)
        data = result.json()
        self.assertEqual(set(data), {'success', 'message'})
        self.assertFalse(data['success'])
        for detail in ('21001', '应用所属组织', '开发者后台', '请求时间', '日志 ID'):
            self.assertIn(detail, data['message'])
        recorded = str(list(AuditEvent.objects.filter(kind='admin', data__operation='app_integration_check').values()))
        for sensitive in ('upstream message', 'private-platform-log-id', 'private-feishu-credential'):
            self.assertNotIn(sensitive, data['message'])
            self.assertNotIn(sensitive, recorded)
