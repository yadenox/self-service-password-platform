from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from datetime import timedelta

import pyotp
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.control.approval_models import ApprovalRequest
from apps.control import mfa
from apps.control.directory_login import directory_console_available
from apps.control.directory_role_models import DirectoryConsolePrincipal, DirectoryRoleGrant
from apps.control.directory_roles import resolve_principal
from apps.control.permissions import SESSION_COOKIE, bootstrap_roles, grant_role
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.ldap import directory_admin
from utils.ldap.factory import LDAPFactory
from utils.oauth import OAuthFactory


@override_settings(CONTROL_ENABLED=True, CONSOLE_MFA_REQUIRED=True)
class ConsoleDirectoryLoginTests(TestCase):
    employee = 'office-fixture'
    stable_id = '9c55bf61-d8a7-47ed-a9ef-6af22cee5836'
    directory_password = 'synthetic-employee-login-password'
    local_password = 'synthetic-local-console-password'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.now = int(time() // 30) * 30
        self.enterContext(patch('apps.control.mfa._now', side_effect=lambda: self.now))
        config = get_config()
        self.enterContext(patch.dict(config._config, {
            'auth': {**config.get_dict('auth'), 'directory_login': True,
                     'providers': ['wework', 'ding', 'feishu', 'oidc', 'entra']},
            'recovery': {'unlock': ['totp']},
        }))
        bootstrap_roles()
        self.rule = DirectoryRoleGrant.objects.create(
            realm='default', subject_type='user', name=self.employee, stable_id=self.stable_id, role='system',
        )
        self.live_roles = self.enterContext(patch.object(directory_admin, 'check_membership', return_value=set()))
        factory = self.enterContext(patch.object(LDAPFactory, 'create_adapter'))
        adapter = factory.return_value.__enter__.return_value
        adapter.resolve_identity.return_value = {'username': self.employee, 'stable_id': self.stable_id}
        adapter.authenticate.side_effect = lambda _, password: (password == self.directory_password, '')
        self.bridge = reverse('console_employee')
        self.home = reverse('console_home')
        self.login = reverse('console_login')
        self.activate = reverse('console_mfa_activate')
        self.challenge = reverse('console_mfa_challenge')

    def post(self, path, *, client=None, **fields):
        client = self.client if client is None else client
        return client.post(path, {**fields, 'csrfmiddlewaretoken': client.cookies['csrftoken'].value})

    def employee_login(self, *, client=None):
        client = self.client if client is None else client
        login = reverse('login')
        client.get(login)
        self.assertEqual(self.post(login, client=client, username=self.employee, password=self.directory_password).status_code, 302)

    def bind_employee_session(self, client, provider, *, username=None, stable_id=None):
        client.get(reverse('login'))
        request = RequestFactory().get('/')
        request.session = client.session
        username = self.employee if username is None else username
        stable_id = self.stable_id if stable_id is None else stable_id
        if provider == 'directory':
            SessionManager.bind_directory_identity(request, username, stable_id)
        elif provider == 'recovery':
            SessionManager.bind_recovery_identity(request, username, stable_id, 'unlock', ['totp'])
        else:
            SessionManager.bind_oauth_identity(request, username, stable_id, f'fixture-{provider}',
                                               {'email_verified': True}, provider=provider)
        request.session.save()
        client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key

    def promote(self, activation, *, client=None):
        client = self.client if client is None else client
        self.assertRedirects(self.post(self.bridge, client=client), self.activate)
        self.assertRedirects(client.get(self.home), self.login, fetch_redirect_response=False)
        opened = self.post(self.activate, client=client, action='start', activation_code=activation)
        self.assertEqual(opened.status_code, 200)
        provisioning = opened.context['provisioning']
        self.assertEqual(pyotp.parse_uri(provisioning['provisioning_uri']).name, f'{self.employee}@default')
        result = self.post(self.activate, client=client, action='confirm', code=pyotp.TOTP(provisioning['secret']).at(self.now))
        self.assertContains(result, 'console-recovery-codes')
        return provisioning['secret'], result.context['recovery_codes']

    def setup_activation(self):
        shadow = resolve_principal('default', self.employee, self.stable_id, create=True)
        return shadow, mfa.issue_console_activation(shadow)

    def test_local_login_precedes_employee_directory_login(self):
        page = self.client.get(self.login)
        self.assertContains(page, '本地管理员登录')
        self.assertContains(page, f'<form method="post" action="{self.login}"')
        self.assertContains(page, '<label for="id_username">本地管理员账号</label>', html=True)
        self.assertContains(page, '<label for="id_password">管理台密码</label>', html=True)
        self.assertContains(page, '<button type="submit">登录管理台</button>', html=True)
        self.assertContains(page, '先登录员工端，再从账号菜单打开「管理控制台」。')
        employee_login = f'<a class="console-sign-in-return" href="{reverse("login")}">前往员工登录</a>'
        self.assertContains(page, employee_login, html=True)
        body = page.content.decode()
        self.assertLess(body.index('登录管理台</button>'), body.index('前往员工登录</a>'))

    def test_anonymous_employee_pages_do_not_link_to_console(self):
        for route in ('index', 'login'):
            with self.subTest(route=route):
                page = self.client.get(reverse(route))
                self.assertNotContains(page, '管理控制台')
                self.assertNotContains(page, f'href="{self.login}"')
                self.assertNotContains(page, f'action="{self.bridge}"')

    @override_settings(APPROVALS_ENABLED=True, APPROVAL_REALMS=None)
    def test_directory_reviewer_can_decide_current_realm_approvals(self):
        self.rule.role = 'approver'
        self.rule.save(update_fields=['role'])
        _, activation = self.setup_activation()
        self.employee_login()
        self.promote(activation)
        self.assertEqual(self.client.get(reverse('console_approvals')).status_code, 200)

        def approval(stable_id, realm='default'):
            return ApprovalRequest.objects.create(realm=realm, stable_id=stable_id, requester='fixture-employee',
                                                  operation='unlock', expires_at=timezone.now() + timedelta(minutes=5))

        def decide(item, decision):
            response = self.post(reverse('console_approval_decision', args=[item.pk, decision]))
            item.refresh_from_db()
            return response.status_code, item.status

        item = approval('fixture-target')
        self.assertEqual(decide(item, 'approve'), (302, 'approved'))
        self.assertEqual(decide(item, 'revoke'), (302, 'revoked'))
        self.assertEqual(decide(approval('fixture-target'), 'deny'), (302, 'denied'))
        self.assertEqual(decide(approval(self.stable_id), 'approve'), (403, 'pending'))
        self.assertEqual(decide(approval('fixture-target', realm='other'), 'approve'), (403, 'pending'))
        revoked_role_request = approval('fixture-target')
        self.rule.delete()
        self.assertEqual(decide(revoked_role_request, 'approve')[1], 'pending')

    def test_employee_web_login_requires_csrf_activation_and_mfa(self):
        client = Client(enforce_csrf_checks=True)
        self.employee_login(client=client)
        source_cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
        self.assertEqual(client.get(self.bridge).status_code, 405)
        self.assertEqual(client.post(self.bridge).status_code, 403)
        self.assertEqual(self.post(self.bridge, client=client, username='wrong').status_code, 400)
        self.assertEqual(DirectoryConsolePrincipal.objects.count(), 0)
        shadow, token = self.setup_activation()
        self.promote(token, client=client)
        self.assertEqual(client.cookies[settings.SESSION_COOKIE_NAME].value, source_cookie)
        page = client.get(self.home)
        self.assertContains(page, self.employee)
        self.assertNotContains(page, shadow.get_username())
        self.assertEqual(client.get(reverse('console_password_change')).status_code, 403)
        self.assertEqual(self.post(reverse('console_password_change'), client=client).status_code, 403)

    def test_only_supported_employee_providers_are_accepted_and_unauthorized_user_is_not_created(self):
        for provider in ('wework', 'ding', 'feishu', 'directory', 'oidc', 'entra', 'recovery'):
            with self.subTest(provider=provider):
                client = Client()
                cache.clear()
                self.bind_employee_session(client, provider)
                grant = client.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
                if provider in ('oidc', 'entra', 'recovery'):
                    self.assertFalse(directory_console_available(grant))
                    self.assertEqual(self.post(self.bridge, client=client).status_code, 403)
                else:
                    self.assertTrue(directory_console_available(grant))
                    self.assertRedirects(self.post(self.bridge, client=client), self.activate)
        client = Client()
        self.bind_employee_session(client, 'directory', username='unassigned', stable_id='unassigned-identity')
        self.assertEqual(self.post(self.bridge, client=client).status_code, 403)
        self.assertEqual(DirectoryConsolePrincipal.objects.count(), 1)

    def test_oidc_console_requires_fresh_verified_login_role_and_mfa(self):
        oidc = {'issuer': 'https://id.invalid', 'client_id': 'alpha', 'allowed_email_domains': ['example.org']}
        with patch.dict(get_config().get_dict('oauth_providers'), {'oidc': oidc}):
            self.bind_employee_session(self.client, 'oidc')
            oidc['console_login'] = True
            self.assertEqual(self.post(self.bridge).status_code, 403)
            self.bind_employee_session(self.client, 'oidc', stable_id='other-id')
            self.assertEqual(self.post(self.bridge).status_code, 403)
            self.bind_employee_session(self.client, 'oidc')
            grant = self.client.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
            self.assertEqual(grant['oidc_console'], {'realm': 'default', 'domains': ['example.org'], 'application': {
                'issuer': 'https://id.invalid', 'client_id': 'alpha', 'tenant_claim': None, 'tenant_value': None,
                'backchannel_origin': None, 'ca_certs_file': None,
            }})
            self.assertTrue(directory_console_available(grant))
            with patch.dict(oidc, allowed_email_domains=['another.example']):
                self.assertFalse(directory_console_available(grant))
            _, activation = self.setup_activation()
            self.promote(activation)
            self.assertContains(self.client.get(self.home), self.employee)
            oidc['client_id'] = 'different-app'
            self.assertNotEqual(self.client.get(self.home).status_code, 200)

    def test_trusted_provider_must_belong_to_the_realm_and_bundled_adapter(self):
        self.bind_employee_session(self.client, 'wework')
        grant = self.client.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        self.assertFalse(directory_console_available({**grant, 'write_scope': 'unlock'}))
        config = get_config()
        with patch.dict(config._config, {'realms': {
            'default': {'providers': ['ding']}, 'east': {'providers': ['wework']},
        }}):
            self.assertFalse(directory_console_available(grant))
            self.assertFalse(directory_console_available({**grant, 'realm': 'missing'}))
        adapter = OAuthFactory.provider_class('wework')
        with TemporaryDirectory() as root:
            substitute = replace(adapter.__plugin__, path=Path(root) / 'authentication' / 'wework')
            with patch.object(adapter, '__plugin__', substitute):
                self.assertFalse(directory_console_available(grant))
                self.assertEqual(self.post(self.bridge).status_code, 403)
        self.assertTrue(directory_console_available(grant))

    def test_external_oidc_adapter_cannot_mint_console_scope(self):
        config = get_config()
        oidc = {'issuer': 'https://id.invalid', 'client_id': 'alpha', 'allowed_email_domains': ['example.org'],
                'console_login': True}
        adapter = OAuthFactory.provider_class('oidc')
        with TemporaryDirectory() as root, patch.dict(config.get_dict('oauth_providers'), {'oidc': oidc}):
            substitute = replace(adapter.__plugin__, path=Path(root) / 'authentication' / 'oidc')
            with patch.object(adapter, '__plugin__', substitute):
                self.bind_employee_session(self.client, 'oidc')
                grant = self.client.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
                self.assertNotIn('oidc_console', grant)
                self.assertEqual(self.post(self.bridge).status_code, 403)

    def test_employee_logout_and_employee_switch_invalidate_existing_console_sessions(self):
        _, activation = self.setup_activation()
        self.employee_login()
        _, recovery_codes = self.promote(activation)
        self.assertEqual(self.client.get(self.home).status_code, 200)
        old_console_cookie = self.client.cookies[SESSION_COOKIE].value
        self.assertEqual(self.post(reverse('logout')).status_code, 302)
        self.assertRedirects(self.client.get(self.home), self.login)

        self.employee_login()
        self.client.cookies[SESSION_COOKIE] = old_console_cookie
        self.assertRedirects(self.client.get(self.home), self.login)
        self.assertRedirects(self.post(self.bridge), self.challenge)
        self.assertRedirects(self.post(self.challenge, code=recovery_codes[0]), self.home)
        switched_cookie = self.client.cookies[SESSION_COOKIE].value
        self.bind_employee_session(self.client, 'directory', username='other', stable_id='other-directory-object')
        self.client.cookies[SESSION_COOKIE] = switched_cookie
        self.assertRedirects(self.client.get(self.home), self.login)

    def test_revoked_directory_grant_is_rechecked_during_mfa(self):
        _, activation = self.setup_activation()
        self.employee_login()
        self.assertRedirects(self.post(self.bridge), self.activate)
        self.rule.delete()
        self.assertRedirects(self.post(self.activate, action='start', activation_code=activation), self.login)
        self.assertEqual(self.post(self.bridge).status_code, 403)

    def test_pending_or_established_employee_session_fails_closed_if_directory_grant_changes(self):
        _, activation = self.setup_activation()
        self.employee_login()
        self.promote(activation)
        self.rule.delete()
        self.assertEqual(self.client.get(self.home).status_code, 403)
        DirectoryRoleGrant.objects.create(
            realm='default', subject_type='user', name=self.employee, stable_id=self.stable_id, role='system',
        )
        self.assertRedirects(self.client.get(self.home), self.login)

    def test_same_name_local_emergency_account_is_independent_and_shadow_is_not_password_enabled(self):
        shadow, _ = self.setup_activation()
        local = get_user_model().objects.create_user(self.employee, password=self.local_password)
        grant_role(local, 'system')
        local_token = mfa.issue_console_activation(local)
        self.employee_login()
        self.assertEqual(self.post(self.login, username=shadow.username, password=self.local_password).status_code, 401)
        # Even a direct DB administration mistake cannot enable shadow password authentication.
        shadow.set_password(self.local_password)
        shadow.save(update_fields=('password',))
        self.assertEqual(self.post(self.login, username=shadow.username, password=self.local_password).status_code, 401)
        self.assertRedirects(self.post(self.login, username=local.username, password=self.local_password), self.activate)
        started = self.post(self.activate, action='start', activation_code=local_token)
        first = pyotp.TOTP(started.context['provisioning']['secret']).at(self.now)
        self.assertContains(self.post(self.activate, action='confirm', code=first), 'console-recovery-codes')
        self.assertEqual(self.post(reverse('logout')).status_code, 302)
        self.live_roles.side_effect = AssertionError('Local emergency session should not need LDAP')
        self.assertEqual(self.client.get(self.home).status_code, 200)
        self.assertEqual(self.client.get(reverse('console_password_change')).status_code, 200)
        result = self.post(reverse('console_roles'), username=shadow.username, realm='default', role='operator', action='grant')
        self.assertContains(result, '找不到该本地控制台账号')
        self.assertFalse(shadow.groups.exists())
