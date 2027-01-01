from io import StringIO
from unittest.mock import patch

import pyotp
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command, CommandError
from django.db import DatabaseError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.control import mfa
from apps.control.audit_models import AuditEvent
from apps.control.mfa_models import ConsoleMFA
from apps.control.permissions import SESSION_COOKIE, bootstrap_roles, grant_role


@override_settings(CONTROL_ENABLED=True, CONSOLE_MFA_REQUIRED=True)
class ConsoleMFATests(TestCase):
    password = 'offline-admin-mfa-fixture-password'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        bootstrap_roles()
        self.user = get_user_model().objects.create_user('offline-admin-mfa', password=self.password)
        grant_role(self.user, 'system')
        self.login_url = reverse('console_login')
        self.home_url = reverse('console_home')
        self.activate_url = reverse('console_mfa_activate')
        self.challenge_url = reverse('console_mfa_challenge')
        self.security_url = reverse('console_mfa_security')
        self.now = int(timezone.now().timestamp()) // 30 * 30
        self.enterContext(patch('apps.control.mfa._now', side_effect=lambda: self.now))

    def password_step(self, *, client=None, expected=None):
        client = self.client if client is None else client
        client.get(self.login_url)
        response = client.post(self.login_url, {
            'username': self.user.username, 'password': self.password,
            'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        })
        self.assertRedirects(response, expected or self.activate_url, fetch_redirect_response=False)
        return response

    def post(self, path, *, client=None, **state):
        client = self.client if client is None else client
        return client.post(path, {**state, 'csrfmiddlewaretoken': client.cookies['csrftoken'].value})

    def enroll(self, *, client=None):
        client = self.client if client is None else client
        activation = mfa.issue_console_activation(self.user)
        pending = self.password_step(client=client).cookies[SESSION_COOKIE].value
        response = self.post(self.activate_url, client=client, action='start', activation_code=activation)
        secret = response.context['provisioning']['secret']
        self.assertContains(response, 'data:image/png;base64,')
        self.assertNotContains(response, activation)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(ConsoleMFA.objects.get(user=self.user).activation_digest, '')
        self.assertNotContains(client.get(self.activate_url), secret)
        result = self.post(self.activate_url, client=client, action='confirm', code=pyotp.TOTP(secret).at(self.now))
        self.assertEqual(result.status_code, 200)
        self.assertIn('no-store', result['Cache-Control'])
        self.assertNotEqual(pending, result.cookies[SESSION_COOKIE].value)
        self.assertEqual(client.get(self.home_url).status_code, 200)
        return secret, result.context['recovery_codes']

    def test_existing_password_only_session_is_rejected_and_activation_needs_local_code(self):
        with override_settings(CONSOLE_MFA_REQUIRED=False):
            self.password_step(expected=self.home_url)
            self.assertEqual(self.client.get(self.home_url).status_code, 200)
        self.assertRedirects(self.client.get(self.home_url), self.login_url)
        self.password_step()
        self.assertRedirects(self.client.get(self.home_url), self.login_url, fetch_redirect_response=False)
        self.assertEqual(self.post(self.activate_url, action='confirm', code='123456').status_code, 401)
        self.assertEqual(self.post(self.activate_url, action='start', activation_code='z' * 43).status_code, 401)
        self.assertFalse(mfa.console_mfa_enrolled(self.user))
        output, errors = StringIO(), StringIO()
        call_command('console_mfa', activate=self.user.username, stdout=output, stderr=errors)
        token = output.getvalue().strip()
        self.assertRegex(token, r'^[A-Za-z0-9_-]{43}$')
        self.assertNotIn(token, errors.getvalue())
        self.assertRedirects(self.client.get(self.activate_url), self.login_url, fetch_redirect_response=False)
        self.password_step()
        self.assertContains(self.post(self.activate_url, action='start', activation_code=token), 'console-mfa-secret')

    def test_activation_is_single_use_and_recovery_codes_are_shown_once(self):
        client = Client(enforce_csrf_checks=True)
        other = Client(enforce_csrf_checks=True)
        token = mfa.issue_console_activation(self.user)
        self.password_step(client=client)
        self.password_step(client=other)
        self.assertEqual(client.post(self.activate_url, {'action': 'start', 'activation_code': token}).status_code, 403)
        response = self.post(self.activate_url, client=client, action='start', activation_code=token)
        secret = response.context['provisioning']['secret']
        self.assertEqual(self.post(self.activate_url, client=other, action='start', activation_code=token).status_code, 401)
        result = self.post(self.activate_url, client=client, action='confirm', code=pyotp.TOTP(secret).at(self.now))
        self.assertContains(result, 'console-recovery-codes')
        codes = result.context['recovery_codes']
        self.assertEqual(len(set(codes)), 10)
        state = ConsoleMFA.objects.get(user=self.user)
        self.assertNotIn(secret, state.encrypted_secret)
        self.assertTrue(all(code not in state.recovery_digests for code in codes))
        page = client.get(self.security_url)
        self.assertNotContains(page, secret)
        for code in codes:
            self.assertNotContains(page, code)
        self.assertRedirects(other.get(self.activate_url), self.challenge_url)
        audit_data = str(list(AuditEvent.objects.values('data', 'target_id', 'actor_id')))
        for credential in (token, secret, *codes):
            self.assertNotIn(credential, audit_data)

    def test_activation_actions_share_a_row_and_cancel_keeps_its_own_csrf_post(self):
        client = Client(enforce_csrf_checks=True)
        self.password_step(client=client)
        page = client.get(self.activate_url)
        logout = reverse('console_logout')
        self.assertContains(page, '请输入安装向导或运维人员提供的一次性激活码。验证后，用验证器扫码绑定。')
        self.assertContains(page, '如果激活码已重新签发，请先重新登录。')
        self.assertContains(page, 'id="console-activation-form" method="post"')
        self.assertContains(page, '<button type="submit" form="console-activation-form">验证激活码</button>', html=True)
        self.assertContains(page, f'<form method="post" action="{logout}">')
        self.assertEqual(client.post(logout).status_code, 403)
        self.assertRedirects(self.post(logout, client=client), self.login_url)
        self.assertRedirects(client.get(self.activate_url), self.login_url)

    def test_challenge_actions_keep_a_separate_verification_form(self):
        self.enroll()
        client = Client()
        self.password_step(client=client, expected=self.challenge_url)
        page = client.get(self.challenge_url)
        self.assertContains(page, 'id="console-challenge-form" method="post"')
        self.assertContains(page, '<button type="submit" form="console-challenge-form">验证并登录</button>', html=True)
        self.assertContains(page, f'<form method="post" action="{reverse("console_logout")}">')

    def test_pending_expires_and_revocation_invalidates_every_session(self):
        secret, codes = self.enroll()
        first_epoch = mfa.console_mfa_epoch(self.user)
        factor_epoch = mfa.console_mfa_enrollment_id(self.user)
        other = Client()
        self.password_step(client=other, expected=self.challenge_url)
        self.now += 301
        self.assertRedirects(other.get(self.challenge_url), self.login_url)
        self.password_step(client=other, expected=self.challenge_url)
        self.assertRedirects(self.post(self.challenge_url, client=other, code=codes[0]), self.home_url)
        self.assertEqual(other.get(self.home_url).status_code, 200)
        call_command('console_mfa', revoke_sessions=self.user.username, stdout=StringIO())
        self.assertNotEqual(first_epoch, mfa.console_mfa_epoch(self.user))
        self.assertEqual(factor_epoch, mfa.console_mfa_enrollment_id(self.user))
        for client in (self.client, other):
            self.assertRedirects(client.get(self.home_url), self.login_url)
        self.password_step(expected=self.challenge_url)
        self.assertRedirects(self.post(self.challenge_url, code=pyotp.TOTP(secret).at(self.now)), self.home_url)
        output = StringIO()
        call_command('console_mfa', reset=self.user.username, stdout=output, stderr=StringIO())
        self.assertFalse(mfa.console_mfa_enrolled(self.user))
        self.assertEqual(ConsoleMFA.objects.get(user=self.user).recovery_digests, [])
        self.assertTrue(output.getvalue().strip())
        self.assertRedirects(self.client.get(self.home_url), self.login_url)

    def test_totp_and_recovery_codes_cannot_be_replayed(self):
        secret, codes = self.enroll()
        another = Client()
        self.password_step(client=another, expected=self.challenge_url)
        used_totp = pyotp.TOTP(secret).at(self.now)
        self.assertEqual(self.post(self.challenge_url, client=another, code=used_totp).status_code, 401)
        self.assertRedirects(self.post(self.challenge_url, client=another, code=codes[0]), self.home_url)
        self.post(reverse('console_logout'), client=another)
        self.password_step(client=another, expected=self.challenge_url)
        self.assertEqual(self.post(self.challenge_url, client=another, code=codes[0]).status_code, 401)

    def test_sensitive_post_needs_recent_verification_and_can_resume(self):
        secret, codes = self.enroll()
        self.now += 301
        self.assertEqual(self.client.get(self.security_url).status_code, 200)
        before = ConsoleMFA.objects.get(user=self.user).recovery_digests
        response = self.post(self.security_url, action='recovery_codes')
        self.assertContains(response, reverse('console_mfa_reauth'), status_code=403)
        self.assertContains(response, f'最近 {mfa._FRESH_AGE // 60} 分钟内完成身份验证', status_code=403)
        self.assertEqual(ConsoleMFA.objects.get(user=self.user).recovery_digests, before)
        renewed = self.post(reverse('console_mfa_reauth'), code=pyotp.TOTP(secret).at(self.now))
        self.assertContains(renewed, '身份验证已完成')
        replaced = self.post(self.security_url, action='recovery_codes')
        self.assertContains(replaced, 'console-recovery-codes')
        self.assertFalse(set(codes) & set(replaced.context['recovery_codes']))

    def test_mfa_attempts_are_limited_and_no_result_is_issued_without_audit(self):
        activation = mfa.issue_console_activation(self.user)
        self.password_step()
        with patch('apps.control.audit_models.AuditEvent.objects.create', side_effect=DatabaseError):
            response = self.post(self.activate_url, action='start', activation_code=activation)
        self.assertEqual(response.status_code, 503)
        self.assertNotContains(response, 'console-mfa-secret', status_code=503)
        self.assertTrue(ConsoleMFA.objects.get(user=self.user).activation_digest)

        for _ in range(4):
            response = self.post(self.activate_url, action='start', activation_code='z' * 43)
            self.assertEqual(response.status_code, 401)
        response = self.post(self.activate_url, action='start', activation_code=activation)
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response['Retry-After']), 0)
        self.assertFalse(mfa.console_mfa_enrolled(self.user))

    def test_cannot_reissue_activation_for_an_enrolled_admin_without_explicit_reset(self):
        self.enroll()
        with self.assertRaises(CommandError):
            call_command('console_mfa', activate=self.user.username, stdout=StringIO(), stderr=StringIO())
        self.assertTrue(mfa.console_mfa_enrolled(self.user))

    @override_settings(SSPP_MANAGED_CONFIG=True)
    def test_notifications_require_an_authenticated_system_role(self):
        url = reverse('console_notices')
        self.assertRedirects(self.client.get(url), self.login_url)
        self.user = get_user_model().objects.create_user('offline-mfa-operator', password=self.password)
        grant_role(self.user, 'operator', 'default')
        self.password_step()
        self.assertRedirects(self.client.get(url), self.login_url, fetch_redirect_response=False)
        self.enroll()
        self.assertEqual(self.client.get(url).status_code, 403)
