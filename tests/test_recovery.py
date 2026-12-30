from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.test import Client, SimpleTestCase
from django.urls import reverse

from apps.password_manager import recovery
from apps.password_manager.response_handler import SessionManager
from tests.settings import data as offline_config
from utils.config import get_config
from utils.config.realms import REALM_SESSION_KEY, current_realm
from utils.ldap.errors import LDAPErrorCode, LDAPException


USERNAME = 'sample.employee'
DN = 'uid=sample.employee,ou=People,dc=example,dc=invalid'
STABLE_ID = 'ca1c08e4-e952-4cab-bc5c-78a98d081f3c'


class RecoveryTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = deepcopy(offline_config)
        self.config['recovery'] = {
            'reset': [['email', 'totp'], ['passkey']],
            'unlock': ['recovery_code'],
        }
        self.enterContext(patch.object(get_config(), '_config', self.config))
        self.directory = Mock()
        self.directory.__enter__ = Mock(return_value=self.directory)
        self.directory.__exit__ = Mock(return_value=False)
        self.directory.resolve_identity.return_value = {
            'username': USERNAME, 'stable_id': STABLE_ID, 'dn': DN,
        }
        self.factory = self.enterContext(patch.object(recovery.LDAPFactory, 'create_adapter', return_value=self.directory))
        self.begin_method = self.enterContext(patch.object(recovery, 'begin_method'))
        self.verify_method = self.enterContext(patch.object(recovery, 'verify_method', return_value=True))

    def start(self, client=None, *, operation='reset', username=USERNAME, group='0', **fields):
        return (client or self.client).post(
            reverse('recover') + f'?operation={operation}',
            {'username': username, 'group': group, **fields},
        )

    def challenge(self, client=None):
        return (client or self.client).get(reverse('verify'))

    def verify(self, step, client=None, *, response='synthetic-verification', **fields):
        return (client or self.client).post(reverse('verify'), {'step': step, 'response': response, **fields})

    def test_entry_links_keep_current_enterprise_routes_and_help(self):
        response = self.client.get(reverse('forgot_password'), HTTP_USER_AGENT='wxwork/5.0')
        self.assertContains(response, '找回密码')
        self.assertContains(response, '企业账号')
        self.assertNotContains(response, '所属组织为')
        self.assertContains(response, '邮箱验证码、验证器动态码')
        self.assertContains(response, 'provider=wework')
        self.assertContains(response, 'next=resetPassword')
        self.assertContains(response, 'href="/help"')
        unlock = self.client.get(reverse('recover') + '?operation=unlock', HTTP_USER_AGENT='wxwork/5.0')
        self.assertContains(unlock, 'next=unlockAccount')
        self.config['recovery'] = {'reset': [], 'unlock': []}
        self.assertNotContains(self.client.get(reverse('forgot_password')), 'name="username"')
        self.assertEqual(self.start().status_code, 400)
        self.factory.assert_not_called()

    def test_recovery_does_not_require_any_enterprise_provider(self):
        self.config['auth'].pop('provider', None)
        self.config['auth']['providers'] = []
        response = self.client.get(reverse('forgot_password'))
        self.assertContains(response, '验证身份')
        self.assertNotContains(response, '其他身份验证方式')
        self.assertEqual(self.start(operation='unlock').status_code, 302)
        step = self.challenge().context['step']
        self.assertRedirects(self.verify(step), reverse('unlockAccount'), fetch_redirect_response=False)

    def test_explicit_realm_selects_its_policy_and_saves_recovery_scope(self):
        self.config['realms'] = {
            'west': {'label': '西区', 'recovery': {'unlock': ['email']}},
            'east': {'label': '东区', 'recovery': {'unlock': ['recovery_code']}},
        }

        def find_identity(username):
            self.assertEqual(username, USERNAME)
            self.assertEqual(current_realm(), 'east')
            return {'username': USERNAME, 'dn': DN, 'stable_id': STABLE_ID}

        self.directory.resolve_identity.side_effect = find_identity
        response = self.client.get(reverse('recover') + '?operation=unlock&realm=east')
        self.assertContains(response, '所属组织为 东区')
        self.assertContains(response, '备用恢复码')
        self.assertEqual(self.start(operation='unlock', realm='east').status_code, 302)
        self.assertEqual(self.client.session[REALM_SESSION_KEY], 'east')
        step = self.challenge()
        self.assertContains(step, '备用恢复码')
        self.assertEqual(self.verify(step.context['step'], realm='west').status_code, 400)
        self.assertRedirects(self.verify(step.context['step']), reverse('unlockAccount'), fetch_redirect_response=False)
        self.assertEqual(self.client.session[SessionManager.OAUTH_AUTH_SESSION_KEY]['realm'], 'east')

    def test_requires_every_method_in_selected_group_and_pins_reset_grant(self):
        self.assertRedirects(self.start(), reverse('verify'), fetch_redirect_response=False)
        first = self.challenge()
        self.assertContains(first, '邮箱验证码')
        self.assertNotContains(first, USERNAME)
        self.assertNotContains(first, STABLE_ID)
        self.assertRedirects(self.verify(first.context['step']), reverse('verify'), fetch_redirect_response=False)
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, self.client.session)
        second = self.challenge()
        self.assertContains(second, '验证器动态码')
        self.assertNotEqual(first.context['step'], second.context['step'])
        self.assertEqual(self.verify(first.context['step']).status_code, 400)
        self.verify_method.assert_called_once()
        self.assertRedirects(self.verify(second.context['step']), reverse('resetPassword'), fetch_redirect_response=False)
        grant = self.client.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        self.assertEqual(grant['provider'], 'recovery')
        self.assertEqual(grant['stable_id'], STABLE_ID)
        self.assertEqual(grant['operation'], 'reset')
        self.assertEqual(grant['methods'], ['email', 'totp'])
        self.assertEqual([call.kwargs['method'] for call in self.verify_method.call_args_list], ['email', 'totp'])
        self.assertEqual(self.verify(second.context['step']).status_code, 200)
        self.assertEqual(self.verify_method.call_count, 2)
        self.assertTrue(SessionManager.can_operate(grant, 'reset'))
        self.assertFalse(SessionManager.can_operate(grant, 'unlock'))

    def test_supported_alternative_group_uses_only_its_own_proof(self):
        self.begin_method.return_value = {'challenge': 'opaque', 'allowCredentials': []}
        self.assertRedirects(self.start(group='1'), reverse('verify'), fetch_redirect_response=False)
        step = self.challenge()
        self.assertContains(step, '使用通行密钥验证')
        self.assertContains(step, 'recovery-passkey-options')
        self.assertRedirects(
            self.verify(step.context['step'], response='{"id":"synthetic"}'),
            reverse('resetPassword'), fetch_redirect_response=False,
        )
        self.begin_method.assert_called_once()
        self.verify_method.assert_called_once()
        self.assertEqual(self.verify_method.call_args.kwargs['method'], 'passkey')

    def test_unknown_account_uses_same_visible_flow_and_cannot_verify(self):
        self.assertRedirects(self.start(), reverse('verify'), fetch_redirect_response=False)
        known = self.challenge()
        unknown_client = Client()
        self.directory.resolve_identity.side_effect = LDAPException(LDAPErrorCode.ACCOUNT_NOT_FOUND)
        self.assertRedirects(
            self.start(unknown_client, username='unknown.employee'), reverse('verify'), fetch_redirect_response=False,
        )
        unknown = self.challenge(unknown_client)
        self.assertEqual(unknown.context['method'], known.context['method'])
        self.assertEqual(unknown.context['message'], known.context['message'])
        self.assertNotContains(unknown, 'unknown.employee')
        self.assertIsNone(self.begin_method.call_args.kwargs['identity'])
        result = self.verify(unknown.context['step'], unknown_client)
        self.assertContains(result, '验证未通过')
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, unknown_client.session)
        self.verify_method.assert_not_called()

    def test_unknown_account_passkey_challenge_is_verified_as_a_decoy(self):
        self.begin_method.return_value = {'challenge': 'opaque', 'allowCredentials': []}
        self.directory.resolve_identity.side_effect = LDAPException(LDAPErrorCode.ACCOUNT_NOT_FOUND)
        self.assertEqual(self.start(group='1').status_code, 302)
        step = self.challenge()
        self.assertContains(step, '使用通行密钥验证')
        self.assertContains(self.verify(step.context['step']), '验证未通过')
        self.verify_method.assert_called_once()
        self.assertIsNone(self.verify_method.call_args.kwargs['identity'])
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, self.client.session)

    def test_browser_and_client_supplied_operation_cannot_reuse_challenge(self):
        self.start(operation='unlock')
        step = self.challenge().context['step']
        other = Client()
        self.assertContains(self.verify(step, other), '本次验证已失效')
        self.assertEqual(self.verify(step, operation='reset').status_code, 400)
        self.assertEqual(self.verify(step, realm='other').status_code, 400)
        self.verify_method.assert_not_called()
        self.assertRedirects(self.verify(step), reverse('unlockAccount'), fetch_redirect_response=False)
        grant = self.client.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        self.assertFalse(SessionManager.can_operate(grant, 'reset'))

    def test_concurrent_submissions_can_only_verify_and_issue_once(self):
        self.assertEqual(self.start(operation='unlock').status_code, 302)
        step = self.challenge().context['step']
        duplicate_client = Client()
        duplicate_client.cookies = deepcopy(self.client.cookies)
        entered = Event()
        release = Event()

        def verify_once(*_, **__):
            entered.set()
            return release.wait(timeout=5)

        self.verify_method.side_effect = verify_once
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(self.verify, step)
            try:
                self.assertTrue(entered.wait(timeout=5))
                duplicate = executor.submit(self.verify, step, duplicate_client)
                self.assertNotEqual(duplicate.result(timeout=5).status_code, 302)
            finally:
                release.set()
            self.assertRedirects(first.result(timeout=5), reverse('unlockAccount'), fetch_redirect_response=False)
        self.verify_method.assert_called_once()

    def test_directory_replacement_rejects_proof_before_or_after_verification(self):
        initial = dict(self.directory.resolve_identity.return_value)
        replacement = {**initial, 'stable_id': 'new-stable-id'}
        self.start(operation='unlock')
        step = self.challenge().context['step']
        self.directory.resolve_identity.return_value = replacement
        self.assertContains(self.verify(step), '验证未通过')
        self.verify_method.assert_not_called()
        self.directory.resolve_identity.return_value = initial
        self.start(operation='unlock')
        step = self.challenge().context['step']
        self.directory.resolve_identity.side_effect = [initial, replacement]
        self.assertEqual(self.verify(step).status_code, 400)
        self.verify_method.assert_called_once()
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, self.client.session)

    def test_expired_or_reconfigured_challenge_no_longer_accepts_proofs(self):
        self.start(operation='unlock')
        step = self.challenge().context['step']
        key = recovery._key('flow', self.client.session.session_key)
        item = cache.get(key)
        cache.set(key, {**item, 'expires_at': 0}, timeout=60)
        self.assertContains(self.verify(step), '本次验证已失效')
        self.start(operation='unlock')
        step = self.challenge().context['step']
        self.config['recovery']['unlock'] = ['totp']
        self.assertContains(self.verify(step), '本次验证已失效')
        self.verify_method.assert_not_called()

    def test_rate_limit_rejects_before_directory_lookup(self):
        with patch.object(recovery, 'START_LIMITS', (1, 99, 99)):
            self.assertEqual(self.start(username='first.employee').status_code, 302)
            self.assertEqual(self.start(Client(), username='other.employee').status_code, 429)
        self.directory.resolve_identity.assert_called_once()
        self.begin_method.assert_called_once()

    def test_sensitive_posts_require_csrf(self):
        protected_client = Client(enforce_csrf_checks=True)
        self.assertEqual(self.start(protected_client).status_code, 403)
        protected_client.get(reverse('forgot_password'))
        token = protected_client.cookies['csrftoken'].value
        result = self.start(protected_client, operation='unlock', csrfmiddlewaretoken=token)
        self.assertEqual(result.status_code, 302)
        step = self.challenge(protected_client).context['step']
        self.assertEqual(self.verify(step, protected_client).status_code, 403)
        self.verify_method.assert_not_called()

    def test_unavailable_atomic_cache_denies_before_contact_or_directory_access(self):
        with patch.object(recovery, 'cache_supports_atomic_operations', return_value=False):
            self.assertEqual(self.start().status_code, 503)
        self.factory.assert_not_called()
        self.begin_method.assert_not_called()
