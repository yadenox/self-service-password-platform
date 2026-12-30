import re
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse

from apps.password_manager.response_handler import SessionManager
from apps.password_manager.service import employee_realm_options
from utils.config import get_config


class EmployeeCenterTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse('serviceCenter')

    def authorize(self, username='service-employee'):
        request = RequestFactory().get(self.url)
        request.session = self.client.session
        SessionManager.bind_oauth_identity(request, username, 'fixture-object', 'fixture-provider-id', {})
        grant = SessionManager.get_authorization(request)
        request.session.save()
        self.client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
        return grant

    def test_unauthenticated_page_only_renders_sign_in_choices(self):
        response = self.client.get(self.url, {'username': 'injected-account', 'code': 'injected-code'},
                                   HTTP_USER_AGENT='wxwork/5.0')
        self.assertContains(response, 'role="group" aria-label="登录方式"')
        self.assertNotContains(response, 'injected-account')
        self.assertNotContains(response, 'injected-code')
        self.assertNotContains(response, reverse('api_account_status'))
        self.assertIn('no-store', response.headers['Cache-Control'])

    def test_sign_in_methods_show_the_divider_only_when_both_types_are_available(self):
        methods = {'name': 'east', 'label': '总部', 'providers': [
            {'provider': 'wework', 'label': '企业微信', 'url': '/auth?realm=east&provider=wework&next=serviceCenter'},
            {'provider': 'feishu', 'label': '飞书', 'url': '/auth?realm=east&provider=feishu&next=serviceCenter'},
        ]}
        for directory, available in ((True, True), (True, False), (False, True), (False, False)):
            with (
                self.subTest(directory=directory, available=available),
                patch('apps.password_manager.service.directory_login_options',
                      return_value=[{'name': 'default', 'label': '总部'}] if directory else []),
                patch('apps.password_manager.service.employee_realm_options', return_value=[methods] if available else []),
            ):
                response = self.client.get(self.url)
                self.assertContains(response, '账号密码登录', count=int(directory))
                self.assertContains(response, 'aria-label="登录方式"', count=int(directory or available))
                self.assertContains(response, 'login-provider-grid', count=int(available))
                self.assertContains(response, '或使用其他方式登录', count=int(directory and available))
                if available:
                    self.assertContains(response, 'href="/auth?realm=east&amp;provider=feishu&amp;next=serviceCenter"')
                self.assertContains(response, '<summary>需要帮助？</summary>', html=True)
                self.assertContains(response, 'href="/help">查看帮助')

    def test_help_shows_configured_support_channels(self):
        page = render_to_string('help.html', {
            'brand': {'support': {'name': '园区技术支持', 'email': 'support@example.invalid', 'phone': '010-55501234'}},
        })
        self.assertIn('园区技术支持', page)
        self.assertIn('mailto:support@example.invalid', page)
        self.assertIn('010-55501234', page)
        self.assertNotIn('href="/help">查看帮助', page)

    def test_service_center_omits_an_unavailable_password_change_link(self):
        with patch('apps.password_manager.service.employee_links', return_value={}):
            page = self.client.get(self.url)
        self.assertNotContains(page, '使用当前密码修改密码')

    def test_oidc_sign_in_page_loads_the_portal_script_once(self):
        authorization_url = 'https://identity.example.invalid/authorize'
        with (
            patch.dict(get_config().get_dict('auth'), {'providers': ['oidc'], 'directory_login': False}),
            patch('apps.password_manager.views._oauth_provider') as factory,
        ):
            factory.return_value.prepare_exchange.return_value = {}
            factory.return_value.authorization_config.return_value = {
                'provider_type': 'oidc',
                'authorization_url': authorization_url,
            }
            response = self.client.get(reverse('auth'), {'provider': 'oidc', 'next': 'serviceCenter'})

        self.assertContains(response, 'id="oauth-config"', count=1)
        self.assertContains(response, f'href="{authorization_url}"')
        script_path = re.escape(static('js/app.js'))
        scripts = re.findall(
            rf'<script\b[^>]*\ssrc="{script_path}(?:\?[^"]*)?"', response.content.decode(response.charset),
        )
        self.assertEqual(len(scripts), 1)
        self.assertNotContains(response, static('layui/layui.js'))
        self.assertNotContains(response, 'layui.use(')

    def test_operations_render_disabled_submit_until_script_initializes(self):
        self.authorize()
        for view in ('changePassword', 'resetPassword', 'unlockAccount'):
            with self.subTest(view=view):
                response = self.client.get(reverse(view))
                self.assertContains(response, '<button type="submit" disabled', count=1)
                self.assertContains(response, '若一直无法提交，请刷新页面，或检查浏览器是否允许网页脚本。')

    def test_authenticated_employee_can_open_actions_and_configured_services(self):
        grant = self.authorize()
        with (
            patch('apps.password_manager.factors.required_factors', return_value=('email', 'totp')),
            patch('apps.password_manager.factors.verified_factors', return_value=['email', 'totp']),
            patch('apps.password_manager.approvals.approval_required', side_effect=lambda item: item == 'reset'),
        ):
            response = self.client.get(self.url)
            operation = self.client.get(reverse('resetPassword'))
        self.assertContains(response, grant['username'])
        self.assertContains(response, reverse('api_account_status'))
        self.assertContains(response, reverse('factor_totp_start'))
        self.assertContains(response, '重置密码审批')
        self.assertNotContains(response, '解锁账号审批')
        self.assertContains(response, f'name="code" value="{grant["code"]}"')
        self.assertNotContains(response, f'?code={grant["code"]}')
        self.assertContains(operation, reverse('factor_email_send'))
        self.assertContains(operation, reverse('factor_totp_verify'))
        self.assertContains(operation, reverse('api_approvals'))
        self.assertContains(operation, 'data-verified="true"', count=2)

    def test_realm_provider_links_and_manual_change_selection(self):
        config = get_config()
        realms = {
            'hr': {'label': '人事目录', 'providers': ['wework']},
            'engineering': {'label': '研发目录', 'providers': ['oidc', 'feishu']},
        }
        with patch.dict(config._config, {'realms': realms}):
            options = employee_realm_options(RequestFactory().get('/'))
            response = self.client.get(reverse('changePassword'), {'realm': 'engineering'})
        self.assertEqual([realm['label'] for realm in options], ['人事目录', '研发目录'])
        provider = options[1]['providers'][0]
        self.assertEqual(provider['label'], '企业单点登录')
        url = urlsplit(provider['url'])
        self.assertEqual(url.path, reverse('auth'))
        self.assertEqual(parse_qs(url.query), {
            'realm': ['engineering'], 'provider': ['oidc'], 'next': ['serviceCenter'],
        })
        self.assertContains(response, '<option value="engineering" selected>研发目录</option>', html=True)
