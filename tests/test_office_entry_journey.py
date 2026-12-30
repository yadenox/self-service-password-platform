import json
import re
from copy import deepcopy
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from time import time
from unittest.mock import MagicMock, call, patch
from urllib.parse import parse_qsl, urlsplit

from django.conf import settings
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.password_manager.response_handler import SessionManager
from tests.office_fixtures import APPS, office_http, office_routes
from utils.config import get_config
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.factory import LDAPFactory
from utils.oauth.providers.wework_provider import WeWorkProvider
from utils.storage.memorystorage import MemoryStorage


EMPLOYEE_TEMPLATES = deepcopy(settings.TEMPLATES)
EMPLOYEE_TEMPLATES[0]['OPTIONS']['context_processors'].append('apps.password_manager.branding.branding')


class OperationLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.in_operation_nav = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        classes = attributes.get('class', '').split()
        if tag == 'nav':
            self.in_operation_nav = 'employee-nav' in classes
        if tag == 'a' and (self.in_operation_nav or 'home-task' in classes or 'service-task' in classes):
            self.links.append(attributes.get('href'))

    def handle_endtag(self, tag):
        if tag == 'nav':
            self.in_operation_nav = False


@override_settings(APPROVALS_ENABLED=False, CONTROL_ENABLED=True, TEMPLATES=EMPLOYEE_TEMPLATES)
class OfficeEntryJourneyFixture(TestCase):
    username = 'office-entry-employee'
    expires_at = datetime(2030, 2, 1, 9, 30, tzinfo=timezone.utc)

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = get_config()
        self.data = deepcopy(self.config.to_dict())
        self.data['sms']['enabled'] = False
        self.data['mfa'] = {'email': {'enabled': False}, 'totp': {'enabled': False}}
        self.data['recovery'] = {'reset': [], 'unlock': []}
        self.enterContext(patch.object(self.config, '_config', self.data))
        self.enterContext(patch('utils.storage.memorystorage._global_token_storage', MemoryStorage()))

        self.identity = {
            'username': self.username,
            'stable_id': 'offline-office-entry-object',
            'dn': f'uid={self.username},ou=staff,dc=example,dc=invalid',
        }
        self.directory = MagicMock()
        self.directory.__enter__.return_value = self.directory
        self.directory.resolve_identity.return_value = self.identity
        self.directory.get_account_status.return_value = (True, {
            'locked': True, 'password_expired': False, 'password_expiry_known': True,
            'password_expires_at': self.expires_at,
        })
        self.directory.connection_info.return_value = {'role': 'primary'}
        self.directory.reset_password.return_value = (True, 'Reset')
        self.directory.unlock_account.return_value = (True, 'Unlocked')
        self.directory_factory = self.enterContext(patch.object(
            LDAPFactory, 'create_adapter', return_value=self.directory,
        ))

    def assertDirectOperationLinks(self, response):
        self.assertEqual(response.status_code, 200)
        links = OperationLinks()
        links.feed(response.content.decode())
        self.assertIn(reverse('resetPassword'), links.links)
        self.assertIn(reverse('unlockAccount'), links.links)


class OfficeEntryJourneyTests(OfficeEntryJourneyFixture):
    upstream_code = 'offline-silent-office-entry-code'
    replacement_password = '  OfficeEntry!Fixture48  '

    def setUp(self):
        super().setUp()
        self.addCleanup(self.directory.authenticate.assert_not_called)
        self.browser = Client(enforce_csrf_checks=True, HTTP_USER_AGENT='Mozilla/5.0 wxwork/4.1')
        self.data['app']['auto_redirect_in_office_clients'] = True
        self.data['auth'].update(provider='wework', providers=['wework'], directory_login=False)
        self.data['oauth_providers']['wework']['scope'] = 'snsapi_base'
        self.data['oauth']['user_identifier_mapping']['wework'] = {'primary': 'userid', 'fallback': []}
        self.config.validate()
        self.network = self.enterContext(patch(
            'requests.sessions.Session.send', side_effect=AssertionError('Unexpected outbound HTTP request'),
        ))
        self.addCleanup(self.network.assert_not_called)

        self.ticket_endpoint = WeWorkProvider.CORP_API_TYPE['GET_USER_TICKET_OAUTH2']
        self.member_endpoint = WeWorkProvider.CORP_API_TYPE['USER_GET']
        self.ticket = {'UserId': self.username}
        self.member = {'userid': self.username, 'status': 1}
        self.oauth_http = self.enterContext(patch.object(WeWorkProvider, 'http_call', side_effect=self.office_api))

    def office_api(self, endpoint, payload):
        if endpoint == self.ticket_endpoint and payload == {'code': self.upstream_code}:
            return self.ticket
        if endpoint == self.member_endpoint and payload == {'userid': self.username}:
            return self.member
        raise AssertionError('Unexpected WeCom OAuth request')

    def oauth_callback(self):
        start = self.browser.get(reverse('auth_wework'), {'next': 'serviceCenter'})
        self.assertEqual(start.status_code, 200)
        self.oauth_http.assert_not_called()
        self.directory.resolve_identity.assert_not_called()
        oauth = start.context['oauth_config']
        self.assertEqual(oauth['provider_type'], 'wework')
        self.assertEqual(oauth['scope'], 'snsapi_base')
        script = re.search(r'<script id="oauth-config" type="application/json">(.*?)</script>', start.content.decode())
        self.assertIsNotNone(script)
        self.assertEqual(json.loads(script.group(1))['scope'], 'snsapi_base')
        authorization = json.loads(script.group(1))['authorization_url']
        self.assertEqual(dict(parse_qsl(urlsplit(authorization).query))['scope'], 'snsapi_base')
        callback = urlsplit(oauth['redirect_url'])
        fields = dict(parse_qsl(callback.query)) | {'code': self.upstream_code, 'state': oauth['state']}
        return self.browser.get(callback.path, fields)

    def assertSilentExchange(self):
        self.assertEqual(self.oauth_http.call_args_list, [
            call(self.ticket_endpoint, {'code': self.upstream_code}),
            call(self.member_endpoint, {'userid': self.username}),
        ])

    def authorize(self):
        response = self.oauth_callback()
        self.assertRedirects(response, reverse('serviceCenter'), fetch_redirect_response=False)
        self.assertSilentExchange()
        self.directory.resolve_identity.assert_called_once_with(self.username)
        return self.browser.get(response.url)

    def form_fields(self, page, grant):
        response = self.browser.get(reverse(page))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['username'], self.username)
        self.assertEqual(response.context['code'], grant)
        self.assertNotEqual(grant, self.upstream_code)
        self.assertNotContains(response, self.upstream_code)
        for name in ('sms_code', 'email_code', 'totp_code'):
            self.assertNotContains(response, f'name="{name}"')
        return {'username': self.username, 'code': grant}

    def post(self, name, fields):
        csrf_token = self.browser.cookies[settings.CSRF_COOKIE_NAME].value
        result = self.browser.post(reverse(name), fields, HTTP_X_CSRFTOKEN=csrf_token)
        self.assertEqual(result.status_code, 200)
        return result.json()

    def test_silent_entry_reuses_one_grant_for_navigation_status_and_reset(self):
        home = self.browser.get(reverse('index'))
        self.assertRedirects(home, f'{reverse("auth_wework")}?next=serviceCenter', fetch_redirect_response=False)

        center = self.authorize()
        self.assertContains(center, self.username)
        self.assertContains(center, f'data-url="{reverse("api_account_status")}"')
        grant = center.context['code']
        self.assertTrue(grant)
        for name, page in (
            ('serviceCenter', center),
            ('index', self.browser.get(reverse('index'))),
            ('changePassword', self.browser.get(reverse('changePassword'))),
        ):
            with self.subTest(page=name):
                self.assertDirectOperationLinks(page)

        status_url = reverse('api_account_status')
        status = self.browser.get(status_url, {'username': 'other-office-employee'})
        self.assertEqual(status.status_code, 200)
        self.assertTrue(status.json()['success'])
        self.assertEqual(status.json()['data'], {
            'locked': True, 'password_expired': False, 'password_expiry_known': True,
            'password_expires_at': self.expires_at.isoformat(), 'directory_read_only': False,
        })
        self.assertStatusAccount()

        fields = self.form_fields('resetPassword', grant) | {
            'new_password': self.replacement_password, 'confirm_password': self.replacement_password,
        }
        self.form_fields('unlockAccount', grant)
        reads = self.directory.resolve_identity.call_count
        denied = self.post('api_reset_password', fields | {'username': 'other-office-employee'})
        self.assertFalse(denied['success'])
        self.assertEqual(denied['error_code'], 'UNAUTHORIZED')
        self.assertEqual(self.directory.resolve_identity.call_count, reads)
        self.directory.reset_password.assert_not_called()
        self.directory.unlock_account.assert_not_called()

        reset = self.post('api_reset_password', fields)
        self.assertTrue(reset['success'], reset)
        self.assertTrue(reset['data']['authorization_consumed'])
        self.assertEqual(reset['data']['unlock_status'], 'unlocked')
        self.assertFalse(self.post('api_reset_password', fields)['success'])
        self.assertEqual(self.browser.get(status_url).status_code, 403)
        self.directory.reset_password.assert_called_once_with(self.username, self.replacement_password)
        self.directory.unlock_account.assert_called_once_with(self.username)
        self.assertSilentExchange()

    def test_unlock_stays_on_the_bound_identity_when_status_is_unavailable(self):
        center = self.authorize()
        grant = center.context['code']
        fields = self.form_fields('unlockAccount', grant)

        self.directory.get_account_status.side_effect = LDAPException(LDAPErrorCode.CONNECTION_FAILED)
        unavailable = self.browser.get(reverse('api_account_status'))
        self.assertEqual(unavailable.status_code, 200)
        self.assertTrue(unavailable.json()['success'])
        self.assertEqual(unavailable.json()['data'], {
            'locked': None, 'password_expired': None, 'password_expiry_known': False,
            'password_expires_at': None, 'directory_read_only': False,
        })
        self.assertStatusAccount()

        self.directory.resolve_identity.return_value = self.identity | {'stable_id': 'replacement-directory-object'}
        changed_status = self.browser.get(reverse('api_account_status'))
        self.assertEqual(changed_status.status_code, 403)
        self.assertEqual(changed_status.json()['error_code'], 'DIRECTORY_IDENTITY_CHANGED')
        changed = self.post('api_unlock_account', fields)
        self.assertFalse(changed['success'])
        self.assertEqual(changed['error_code'], 'DIRECTORY_IDENTITY_CHANGED')
        self.directory.unlock_account.assert_not_called()

        self.directory.resolve_identity.return_value = self.identity
        unlock = self.post('api_unlock_account', fields)
        self.assertTrue(unlock['success'], unlock)
        self.assertTrue(unlock['data']['authorization_consumed'])
        self.assertEqual(unlock['data']['unlock_status'], 'unlocked')
        self.assertFalse(self.post('api_unlock_account', fields)['success'])
        self.directory.unlock_account.assert_called_once_with(self.username)
        self.directory.reset_password.assert_not_called()
        self.assertSilentExchange()

    def test_silent_entry_reports_expiry_only_after_the_grant_timeout(self):
        started_at = time()
        status_url = reverse('api_account_status')
        with patch('apps.password_manager.response_handler.time') as clock:
            clock.time.return_value = started_at
            center = self.authorize()
            self.assertContains(center, self.username)

            expiry = started_at + SessionManager.authorization_timeout()
            clock.time.return_value = expiry - 1
            status = self.browser.get(status_url)
            self.assertEqual(status.status_code, 200)
            self.assertTrue(status.json()['success'])

            clock.time.return_value = expiry
            with self.assertLogs('apps.password_manager.account', level='WARNING') as logs:
                expired = self.browser.get(status_url)
            self.assertEqual(expired.status_code, 403)
            self.assertEqual(expired.json()['error_code'], 'AUTH_EXPIRED')
            self.assertEqual([record.getMessage() for record in logs.records], [
                'account_status_denied reason=grant_expired',
            ])
        self.assertStatusAccount()
        self.assertSilentExchange()

    def assertStatusAccount(self):
        self.directory.get_account_status.assert_called_once_with(
            self.username, include_display_name=True, include_upn=False,
        )

    def test_silent_entry_rejects_openid_without_trying_an_alternate_identifier(self):
        self.ticket = {'OpenId': 'offline-external-user', 'email': f'{self.username}@example.invalid'}
        response = self.oauth_callback()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.url).path, reverse('messages'))
        self.oauth_http.assert_called_once_with(self.ticket_endpoint, {'code': self.upstream_code})
        self.directory_factory.assert_not_called()
        self.assertEqual(self.browser.get(reverse('api_account_status')).status_code, 403)

    def test_silent_entry_rejects_an_inactive_member(self):
        self.member.update(status=2, email=f'{self.username}@example.invalid')
        response = self.oauth_callback()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.url).path, reverse('messages'))
        self.assertSilentExchange()
        self.directory_factory.assert_not_called()
        self.assertEqual(self.browser.get(reverse('api_account_status')).status_code, 403)

    def test_silent_entry_rejects_an_identifier_fallback(self):
        self.data['oauth']['user_identifier_mapping']['wework']['fallback'] = ['email']
        response = self.browser.get(reverse('auth_wework'), {'next': 'serviceCenter'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.url).path, reverse('messages'))
        self.oauth_http.assert_not_called()
        self.directory_factory.assert_not_called()


@override_settings(
    PUBLIC_ORIGIN='https://testserver',
    CSRF_TRUSTED_ORIGINS=['https://testserver'],
    SESSION_COOKIE_SECURE=True,
    CSRF_COOKIE_SECURE=True,
)
class OfficeEmailEntryJourneyTests(OfficeEntryJourneyFixture):
    brand_title = 'SSPPLAB · 账号自助服务'
    display_name = '员工验收样例'
    upn = 'office.profile@people.example.invalid'
    operations = {
        'reset': ('resetPassword', 'resetPasswordForm', 'api_reset_password'),
        'unlock': ('unlockAccount', 'unlockAccountForm', 'api_unlock_account'),
    }
    webkit = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1'
    chromium = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36'
    office_clients = {
        'wework': (webkit, 'wxwork/5.0.1'),
        'ding': (chromium, 'DingTalk/7.6.0'),
        'feishu': (chromium, 'Lark/7.20.0'),
    }

    def setUp(self):
        super().setUp()
        self.data['ldap'].update(type='ad', domain='SSPPLAB')
        self.data['branding'] = {'title_mode': 'auto', 'account': {'display_name': True, 'username_format': 'upn'}}
        self.data['auth'].update(provider='wework', providers=list(APPS), directory_login=False)
        self.data['security']['session']['check_user_agent'] = True
        self.data['oauth']['home_url'] = settings.PUBLIC_ORIGIN
        self.data['oauth_providers'] = deepcopy(APPS)
        self.data['oauth_providers']['wework']['scope'] = 'snsapi_privateinfo'
        self.data['oauth']['user_identifier_mapping'] = {
            provider: {'primary': 'email', 'fallback': []} for provider in APPS
        }
        self.directory.get_account_status.return_value[1].update(
            display_name=self.display_name, user_principal_name=self.upn,
        )
        self.config.validate()

    def test_manual_office_email_login_accepts_platform_metadata_changes(self):
        self.exercise_office_providers('unlock')

    def test_manual_office_email_login_can_reset_the_bound_account(self):
        self.exercise_office_providers('reset')

    def test_directory_login_keeps_the_normal_employee_entry(self):
        self.data['auth']['directory_login'] = True
        self.directory.authenticate.return_value = (True, 'Authenticated')
        transport = self.enterContext(patch(
            'requests.sessions.Session.send', side_effect=AssertionError('Unexpected outbound HTTP request'),
        ))
        self.addCleanup(transport.assert_not_called)
        browser = Client(enforce_csrf_checks=True, HTTP_USER_AGENT=self.chromium)
        login = reverse('login')
        center_url = reverse('serviceCenter')
        for path in (reverse('index'), center_url, login):
            self.assertAnonymousBrand(browser.get(path, secure=True))

        response = browser.post(login, {
            'username': self.username,
            'password': '  Directory!Fixture48  ',
            'csrfmiddlewaretoken': browser.cookies[settings.CSRF_COOKIE_NAME].value,
        }, secure=True, HTTP_ORIGIN=settings.PUBLIC_ORIGIN)
        self.assertRedirects(response, center_url, fetch_redirect_response=False)
        self.directory.authenticate.assert_called_once_with(self.username, '  Directory!Fixture48  ')

        center = browser.get(center_url, secure=True)
        self.assertEmployeeBrand(center)
        self.assertTrue(center.context['authenticated'])
        self.assertEqual(center.context['provider'], 'directory')
        self.assertContains(center, 'data-ui-dropdown-go="switch" hidden>切换账号</button>')
        self.assertFalse(center.context['can_operate']['reset'])
        self.assertFalse(center.context['can_operate']['unlock'])
        status = browser.get(reverse('api_account_status'), secure=True)
        self.assertEqual(status.status_code, 200)
        self.assertTrue(status.json()['success'])
        self.directory.get_account_status.assert_called_once_with(
            self.username, include_display_name=True, include_upn=True,
        )
        for _, _, api_route in self.operations.values():
            with self.subTest(route=api_route):
                denied = browser.post(reverse(api_route), {
                    'username': self.username,
                    'code': center.context['code'],
                    'csrfmiddlewaretoken': browser.cookies[settings.CSRF_COOKIE_NAME].value,
                }, secure=True, HTTP_ORIGIN=settings.PUBLIC_ORIGIN)
                self.assertEqual(denied.status_code, 200)
                self.assertFalse(denied.json()['success'])
                self.assertEqual(denied.json()['error_code'], 'UNAUTHORIZED')
        self.directory.reset_password.assert_not_called()
        self.directory.unlock_account.assert_not_called()

    def exercise_office_providers(self, operation):
        for provider, (engine, token) in self.office_clients.items():
            with self.subTest(provider=provider):
                cache.clear()
                self.directory.reset_mock()
                user_agent = f'{engine} {token}'
                browser = Client(enforce_csrf_checks=True, HTTP_USER_AGENT=f'{user_agent} NetType/WIFI')
                code = f'offline-manual-{provider}-{operation}-code'
                email = f'{self.username}@example.invalid'
                other_token = 'DingTalk/7.6.0' if provider == 'wework' else 'wxwork/5.0.1'
                other_engine = self.chromium if provider == 'wework' else self.webkit
                with patch('requests.sessions.Session.send', autospec=True) as exchange:
                    exchange.side_effect = AssertionError('Unexpected HTTP request outside the callback')
                    destination = self.manual_callback(browser, provider, code, email, exchange)
                    requests = exchange.call_count
                    center = browser.get(
                        destination, secure=True, HTTP_USER_AGENT=f'{user_agent} NetType/4G Language/zh_CN',
                    )
                    self.assertTrue(center.context['authenticated'])
                    self.assert_employee_pages(browser, center, user_agent)
                    self.assert_status_and_write(browser, center, user_agent, operation, {
                        'office_client': f'{engine} {other_token} NetType/LTE',
                        'browser': f'{other_engine} {token} NetType/LTE',
                        'office_version': f'{engine} {token.split("/")[0]}/0.0.1 NetType/LTE',
                    })
                    self.assertEqual(exchange.call_count, requests)
                    self.directory.authenticate.assert_not_called()

    def manual_callback(self, browser, provider, code, email, exchange):
        choices = browser.get(reverse('auth'), {'next': 'serviceCenter'}, secure=True)
        self.assertEqual(choices.status_code, 200)
        self.assertAnonymousBrand(choices)
        urls = [
            entry['url']
            for realm in choices.context['auth_options'] for entry in realm['providers']
            if dict(parse_qsl(urlsplit(entry['url']).query)).get('provider') == provider
        ]
        self.assertEqual(len(urls), 1)
        start = browser.get(urls[0], secure=True)
        self.assertEqual(start.status_code, 200)
        exchange.assert_not_called()
        oauth = start.context['oauth_config']
        self.assertEqual(oauth['provider_type'], provider)
        if provider == 'wework':
            self.assertEqual(oauth['scope'], 'snsapi_privateinfo')
        session_name = settings.SESSION_COOKIE_NAME
        pending_cookie = start.cookies[session_name].value
        self.assertTrue(pending_cookie)
        callback = urlsplit(oauth['redirect_url'])
        callback_params = dict(parse_qsl(callback.query)) | {'code': code, 'state': oauth['state']}
        exchange.side_effect = office_http(provider, code, email, True, oauth['redirect_url'])
        authenticated = browser.get(callback.path, callback_params, secure=True)
        exchange.side_effect = AssertionError('Unexpected HTTP request outside the callback')
        self.assertRedirects(authenticated, reverse('serviceCenter'), fetch_redirect_response=False)
        self.directory.resolve_identity.assert_called_once_with(self.username, mail=email)
        _, expected_routes = office_routes(provider, code, email, True, oauth['redirect_url'])
        self.assertCountEqual([
            (request.method, urlsplit(request.url).path) for _, request in (item.args for item in exchange.call_args_list)
        ], expected_routes)
        employee_cookie = authenticated.cookies[session_name]
        self.assertTrue(employee_cookie.value)
        self.assertNotEqual(employee_cookie.value, pending_cookie)
        self.assertTrue(employee_cookie['secure'])
        self.assertTrue(employee_cookie['httponly'])
        self.assertEqual(employee_cookie['samesite'], 'Lax')
        return authenticated.url

    def assertAnonymousBrand(self, response):
        self.assertContains(response, '<title>账号自助服务</title>', html=True)
        self.assertNotContains(response, 'SSPPLAB')

    def assertEmployeeBrand(self, response):
        self.assertContains(response, f'<title>{self.brand_title}</title>', html=True)
        self.assertContains(response, f'<span>{self.brand_title}</span>', html=True)

    def assert_employee_pages(self, browser, center, user_agent):
        for page, response in (
            ('serviceCenter', center),
            ('index', browser.get(reverse('index'), secure=True, HTTP_USER_AGENT=user_agent)),
            ('changePassword', browser.get(reverse('changePassword'), secure=True, HTTP_USER_AGENT=user_agent)),
        ):
            with self.subTest(page=page):
                self.assertEmployeeBrand(response)
                self.assertDirectOperationLinks(response)
                navigation = re.search(
                    r'<nav[^>]*class="employee-navigation"[^>]*>(.*?)</nav>', response.content.decode(), re.DOTALL,
                )
                self.assertIsNotNone(navigation)
                for route in ('serviceCenter', 'changePassword', 'security'):
                    self.assertIn(f'href="{reverse(route)}"', navigation.group(1))
        self.assertNotContains(center, '默认目录')
        self.assertNotContains(center, 'data-ui-dropdown-go="switch"')
        self.assertContains(center, 'data-directory-display-name')
        self.assertRegex(center.content.decode(), fr'class="dashboard-account-name"[^>]*>\s*{self.username}\s*<')
        self.assertContains(center, f'action="{reverse("logout")}"')

    def assert_status_and_write(self, browser, center, user_agent, operation, rejected_user_agents):
        self.assertFalse(center.context['approvals'])
        self.assertFalse(center.context['totp_enabled'])
        self.assertNotContains(center, 'class="approval-panel"')
        self.assertNotContains(center, 'class="totp-manager"')

        status_url = reverse('api_account_status')
        self.assertContains(center, f'data-url="{status_url}"')
        status = browser.get(
            status_url, secure=True, HTTP_ACCEPT='application/json',
            HTTP_USER_AGENT=f'{user_agent} Language/zh_CN NetType/5G',
        )
        self.assertEqual(status.status_code, 200)
        self.assertTrue(status.json()['success'])
        data = status.json()['data']
        self.assertIs(data['locked'], True)
        self.assertEqual(data['display_name'], self.display_name)
        self.assertEqual(data['account_display'], self.upn)
        self.directory_factory.assert_called_with(read_only=True)
        self.directory.get_account_status.assert_called_once_with(self.username, include_display_name=True, include_upn=True)

        route, form_id, api_route = self.operations[operation]
        operation_page = browser.get(reverse(route), secure=True, HTTP_USER_AGENT=f'{user_agent} NetType/LTE')
        self.assertEmployeeBrand(operation_page)
        self.assertNotContains(operation_page, '默认目录')
        for name in ('sms_code', 'email_code', 'totp_code', 'approval_id'):
            self.assertNotContains(operation_page, f'name="{name}"')
        grant = center.context['code']
        self.assertTrue(grant)
        api_url = reverse(api_route)
        fields = self.operation_fields(operation_page, form_id, api_url)
        self.assertEqual(fields['username'], self.username)
        self.assertEqual(fields['code'], grant)
        password = '  CrossPlatform!Fixture48  '
        if operation == 'reset':
            fields.update(new_password=password, confirm_password=password)

        reads = self.directory.resolve_identity.call_count
        for changed, unexpected in rejected_user_agents.items():
            with self.subTest(user_agent_change=changed):
                denied_status = browser.get(status_url, secure=True, HTTP_USER_AGENT=unexpected)
                self.assertEqual(denied_status.status_code, 403)
                self.assertEqual(denied_status.json()['error_code'], 'AUTH_EXPIRED')
                denied = browser.post(
                    api_url, fields, secure=True, HTTP_ORIGIN=settings.PUBLIC_ORIGIN, HTTP_USER_AGENT=unexpected,
                )
                self.assertEqual(denied.status_code, 200)
                self.assertFalse(denied.json()['success'])
                self.assertEqual(denied.json()['error_code'], 'UNAUTHORIZED')
        self.assertEqual(self.directory.resolve_identity.call_count, reads)
        self.directory.unlock_account.assert_not_called()
        self.directory.reset_password.assert_not_called()

        result = browser.post(
            api_url, fields, secure=True, HTTP_ORIGIN=settings.PUBLIC_ORIGIN,
            HTTP_USER_AGENT=f'{user_agent} NetType/ETHERNET Language/en_US',
        )
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json()['success'], result.json())
        self.assertTrue(result.json()['data']['authorization_consumed'])
        self.directory.unlock_account.assert_called_once_with(self.username)
        if operation == 'reset':
            self.directory.reset_password.assert_called_once_with(self.username, password)
        else:
            self.directory.reset_password.assert_not_called()

        after = browser.get(
            status_url, secure=True, HTTP_ACCEPT='application/json', HTTP_USER_AGENT=f'{user_agent} NetType/5G',
        )
        if operation == 'unlock':
            self.assertTrue(result.json()['data']['identity_retained'])
            self.assertEqual(after.status_code, 200)
            self.assertTrue(after.json()['success'])
            replay = browser.post(api_url, fields, secure=True, HTTP_ORIGIN=settings.PUBLIC_ORIGIN,
                                  HTTP_USER_AGENT=user_agent)
            self.assertFalse(replay.json()['success'])
            self.directory.unlock_account.assert_called_once_with(self.username)
            step = browser.get(reverse('resetPassword'), secure=True, HTTP_USER_AGENT=user_agent)
            if browser.session['_oauth_state']['provider'] in ('wework', 'feishu'):
                self.assertEqual(step.status_code, 302)
                self.assertTrue(step.url.startswith('https://'))
        else:
            self.assertEqual(after.status_code, 403)
            self.assertEqual(after.json()['error_code'], 'AUTH_EXPIRED')

    def operation_fields(self, response, form_id, api_url):
        form = re.search(fr'<form\b[^>]*\bid="{form_id}"[^>]*>(.*?)</form>', response.content.decode(), re.DOTALL)
        self.assertIsNotNone(form)
        self.assertIn(f'action="{api_url}"', form.group())
        field_pattern = r'<input[^>]*\bname="(username|code|csrfmiddlewaretoken)" value="([^"]+)"'
        return {name: unescape(value) for name, value in re.findall(field_pattern, form.group(1))}
