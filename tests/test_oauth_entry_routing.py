from copy import deepcopy
from dataclasses import replace
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import Client, RequestFactory, SimpleTestCase
from django.urls import Resolver404, resolve

from apps.password_manager import views
from apps.password_manager.oauth_entry import (
    OFFICE_PROVIDERS, build_callback_uri, callback_entry, office_client_providers, office_session_user_agent_matches,
)
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.realms import REALM_SESSION_KEY, use_realm
from utils.ldap.factory import LDAPFactory
from utils.oauth import OAuthFactory
from utils.oauth.login import LoginDeclarationError


CLIENTS = (
    ('wework', 'Mozilla/5.0 (iPhone) MicroMessenger/8.0 wxwork/5.1.0'),
    ('ding', 'Mozilla/5.0 (Linux; Android 15) DingTalk/8.0 AliApp(DingTalk/8.0)'),
    ('feishu', 'Mozilla/5.0 Feishu/8.6.0'),
    ('feishu', 'Mozilla/5.0 Lark/8.6.0 LarkLocale/en_US'),
)


class OfficeEntryRoutingTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = get_config()
        self.auth = self.config.get_dict('auth')
        self.app = self.config.get_dict('app')
        self.enterContext(patch.dict(self.auth, {'providers': ['wework', 'ding', 'feishu'], 'directory_login': True}))
        self.enterContext(patch.dict(self.app, {
            'landing_page': 'index', 'auto_redirect_in_mobile': False, 'auto_redirect_in_office_clients': True,
        }))

    def realms(self, **entries):
        common = {'ldap': self.config.get_dict('ldap'), 'oauth_providers': self.config.get_dict('oauth_providers')}
        return patch.dict(self.config._config, {'realms': {
            name: {**deepcopy(common), 'providers': providers}
            for name, providers in entries.items()
        }})

    def test_explicit_office_user_agents_route_only_to_matching_entry(self):
        for provider, user_agent in CLIENTS:
            with self.subTest(user_agent=user_agent):
                response = self.client.get('/', HTTP_USER_AGENT=user_agent)
                self.assertRedirects(response, f'/auth/{provider}?next=serviceCenter', fetch_redirect_response=False)

    def test_plugin_office_metadata_supplies_generic_route_and_session_marker(self):
        base = OAuthFactory.provider_class('feishu')

        class ExampleOffice(base):
            office_client_markers = ('ExampleDesk',)

        class DuplicateOffice(base):
            office_client_markers = ('WXWork',)

        class Partner(base):
            login = replace(base.login, label='Partner', client_markers=('PartnerDesk',))

        agent = 'Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 ExampleDesk/2.1'
        with patch.dict(OAuthFactory._providers), patch.dict(self.auth, providers=['exampleoffice']):
            OAuthFactory.register_provider('exampleoffice', ExampleOffice)
            OAuthFactory.register_provider('partner', Partner)
            OAuthFactory.validate_client_markers(['partner'])
            self.assertEqual(OFFICE_PROVIDERS['exampledesk'], 'exampleoffice')
            self.assertEqual(OFFICE_PROVIDERS['lark'], 'feishu')
            self.assertNotIn('partner', OFFICE_PROVIDERS.values())
            self.assertEqual(office_client_providers(agent), {'exampleoffice'})
            self.assertTrue(office_session_user_agent_matches('exampleoffice', agent, agent + ' NetType/WIFI'))
            self.assertFalse(office_session_user_agent_matches('exampleoffice', agent, agent.replace('2.1', '2.2')))
            self.assertRedirects(self.client.get('/', HTTP_USER_AGENT=agent),
                                 '/auth?next=serviceCenter&provider=exampleoffice', fetch_redirect_response=False)
            with self.assertRaises(Resolver404):
                resolve('/auth/exampleoffice')
            with self.assertRaises(LoginDeclarationError):
                OAuthFactory.register_provider('duplicatedoffice', DuplicateOffice)
        self.assertNotIn('exampledesk', OFFICE_PROVIDERS)

    def test_normal_ambiguous_and_lookalike_user_agents_keep_web_home(self):
        for user_agent in (
            'Mozilla/5.0 Mobile Android', 'Mozilla/5.0 MicroMessenger/8.0',
            'Mozilla/5.0 LarkExtension', 'Mozilla/5.0 wxwork/5.0 DingTalk/8.0',
        ):
            with self.subTest(user_agent=user_agent):
                self.assertTemplateUsed(self.client.get('/', HTTP_USER_AGENT=user_agent), 'home.html')
        with patch.dict(self.auth, {'providers': ['wework']}):
            self.assertTemplateUsed(self.client.get('/', HTTP_USER_AGENT=CLIENTS[1][1]), 'home.html')
            with patch.dict(self.app, {'auto_redirect_in_mobile': True}):
                self.assertTemplateUsed(self.client.get('/', HTTP_USER_AGENT='Mobile wxwork/5.0 DingTalk/8.0'), 'home.html')

    def test_office_routing_can_be_disabled_independently_of_legacy_mobile_setting(self):
        with patch.dict(self.app, {'auto_redirect_in_office_clients': False}):
            self.assertTemplateUsed(self.client.get('/', HTTP_USER_AGENT=CLIENTS[0][1]), 'home.html')
            with patch.dict(self.app, {'auto_redirect_in_mobile': True}):
                self.assertRedirects(
                    self.client.get('/', HTTP_USER_AGENT=CLIENTS[0][1]),
                    '/auth?next=serviceCenter', fetch_redirect_response=False,
                )

    def test_multiple_realms_require_unique_provider_match_or_explicit_realm(self):
        user_agent = CLIENTS[0][1]
        with self.realms(employees=['wework', 'ding'], vendors=['wework']):
            self.assertTemplateUsed(self.client.get('/', HTTP_USER_AGENT=user_agent), 'home.html')
            response = self.client.get('/', {'realm': 'vendors'}, HTTP_USER_AGENT=user_agent)
            self.assertRedirects(response, '/auth/wework?next=serviceCenter&realm=vendors', fetch_redirect_response=False)
        with self.realms(employees=[], vendors=['wework']):
            response = self.client.get('/', HTTP_USER_AGENT=user_agent)
            self.assertRedirects(response, '/auth/wework?next=serviceCenter&realm=vendors', fetch_redirect_response=False)
            self.assertTemplateUsed(self.client.get('/', {'realm': 'employees'}, HTTP_USER_AGENT=user_agent), 'home.html')

    def test_home_preserves_active_directory_and_office_authorizations(self):
        user_agent = CLIENTS[0][1]
        with self.realms(employees=['wework'], vendors=['wework']):
            for kind in ('directory', 'wework'):
                with self.subTest(kind=kind), use_realm('employees'):
                    request = RequestFactory().get('/', HTTP_USER_AGENT=user_agent)
                    request.session = SessionStore()
                    if kind == 'directory':
                        SessionManager.bind_directory_identity(request, 'employee', 'fixture-employee')
                    else:
                        SessionManager.bind_oauth_identity(request, 'employee', 'fixture-employee', 'staff-oauth', {}, provider=kind)
                    request.session.save()
                    session_key = request.session.session_key
                    browser = Client(HTTP_USER_AGENT=user_agent)
                    browser.cookies[settings.SESSION_COOKIE_NAME] = session_key
                    for params in ({}, {'realm': 'vendors'}):
                        self.assertTemplateUsed(browser.get('/', params), 'home.html')
                        self.assertEqual(browser.session.session_key, session_key)
                        self.assertEqual(browser.session[REALM_SESSION_KEY], 'employees')
                        self.assertEqual(browser.session[SessionManager.OAUTH_AUTH_SESSION_KEY]['provider'], kind)
                        self.assertNotIn(SessionManager.OAUTH_STATE_SESSION_KEY, browser.session)
                    self.assertEqual(browser.get('/changePassword').context['employee_change_username'], 'employee')
                    other_realm = browser.get('/changePassword', {'realm': 'vendors'})
                    self.assertEqual(other_realm.context['employee_change_username'], '')
                    self.assertEqual(browser.get('/auth/wework').status_code, 200)
                    self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, browser.session)
                    self.assertEqual(browser.session[SessionManager.OAUTH_STATE_SESSION_KEY]['destination'], 'serviceCenter')

    def test_im_entry_callback_keeps_service_center_and_explicit_operation_targets(self):
        provider_profiles = (
            ('wework', '/serviceCenter', {}, {'status': 1, 'UserId': 'employee', 'Email': 'employee@example.invalid'}),
            ('ding', '/resetPassword', {'next': 'resetPassword'}, {'active': True, 'userid': 'employee', 'email': 'employee@example.invalid'}),
            ('feishu', '/unlockAccount', {'next': 'unlockAccount'}, {
                'email': 'employee@example.invalid',
                'status': {'is_activated': True, 'is_frozen': False, 'is_resigned': False, 'is_exited': False, 'is_unjoin': False},
            }),
        )
        for provider, destination, params, profile in provider_profiles:
            with self.subTest(provider=provider):
                browser = Client()
                external = Mock()
                external.get_auth_config.side_effect = lambda _, uri: {'redirect_url': uri, 'provider_type': provider}
                external.get_user_detail.return_value = (True, 'provider-employee', profile)
                directory = MagicMock()
                directory.__enter__.return_value = directory
                directory.resolve_identity.return_value = {'username': 'employee', 'stable_id': 'fixture-employee'}
                with patch.object(views, '_oauth_provider', return_value=external), patch.object(LDAPFactory, 'create_adapter', return_value=directory):
                    start = browser.get(f'/auth/{provider}', params)
                    self.assertEqual(start.status_code, 200)
                    oauth = start.context['oauth_config']
                    uri = urlsplit(oauth['redirect_url'])
                    self.assertEqual(parse_qs(uri.query)['entry'], [f'default.{provider}'])
                    result = browser.get(uri.path, {
                        'entry': f'default.{provider}', 'state': oauth['state'], 'code': f'code-{provider}',
                    })
                self.assertRedirects(result, destination, fetch_redirect_response=False)
                external.get_user_detail.assert_called_once_with(f'code-{provider}', oauth['redirect_url'])

    def test_legacy_auth_keeps_callback_destination_and_rejects_external_next(self):
        with patch.dict(self.config.get_dict('oauth'), {'redirect_url_prefix': '/unlockAccount'}):
            self.assertEqual(self.client.get('/auth', {'provider': 'wework'}).status_code, 200)
            self.assertEqual(self.client.session[SessionManager.OAUTH_STATE_SESSION_KEY]['destination'], 'unlockAccount')
        for next_url in ('https://foreign.example/', '//foreign.example/', 'console'):
            with self.subTest(next_url=next_url):
                self.assertRedirects(
                    self.client.get('/auth/wework', {'next': next_url}), '/messages?result=INVALID_STATE',
                    fetch_redirect_response=False,
                )

    def test_wework_scope_is_bound_to_callback_and_silent_userid_is_unchanged(self):
        scope = self.config.get_dict('oauth_providers.wework')
        mapping = self.config.get_dict('oauth.user_identifier_mapping')
        external = Mock()
        external.get_auth_config.side_effect = lambda _, uri: {'redirect_url': uri, 'provider_type': 'wework'}
        external.get_user_detail.return_value = (True, 'Employee.Office', {'status': 1, 'userid': 'Employee.Office'})
        directory = MagicMock()
        directory.__enter__.return_value = directory
        directory.resolve_identity.return_value = {'username': 'Employee.Office', 'stable_id': 'fixture-employee'}
        with (
            patch.dict(self.auth, {'providers': ['wework']}),
            patch.object(views, '_oauth_provider', return_value=external),
            patch.object(LDAPFactory, 'create_adapter', return_value=directory),
        ):
            start = self.client.get('/auth/wework').context['oauth_config']
            self.assertEqual(start['scope'], 'snsapi_privateinfo')
            path = urlsplit(start['redirect_url']).path
            with patch.dict(scope, {'scope': 'snsapi_base'}), patch.dict(mapping, {'wework': {'primary': 'userid', 'fallback': []}}):
                mismatch = self.client.get(path, {'state': start['state'], 'code': 'different-scope'})
                self.assertRedirects(mismatch, '/messages?result=INVALID_STATE', fetch_redirect_response=False)
                external.get_user_detail.assert_not_called()
                started = self.client.get('/auth/wework').context['oauth_config']
                self.assertEqual(started['scope'], 'snsapi_base')
                completed = self.client.get(path, {'state': started['state'], 'code': 'silent-fixture'})
                self.assertRedirects(completed, '/serviceCenter', fetch_redirect_response=False)
        directory.resolve_identity.assert_called_once_with('Employee.Office')

    def test_shared_callback_rules_preserve_existing_uri_and_entry_requirements(self):
        self.assertIsNone(callback_entry('default', 'wework', 1, 1))
        self.assertEqual(callback_entry('staff', 'wework', 2, 1), 'staff.wework')
        self.assertEqual(callback_entry('staff', 'ding', 1, 2), 'staff.ding')
        self.assertEqual(callback_entry('default', 'oidc', 1, 1), 'default.oidc')
        self.assertEqual(build_callback_uri('https://site.test:8443', '/resetPassword', 'staff.ding'),
                         'https://site.test:8443/resetPassword?entry=staff.ding')
        self.assertEqual(build_callback_uri('https://site.test', '/unlockAccount'), 'https://site.test/unlockAccount')
