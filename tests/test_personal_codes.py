from copy import deepcopy
from time import time
from unittest.mock import MagicMock, patch

import pyotp
from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from apps.control.factor_models import TotpEnrollment
from apps.control.models import PersonalRecoveryCodeSet
from apps.password_manager import factors
from apps.password_manager.personal_codes import CODE_COUNT, verify_personal_code
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.realms import use_realm
from utils.ldap.factory import LDAPFactory


@override_settings(CONTROL_ENABLED=True)
class PersonalRecoveryCodeTests(TestCase):
    realm = 'staff'
    other_realm = 'branch'
    username = 'fixture-employee'
    stable_id = 'fixture-stable-employee'
    password = ' Current!Fixture8 '

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = get_config()
        realm_data = {
            'ldap': config.get_dict('ldap'),
            'oauth_providers': config.get_dict('oauth_providers'),
            'providers': ['wework'],
        }
        self.recovery = {'reset': [['email', 'totp'], ['recovery_code']], 'unlock': ['totp']}
        self.totp_config = {'enabled': False, 'fernet_key': Fernet.generate_key().decode('ascii')}
        self.enterContext(patch.object(config, '_config', {
            **config.to_dict(),
            'auth': {'providers': ['wework'], 'directory_login': True},
            'realms': {name: deepcopy(realm_data) for name in (self.realm, self.other_realm)},
            'recovery': self.recovery,
            'mfa': {'totp': self.totp_config},
        }))

        identity = {
            'username': self.username, 'stable_id': self.stable_id,
            'dn': f'uid={self.username},ou=employees,dc=example,dc=invalid',
        }
        self.directory = MagicMock()
        self.directory.__enter__.return_value = self.directory
        self.directory.resolve_identity.return_value = identity
        self.directory.authenticate.side_effect = lambda _, password: (password == self.password, '')
        self.enterContext(patch.object(LDAPFactory, 'create_adapter', return_value=self.directory))
        self.url = reverse('personal_recovery_codes')

    def browser(self, provider='directory'):
        request = RequestFactory().get(self.url)
        request.session = SessionStore()
        with use_realm(self.realm):
            if provider == 'recovery':
                SessionManager.bind_recovery_identity(request, self.username, self.stable_id, 'reset', ['recovery_code'])
            elif provider == 'wework':
                SessionManager.bind_oauth_identity(request, self.username, self.stable_id, 'fixture-oauth-id', {})
            else:
                SessionManager.bind_directory_identity(request, self.username, self.stable_id)
        request.session.save()
        client = Client(enforce_csrf_checks=True)
        client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
        self.assertEqual(client.get(reverse('changePassword')).status_code, 200)
        grant = request.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        return client, {'username': grant['username'], 'code': grant['code']}

    def post(self, client, url, fields):
        csrf = client.cookies[settings.CSRF_COOKIE_NAME].value
        return client.post(url, fields, HTTP_X_CSRFTOKEN=csrf)

    def generate(self, client, grant, **proof):
        response = self.post(client, self.url, {**grant, 'password': self.password, **proof})
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertEqual(len(response.context['codes']), CODE_COUNT)
        for code in response.context['codes']:
            self.assertContains(response, code, count=1)
        return response.context['codes']

    def enroll(self, client, grant):
        started = self.post(client, reverse('factor_totp_start'), {**grant, 'password': self.password}).json()
        self.assertTrue(started['success'], started)
        totp = pyotp.TOTP(started['data']['secret'])
        step = int(time() // totp.interval) * totp.interval
        with patch.object(factors, 'time', return_value=step):
            result = self.post(client, reverse('factor_totp_confirm'), {**grant, 'totp_code': totp.at(step)}).json()
        self.assertTrue(result['success'], result)
        return totp, step

    def test_codes_render_once_and_are_bound_to_the_target_and_realm(self):
        client, grant = self.browser()
        before = client.get(self.url)
        self.assertEqual(before.context['available_codes'], 0)
        missing_csrf = client.post(self.url, {**grant, 'password': self.password})
        self.assertEqual(missing_csrf.status_code, 403)
        self.assertFalse(PersonalRecoveryCodeSet.objects.exists())

        codes = self.generate(client, grant)
        record = PersonalRecoveryCodeSet.objects.get(realm=self.realm, stable_id=self.stable_id)
        self.assertEqual(len(set(record.code_digests)), CODE_COUNT)
        for digest in record.code_digests:
            self.assertRegex(digest, r'\A[0-9a-f]{64}\Z')
        self.directory.authenticate.assert_called_once_with(self.username, self.password)

        code = codes[0]
        with use_realm(self.other_realm):
            self.assertFalse(verify_personal_code(self.other_realm, self.stable_id, code))
        with use_realm(self.realm):
            self.assertFalse(verify_personal_code(self.realm, 'another-stable-id', code))
            self.assertTrue(verify_personal_code(self.realm, self.stable_id, code.replace('-', '').lower()))
            self.assertFalse(verify_personal_code(self.realm, self.stable_id, code))

        page = client.get(self.url)
        self.assertEqual(page.context['available_codes'], CODE_COUNT - 1)
        for issued in codes:
            self.assertNotContains(page, issued)

    def test_rotation_requires_current_password_and_atomically_replaces_the_set(self):
        client, grant = self.browser(provider='wework')
        codes = self.generate(client, grant)
        old = PersonalRecoveryCodeSet.objects.get().code_digests

        denied = self.post(client, self.url, {**grant, 'password': 'incorrect'})
        self.assertEqual(denied.status_code, 400)
        self.assertEqual(PersonalRecoveryCodeSet.objects.get().code_digests, old)

        matching = self.directory.resolve_identity.return_value
        replaced = {**matching, 'stable_id': 'replacement-object'}
        with patch.object(self.directory, 'resolve_identity', side_effect=[matching, replaced]):
            self.assertEqual(self.post(client, self.url, {**grant, 'password': self.password}).status_code, 400)
        self.assertEqual(PersonalRecoveryCodeSet.objects.get().code_digests, old)

        with patch('apps.password_manager.personal_codes.notify_security_change') as notify:
            replacement = self.generate(client, grant)
            notify.assert_called_once()
            self.assertEqual(notify.call_args.args[1], 'recovery_codes_generated')
        self.assertEqual(PersonalRecoveryCodeSet.objects.count(), 1)
        with use_realm(self.realm):
            self.assertFalse(verify_personal_code(self.realm, self.stable_id, codes[0]))
            self.assertTrue(verify_personal_code(self.realm, self.stable_id, replacement[0]))

    def test_active_totp_requires_fresh_proof_to_issue_or_replace_personal_codes(self):
        client, grant = self.browser()
        totp, step = self.enroll(client, grant)
        self.assertContains(client.get(self.url), 'name="totp_code"')
        form = {**grant, 'password': self.password}
        self.assertContains(self.post(client, self.url, form), '请填写验证器动态码。', status_code=400)
        self.assertFalse(PersonalRecoveryCodeSet.objects.exists())

        step += totp.interval
        proof = {'totp_code': totp.at(step)}
        with patch.object(factors, 'time', return_value=step):
            codes = self.generate(client, grant, **proof)
            digests = PersonalRecoveryCodeSet.objects.get().code_digests
            self.assertContains(self.post(client, self.url, form), '请填写验证器动态码。', status_code=400)
            replay = self.post(client, self.url, {**form, **proof})
            self.assertContains(replay, '动态口令已使用', status_code=400)
        self.assertEqual(PersonalRecoveryCodeSet.objects.get().code_digests, digests)

        step += totp.interval
        with patch.object(factors, 'time', return_value=step):
            replacement = self.generate(client, grant, totp_code=totp.at(step))
        with use_realm(self.realm):
            self.assertFalse(verify_personal_code(self.realm, self.stable_id, codes[0]))
            self.assertTrue(verify_personal_code(self.realm, self.stable_id, replacement[0]))

    def test_personal_code_revocation_rolls_back_on_failure_and_consumes_once(self):
        client, grant = self.browser()
        codes = self.generate(client, grant)
        self.enroll(client, grant)
        status_url = reverse('factor_totp_status')
        self.assertTrue(client.get(status_url).json()['data']['recovery_code_available'])
        revoke = reverse('factor_totp_revoke')
        form = {**grant, 'password': self.password, 'recovery_code': codes[0]}
        original_digests = PersonalRecoveryCodeSet.objects.get().code_digests

        both = self.post(client, revoke, {**form, 'totp_code': '123456'}).json()
        self.assertEqual(both['error_code'], 'TOTP_REVOKE_PROOF_REQUIRED')
        wrong_password = self.post(client, revoke, {**form, 'password': 'incorrect'}).json()
        self.assertEqual(wrong_password['error_code'], 'TOTP_ENROLLMENT_AUTH_FAILED')
        wrong_code = self.post(client, revoke, {**form, 'recovery_code': 'invalid'}).json()
        self.assertEqual(wrong_code['error_code'], 'TOTP_RECOVERY_CODE_INVALID')
        self.assertTrue(TotpEnrollment.objects.filter(realm=self.realm, stable_id=self.stable_id).exists())
        self.assertEqual(PersonalRecoveryCodeSet.objects.get().code_digests, original_digests)

        result = self.post(client, revoke, form).json()
        self.assertTrue(result['success'], result)
        self.assertFalse(TotpEnrollment.objects.exists())
        status = client.get(status_url).json()['data']
        self.assertFalse(status['enrolled'])
        self.assertFalse(status['recovery_code_available'])
        self.assertEqual(len(PersonalRecoveryCodeSet.objects.get().code_digests), CODE_COUNT - 1)

        self.enroll(client, grant)
        replay = self.post(client, revoke, form).json()
        self.assertEqual(replay['error_code'], 'TOTP_RECOVERY_CODE_INVALID')
        self.assertTrue(TotpEnrollment.objects.filter(realm=self.realm, stable_id=self.stable_id).exists())

    def test_personal_code_revocation_respects_the_directory_recovery_policy(self):
        client, grant = self.browser()
        codes = self.generate(client, grant)
        self.enroll(client, grant)
        self.recovery['reset'] = ['totp']
        self.assertFalse(client.get(reverse('factor_totp_status')).json()['data']['recovery_code_available'])
        result = self.post(client, reverse('factor_totp_revoke'), {
            **grant, 'password': self.password, 'recovery_code': codes[0],
        }).json()
        self.assertEqual(result['error_code'], 'TOTP_RECOVERY_CODE_INVALID')
        self.assertTrue(TotpEnrollment.objects.filter(realm=self.realm, stable_id=self.stable_id).exists())
        self.assertEqual(len(PersonalRecoveryCodeSet.objects.get().code_digests), CODE_COUNT)

    def test_totp_status_reports_pending_only_for_its_own_authorization(self):
        client, grant = self.browser()
        other_browser, _ = self.browser()
        started = self.post(client, reverse('factor_totp_start'), {**grant, 'password': self.password}).json()
        self.assertTrue(started['success'], started)
        response = client.get(reverse('factor_totp_status'))
        status = response.json()['data']
        self.assertTrue(status['enrollment_pending'])
        self.assertGreater(status['enrollment_remaining_seconds'], 0)
        self.assertNotContains(response, started['data']['secret'])
        other_status = other_browser.get(reverse('factor_totp_status')).json()['data']
        self.assertFalse(other_status['enrollment_pending'])
        self.assertEqual(other_status['enrollment_remaining_seconds'], 0)

    def test_recovery_grant_cannot_manage_factors_or_codes(self):
        client, grant = self.browser(provider='recovery')
        self.assertEqual(client.get(self.url).status_code, 403)
        form = {**grant, 'password': self.password}
        self.assertEqual(self.post(client, self.url, form).status_code, 403)
        for route in ('factor_totp_start', 'factor_totp_confirm', 'factor_totp_revoke'):
            self.assertEqual(self.post(client, reverse(route), form).json()['error_code'], 'AUTH_EXPIRED')
        self.assertFalse(PersonalRecoveryCodeSet.objects.exists())
        self.directory.authenticate.assert_not_called()

    def test_independent_recovery_consumes_a_code_and_grants_only_the_requested_operation(self):
        client, grant = self.browser()
        codes = self.generate(client, grant)
        recovery = Client(enforce_csrf_checks=True)
        landing = recovery.get(reverse('recover'))
        started = self.post(recovery, landing.context['recover_url'], {'username': self.username, 'group': '1'})
        self.assertRedirects(started, reverse('verify'), fetch_redirect_response=False)
        challenge = recovery.get(started.url)
        verified = self.post(recovery, started.url, {'step': challenge.context['step'], 'response': codes[0]})
        self.assertRedirects(verified, reverse('resetPassword'), fetch_redirect_response=False)

        grant = recovery.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        self.assertEqual(grant['provider'], 'recovery')
        self.assertEqual(grant['operation'], 'reset')
        self.assertEqual(grant['methods'], ['recovery_code'])
        self.assertEqual(recovery.get(self.url).status_code, 403)
        self.assertEqual(len(PersonalRecoveryCodeSet.objects.get().code_digests), CODE_COUNT - 1)
        with use_realm(self.realm):
            self.assertFalse(verify_personal_code(self.realm, self.stable_id, codes[0]))

        fields = {'username': grant['username'], 'code': grant['code']}
        opposite = self.post(recovery, reverse('api_unlock_account'), fields).json()
        self.assertEqual(opposite['error_code'], 'UNAUTHORIZED')
        self.directory.unlock_account.assert_not_called()
        self.directory.reset_password.assert_not_called()

    def test_codes_are_rate_limited(self):
        self.recovery['reset'] = ['recovery_code']
        client, grant = self.browser()
        codes = self.generate(client, grant)
        with use_realm(self.realm):
            for _ in range(5):
                self.assertFalse(verify_personal_code(self.realm, self.stable_id, 'invalid'))
            self.assertFalse(verify_personal_code(self.realm, self.stable_id, codes[0]))
        self.assertEqual(len(PersonalRecoveryCodeSet.objects.get().code_digests), CODE_COUNT)

    def test_independent_totp_reuses_enrollment_without_adding_oauth_mfa(self):
        self.recovery['unlock'] = ['recovery_code']
        client, grant = self.browser()
        self.assertEqual(factors.required_factors(), [])
        status = client.get(reverse('factor_totp_status')).json()
        self.assertTrue(status['data']['enabled'])
        started = self.post(client, reverse('factor_totp_start'), {**grant, 'password': self.password}).json()
        self.assertTrue(started['success'], started)
        totp = pyotp.TOTP(started['data']['secret'])
        step = int(time() // totp.interval) * totp.interval
        with patch('apps.password_manager.factors.time', return_value=step):
            confirmed = self.post(client, reverse('factor_totp_confirm'), {**grant, 'totp_code': totp.at(step)}).json()
        self.assertTrue(confirmed['success'], confirmed)

        step += totp.interval
        code = totp.at(step)
        with use_realm(self.realm), patch('apps.password_manager.factors.time', return_value=step):
            self.assertTrue(factors.verify_recovery_totp(self.realm, self.stable_id, code))
            self.assertFalse(factors.verify_recovery_totp(self.realm, self.stable_id, code))

        self.totp_config['enabled'] = True
        oauth, grant = self.browser(provider='wework')
        with patch('apps.password_manager.factors.time', return_value=step):
            result = self.post(oauth, reverse('factor_totp_verify'), {**grant, 'totp_code': code}).json()
        self.assertEqual(result['error_code'], 'TOTP_CODE_REUSED')
