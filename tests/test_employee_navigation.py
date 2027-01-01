import re
from copy import deepcopy
from html import unescape
from unittest.mock import patch

from django.conf import settings
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.realms import current_realm, use_realm
from utils.ldap.ad_adapter import ADAdapter


TEMPLATES = deepcopy(settings.TEMPLATES)
TEMPLATES[0]['OPTIONS']['context_processors'].append('apps.password_manager.branding.branding')


@override_settings(CONTROL_ENABLED=True, TEMPLATES=TEMPLATES)
class EmployeeNavigationTests(TestCase):
    username = 'employee'
    stable_id = '7bc32ef2-9c4a-4370-8c7d-5147f93620bc'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = get_config()
        self.enterContext(patch.dict(self.config.get_dict('auth'), {'directory_login': True, 'providers': ['wework']}))
        self.enterContext(patch.dict(self.config._config, {
            'recovery': {'reset': [['recovery_code']], 'unlock': [['recovery_code']]},
        }))

    def signed_in(self, kind, *, operation=None, user_agent=''):
        request = RequestFactory().get('/', HTTP_USER_AGENT=user_agent)
        request.session = SessionStore()
        if kind == 'directory':
            SessionManager.bind_directory_identity(request, self.username, self.stable_id)
        elif kind == 'recovery':
            SessionManager.bind_recovery_identity(request, self.username, self.stable_id, operation, ['recovery_code'])
        else:
            SessionManager.bind_oauth_identity(request, self.username, self.stable_id, 'fixture-oauth', {}, provider='wework')
        request.session.save()
        browser = Client(HTTP_USER_AGENT=user_agent)
        browser.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
        return browser

    def navigation(self, response):
        self.assertEqual(response.status_code, 200)
        block = re.search(r'<nav class="employee-navigation"[^>]*>(.*?)</nav>', response.content.decode(), re.DOTALL)
        if block is None:
            return {}
        return {
            unescape(url): (label, active)
            for url, active, label in re.findall(
                r'<a href="([^"]+)"(?: aria-current="([^"]+)")?(?: data-reauthorize-url="[^"]+")?>([^<]+)</a>',
                block[1],
            )
        }

    def test_directory_employee_navigation_across_security_and_account_pages(self):
        browser = self.signed_in('directory')
        expected = {'/serviceCenter', '/changePassword', '/forgotPassword', '/recover?operation=unlock', '/security', '/history'}
        for destination in ('serviceCenter', 'changePassword', 'security'):
            with self.subTest(destination=destination):
                page = browser.get(reverse(destination))
                links = self.navigation(page)
                self.assertEqual(set(links), expected)
                self.assertEqual(links[reverse(destination)][1], 'page')
                self.assertContains(page, 'href="/help"')
                self.assertContains(page, 'action="/logout" method="post"')
        with patch('apps.password_manager.portal.authorization_in_directory_scope', return_value=True):
            self.assertEqual(self.navigation(browser.get('/history'))['/history'][1], 'page')
        self.assertEqual(self.navigation(browser.get('/security/recovery-codes'))['/security'][1], 'location')

    def test_oauth_employee_sees_authorized_direct_operations(self):
        browser = self.signed_in('oauth')
        for operator_page in ('/resetPassword', '/unlockAccount'):
            with self.subTest(page=operator_page):
                links = self.navigation(browser.get(operator_page))
                self.assertEqual(links[operator_page][1], 'page')
                self.assertTrue({'/resetPassword', '/unlockAccount', '/security', '/history'} <= links.keys())
                self.assertNotIn('/forgotPassword', links)
                self.assertNotIn('/recover?operation=unlock', links)

    def test_office_employee_home_change_and_center_share_direct_links(self):
        browser = self.signed_in('oauth')
        expected = {'/resetPassword', '/unlockAccount'}
        for destination, anchor in (
            ('/', 'home-task'), ('/changePassword', 'employee-nav'), ('/serviceCenter', 'service-task'),
        ):
            with self.subTest(destination=destination):
                page = browser.get(destination)
                self.assertEqual(page.status_code, 200)
                rendered = page.content.decode()
                if anchor == 'employee-nav':
                    rendered = re.search(r'<nav class="employee-nav"[^>]*>(.*?)</nav>', rendered, re.DOTALL)[1]
                else:
                    rendered = ' '.join(re.findall(fr'<a class="{anchor}[^"]*"[^>]*>', rendered))
                links = set(re.findall(r'href="([^"]+)"', rendered))
                self.assertTrue(expected <= links)
                self.assertFalse({'/forgotPassword', '/recover?operation=unlock'} & links)
        change = browser.get('/changePassword')
        self.assertContains(change, 'name="username" id="username" value="employee"')
        self.assertIn('no-store', change.headers['Cache-Control'])
        center = browser.get('/serviceCenter')
        self.assertContains(center, '已通过企业微信登录')
        self.assertContains(center, 'class="account-status profile-status"')
        self.assertContains(center, '<h1 id="my-account-heading" data-directory-display-name>employee</h1>', html=True)
        self.assertNotContains(center, '<h1>员工服务中心</h1>', html=True)
        self.assertNotContains(center, '默认目录')
        reset = browser.get('/resetPassword')
        self.assertContains(reset, 'name="username" value="employee"')
        self.assertNotContains(reset, 'type="text" name="username"')
        self.assertContains(reset, 'data-reauthorize-url="/auth?next=unlockAccount&amp;realm=default&amp;provider=wework"')

    def test_public_and_directory_pages_keep_recovery_links(self):
        for browser in (self.client, self.signed_in('directory')):
            for destination in ('/', '/changePassword'):
                page = browser.get(destination)
                self.assertContains(page, 'href="/forgotPassword"')
                self.assertContains(page, 'href="/recover?operation=unlock"')
                self.assertNotContains(page, 'href="/resetPassword"')
                self.assertNotContains(page, 'href="/unlockAccount"')

    def test_recovery_session_navigation_matches_single_operation(self):
        for operation, page in (('reset', '/resetPassword'), ('unlock', '/unlockAccount')):
            with self.subTest(operation=operation):
                browser = self.signed_in('recovery', operation=operation)
                form = browser.get(page)
                links = self.navigation(form)
                self.assertEqual(set(links), {'/serviceCenter', page})
                self.assertEqual(links[page][1], 'page')
                other_page = '/unlockAccount' if operation == 'reset' else '/resetPassword'
                other_recovery = '/recover?operation=unlock' if operation == 'reset' else '/forgotPassword'
                for response in (form, browser.get('/'), browser.get('/serviceCenter')):
                    self.assertNotContains(response, f'href="{other_page}"')
                    self.assertNotContains(response, f'href="{other_recovery}"')
                    self.assertNotContains(response, 'href="/changePassword"')
                self.assertContains(form, 'class="reauthorize-link" href="')

    def test_account_menu_groups_only_enabled_sign_in_methods(self):
        directory = self.config.get_dict('ldap')
        realms = {
            'staff': {'label': '办公组织', 'ldap': directory, 'directory_login': True, 'providers': []},
            'field': {'label': '外勤组织', 'ldap': directory, 'directory_login': False, 'providers': ['wework']},
            'disabled': {'label': '停用入口', 'ldap': directory, 'directory_login': False, 'providers': []},
        }
        with patch.dict(self.config._config, {'realms': realms}):
            with use_realm('staff'):
                browser = self.signed_in('directory', user_agent='wxwork/5.0')
            page = browser.get('/serviceCenter')
        self.assertContains(page, 'data-employee-account-menu')
        self.assertContains(page, 'data-ui-dropdown-go="switch"')
        self.assertContains(page, 'href="/login?realm=staff"')
        self.assertContains(page, 'href="/auth?realm=field&amp;provider=wework&amp;next=serviceCenter"')
        self.assertNotContains(page, 'href="/login?realm=field"')
        self.assertNotContains(page, '停用入口')
        self.assertNotContains(page, 'class="center-entry"')

    @override_settings(CONSOLE_MFA_REQUIRED=True)
    def test_console_post_entry_needs_current_employee_role(self):
        browser = self.signed_in('directory')
        entry = reverse('console_employee')
        with patch('apps.control.directory_roles.has_access', return_value=True) as authorized:
            allowed = browser.get('/security')
        authorized.assert_called_once_with('default', self.username, self.stable_id)
        self.assertContains(allowed, f'<form action="{entry}" method="post">')
        form = re.search(rf'<form action="{re.escape(entry)}" method="post">(.*?)</form>',
                         allowed.content.decode(), re.DOTALL)[1]
        self.assertEqual(re.findall(r'<input\b[^>]*\bname="([^"]+)"', form), ['csrfmiddlewaretoken'])
        with patch('apps.control.directory_roles.has_access', return_value=False):
            denied = browser.get('/security')
        self.assertNotContains(denied, '管理控制台')

        recovery = self.signed_in('recovery', operation='reset')
        with patch('apps.control.directory_roles.has_access', return_value=True) as authorized:
            page = recovery.get('/serviceCenter')
        authorized.assert_not_called()
        self.assertNotContains(page, '管理控制台')
        self.assertNotContains(page, 'data-ui-dropdown-go="switch"')
        self.assertNotContains(page, '个人安全中心')
        self.assertNotContains(page, '操作记录')

    def test_office_menu_respects_switch_and_logout_branding(self):
        browser = self.signed_in('oauth', user_agent='wxwork')
        page = browser.get('/serviceCenter')
        self.assertContains(page, 'data-employee-account-menu')
        self.assertNotContains(page, 'data-ui-dropdown-go="switch"')
        self.assertContains(page, 'action="/logout" method="post"')
        branding = {'office_client': {'show_switch_account': True, 'show_logout': False}}
        with patch.dict(self.config._config, {'branding': branding}):
            page = browser.get('/serviceCenter')
        self.assertContains(page, 'data-ui-dropdown-go="switch"')
        self.assertNotContains(page, 'action="/logout"')

    def test_result_page_does_not_cache_the_account_menu(self):
        page = self.signed_in('directory').get(reverse('messages'))
        self.assertContains(page, 'data-employee-account-menu')
        self.assertIn('no-store', page.headers['Cache-Control'])

    def test_public_navigation_follows_available_recovery_and_preserves_login_flow(self):
        links = self.navigation(self.client.get('/forgotPassword'))
        self.assertEqual(links['/forgotPassword'][1], 'page')
        self.assertNotIn('/security', links)
        self.assertNotIn('/history', links)
        self.assertEqual(self.navigation(self.client.get('/recover', {'operation': 'unlock'}))['/recover?operation=unlock'][1], 'page')
        login = self.client.get('/login')
        self.assertEqual(self.navigation(login), {})
        self.assertContains(login, 'id="directory-password"')
        verify = self.client.get('/verify')
        self.assertNotContains(verify, 'class="employee-navigation"')
        with patch.dict(self.config.get_dict('auth'), {'provider': None, 'providers': []}), patch.dict(self.config._config, {'recovery': {}}):
            self.assertEqual(set(self.navigation(self.client.get('/serviceCenter'))), {'/serviceCenter', '/changePassword'})

    def test_login_offers_native_password_and_visible_platform_entry(self):
        login = self.client.get('/login', HTTP_USER_AGENT='wxwork/5.0')
        self.assertContains(login, 'class="service-page login-page"')
        main = re.search(r'<main\b[^>]*>(.*?)</main>', login.content.decode(), re.DOTALL)
        self.assertIsNotNone(main)
        content = main[1]
        self.assertIn('autocomplete="username"', content)
        self.assertIn('autocomplete="current-password"', content)
        self.assertIn('data-password-toggle aria-controls="directory-password"', content)
        self.assertIn('class="login-alternatives"', content)
        self.assertIn(reverse('auth') + '?realm=default&amp;provider=wework', content)
        self.assertNotIn('<details', content)

    def test_office_buttons_follow_client_without_hiding_web_providers(self):
        providers = ['wework', 'feishu', 'ding', 'oidc']
        with patch.dict(self.config.get_dict('auth'), {'providers': providers}):
            for agent, office in (
                ('Mozilla/5.0 Chrome/134.0', None), ('Mobile Safari/604.1', None),
                ('wxwork/5.0 Feishu/7.0', None), ('wxwork/5.0', 'wework'),
                ('Lark/7.0', 'feishu'), ('Feishu/6.0', 'feishu'), ('DingTalk/7.0', 'ding'),
            ):
                for url in ('/login', '/serviceCenter', '/forgotPassword', '/recover?operation=unlock',
                            '/auth?next=serviceCenter'):
                    with self.subTest(agent=agent, url=url):
                        page = self.client.get(url, HTTP_USER_AGENT=agent)
                        self.assertContains(page, 'provider=oidc')
                        for provider in providers[:-1]:
                            self.assertContains(page, 'provider=' + provider, count=int(provider == office))

    def test_web_password_login_has_no_empty_alternatives_or_console_link(self):
        with patch.dict(self.config.get_dict('auth'), {'providers': ['wework', 'feishu']}), \
                patch.dict(self.config.get_dict('app'), {'landing_page': 'auth', 'auto_redirect_in_mobile': True}):
            for path in ('/', '/login', '/serviceCenter', '/auth?next=serviceCenter'):
                page = self.client.get(path, HTTP_USER_AGENT='Mobile Safari/604.1', follow=True)
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, 'provider=wework')
                self.assertNotContains(page, 'provider=feishu')
                self.assertNotContains(page, '其他方式登录')
                self.assertNotContains(page, '/console/')
            self.assertContains(page, 'id="directory-password"')
            browser = self.signed_in('directory')
            menu = browser.get('/serviceCenter')
            self.assertContains(menu, 'href="/login?realm=default"')
            self.assertNotContains(menu, 'provider=wework')
            self.assertNotContains(menu, 'provider=feishu')

    def test_office_only_site_explains_where_to_open_it_in_browser(self):
        with patch.dict(self.config.get_dict('auth'), {'providers': ['wework', 'feishu'], 'directory_login': False}):
            for path in ('/login', '/serviceCenter', '/auth?next=serviceCenter', '/security'):
                page = self.client.get(path, follow=True)
                self.assertContains(page, '企业办公应用的工作台')
                self.assertNotContains(page, 'class="login-methods"')

    @override_settings(CONTROL_ENABLED=True)
    def test_shared_login_switches_forms_and_preserves_destination(self):
        with patch.dict(self.config.get_dict('auth'), {'providers': ['wework', 'feishu']}):
            page = self.client.get('/login?next=history')
            self.assertContains(page, 'id="directory-password"')
            self.assertContains(page, '/login?method=local&amp;next=history')
            self.assertNotContains(page, 'action="/console/')
            local = self.client.get('/login?method=local&next=history')
            self.assertContains(local, 'action="/console/login/"')
            self.assertContains(local, 'id="local-password"')
            self.assertContains(local, '/login?method=directory&amp;next=history')
            self.assertNotContains(local, 'id="directory-password"')
            self.assertNotContains(local, '忘记密码')
            with patch.dict(self.config._config, {'login': {'show_local_admin': False}}):
                self.assertNotContains(self.client.get('/login?method=local'), '本地管理员登录')

    @override_settings(CONTROL_ENABLED=True)
    def test_oidc_choice_and_web_fallback(self):
        with patch.dict(self.config.get_dict('auth'), {'providers': ['oidc', 'wework']}):
            page = self.client.get('/login?next=security')
            self.assertEqual(page.context['primary']['key'], 'oidc')
            self.assertContains(page, '/auth?realm=default&amp;provider=oidc&amp;next=security')
            self.assertNotContains(page, 'id="directory-password"')
            self.assertNotContains(page, 'provider=wework')
            self.assertContains(self.client.get('/login?method=directory'), 'id="directory-password"')
            self.assertContains(self.client.get('/serviceCenter'), 'href="/login?method=directory"')
            self.assertContains(self.signed_in('directory').get('/serviceCenter'),
                                'href="/login?realm=default&amp;method=directory"')
            with patch.dict(self.config._config, {'login': {'primary': 'directory', 'labels': {'oidc': '统一认证'}}}):
                page = self.client.get('/login')
                self.assertEqual(page.context['primary']['key'], 'directory')
                self.assertContains(page, '统一认证')
            with patch.dict(self.config.get_dict('auth'), {'directory_login': False}):
                self.assertEqual(self.client.get('/login?method=directory').context['primary']['key'], 'oidc')
                self.assertContains(self.client.get('/login?method=local'), 'action="/console/login/"')

    def test_oidc_only_recovery_links_follow_operation_policy(self):
        with patch.dict(self.config.get_dict('auth'), {'providers': ['oidc'], 'directory_login': False}):
            page = self.client.get('/login')
            self.assertContains(page, 'href="/forgotPassword"')
            self.assertContains(page, 'href="/recover?operation=unlock"')
            self.assertNotContains(page, 'directory-password')
            self.assertNotContains(self.client.get('/login?method=local'), '忘记密码')
        with patch.dict(self.config.get_dict('auth'), {'providers': ['wework'], 'directory_login': False}), \
                patch.dict(self.config._config, {'recovery': {'reset': [['recovery_code']]}}):
            page = self.client.get('/login')
            self.assertContains(page, 'href="/forgotPassword"')
            self.assertNotContains(page, 'href="/recover?operation=unlock"')
            self.assertNotContains(page, 'provider=wework')

    def test_service_center_and_account_menu_use_configured_login_policy(self):
        policy = {'labels': {'oidc': '员工统一认证', 'directory': '企业密码'}, 'primary': 'oidc',
                  'order': ['wework', 'directory']}
        with patch.dict(self.config.get_dict('auth'), {'providers': ['wework', 'oidc']}), \
                patch.dict(self.config._config, {'login': policy}):
            for path in ('/login', '/serviceCenter', '/forgotPassword', '/auth?next=serviceCenter'):
                page = self.client.get(path, HTTP_USER_AGENT='wxwork/5.0')
                self.assertContains(page, '员工统一认证')
            center = self.client.get('/serviceCenter', HTTP_USER_AGENT='wxwork/5.0')
            self.assertEqual(center.context['entry_primary']['provider'], 'oidc')
            self.assertEqual([item['provider'] for item in center.context['entry_others']], ['wework', 'directory'])
            menu = self.signed_in('directory').get('/serviceCenter')
            self.assertContains(menu, '员工统一认证')
            self.assertContains(menu, '企业密码')
            policy['primary'] = 'directory'
            self.assertEqual(self.client.get('/serviceCenter').context['entry_primary']['provider'], 'directory')

    def test_login_assistance_links_only_to_supported_operations_per_directory(self):
        directory = self.config.get_dict('ldap')
        realms = {name: {'label': name, 'ldap': directory} for name in ('east', 'west')}
        with (
            patch.dict(self.config._config, {'realms': realms}),
            patch('apps.password_manager.portal.operation_supported', side_effect=lambda operation: current_realm() == 'west'),
        ):
            page = self.client.get('/login', {'realm': 'east'})
        self.assertContains(page, 'data-login-assistance-realm="west"')
        self.assertNotContains(page, 'data-login-assistance-realm="east"')
        self.assertContains(page, 'href="/forgotPassword?realm=west"')
        self.assertContains(page, 'href="/recover?operation=unlock&amp;realm=west"')

    def test_directory_switch_names_the_target_and_never_falls_back_silently(self):
        directory = self.config.get_dict('ldap')
        for source, target in (('east', 'west'), ('west', 'east')):
            realms = {name: {'label': name.title(), 'ldap': directory, 'directory_login': name == target,
                             'providers': ['oidc'] if name == source else []} for name in ('east', 'west')}
            with patch.dict(self.config._config, {'realms': realms}):
                session = self.client.session
                session['sspp_realm'] = source
                session.save()
                center = self.client.get('/serviceCenter')
                self.assertContains(center, target.title() + ' · 账号密码登录')
                self.assertContains(center, f'/login?method=directory&amp;realm={target}')
                for method in ('auto', 'directory', 'local'):
                    page = self.client.get('/login', {'realm': source, 'method': method, 'next': 'security'})
                    self.assertNotContains(page, 'id="directory-username"')
                    self.assertContains(page, target.title() + ' · 企业账号登录')
                    self.assertContains(page, f'/login?method=directory&amp;realm={target}&amp;next=security')
                form = self.client.get('/login', {'realm': target, 'method': 'directory', 'next': 'security'})
                self.assertContains(form, '所属组织 · ' + target.title())
                self.assertContains(form, f'name="realm" value="{target}"')
                self.assertContains(form, 'name="next" value="security"')

    def test_public_navigation_keeps_selected_directory_realm(self):
        directory = self.config.get_dict('ldap')
        realms = {name: {'label': name, 'ldap': directory} for name in ('staff', 'field')}
        with patch.dict(self.config._config, {'realms': realms}):
            links = self.navigation(self.client.get('/changePassword', {'realm': 'field'}))
        self.assertEqual(links['/changePassword?realm=field'][1], 'page')
        self.assertIn('/forgotPassword?realm=field', links)
        self.assertIn('/recover?operation=unlock&realm=field', links)

    @override_settings(CONTROL_ENABLED=False)
    def test_history_link_requires_enabled_persistent_records(self):
        links = self.navigation(self.signed_in('directory').get('/security'))
        self.assertIn('/security', links)
        self.assertNotIn('/history', links)

    def test_history_entries_and_links_are_unavailable_when_directory_query_is_removed(self):
        browser = self.signed_in('directory')
        self.assertIn('/history', self.navigation(browser.get('/security')))
        with patch.object(ADAdapter, 'capabilities', ADAdapter.capabilities - {'query'}):
            center = browser.get('/serviceCenter')
            self.assertTrue(center.context['authenticated'])
            self.assertNotIn('/history', self.navigation(center))
            self.assertNotContains(center, 'href="/history"')
            self.assertRedirects(browser.get('/history'), '/serviceCenter', fetch_redirect_response=False)
