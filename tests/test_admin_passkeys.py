import json
from datetime import timedelta
from unittest.mock import patch

import pyotp
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from webauthn.helpers import bytes_to_base64url

from apps.control import mfa
from apps.control.admin_passkey_models import AdminPasskeyChallenge, AdminPasskeyCredential
from apps.control.audit_models import AuditEvent
from apps.control.mfa_models import ConsoleMFA
from apps.control.passkey_models import PasskeyCredential
from apps.control.permissions import SESSION_COOKIE, bootstrap_roles, grant_role

from tests.test_passkeys import Authenticator, ORIGIN, RP_ID


@override_settings(
    CONTROL_ENABLED=True, CONSOLE_MFA_REQUIRED=True, PUBLIC_ORIGIN=ORIGIN, ALLOWED_HOSTS=[RP_ID],
    SESSION_COOKIE_SECURE=True, PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
)
class AdminPasskeyTests(TestCase):
    password = 'offline-console-passkey-fixture'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        bootstrap_roles()
        self.user = self.admin('first-admin')
        self.other = self.admin('second-admin')
        self.totp = pyotp.TOTP('JBSWY3DPEHPK3PXP')
        self.enroll_totp(self.user)
        self.enroll_totp(self.other)
        self.authenticator = Authenticator()
        self.now = 1_820_000_000
        self.enterContext(patch.object(mfa, '_now', lambda: self.now))

    def admin(self, username):
        user = get_user_model().objects.create_user(username, password=self.password)
        grant_role(user, 'system')
        return user

    def enroll_totp(self, user):
        mfa_state = ConsoleMFA.objects.create(user=user)
        mfa_state.encrypted_secret = mfa._cipher(mfa_state).encrypt(self.totp.secret.encode()).decode()
        mfa_state.save(update_fields=['encrypted_secret'])

    def browser(self):
        client = Client(enforce_csrf_checks=True, HTTP_HOST=f'{RP_ID}:8443')
        self.assertEqual(client.get(reverse('console_login'), secure=True).status_code, 200)
        return client

    def post(self, client, name, *, route=None, **fields):
        return client.post(reverse(name, kwargs=route), {
            'csrfmiddlewaretoken': client.cookies['csrftoken'].value, **fields,
        }, secure=True, HTTP_ORIGIN=ORIGIN)

    def password_step(self, user):
        client = self.browser()
        response = self.post(client, 'console_login', username=user.get_username(), password=self.password)
        self.assertEqual(response.status_code, 302, response.content)
        self.assertNotEqual(response['Location'], reverse('console_home'))
        self.assertIn(SESSION_COOKIE, client.cookies)
        self.assertEqual(client.get(reverse('console_home'), secure=True)['Location'], reverse('console_login'))
        return client, response['Location']

    def next_code(self):
        self.now += 30
        return self.totp.at(self.now)

    def sign_in_with_totp(self, user):
        client, verify_path = self.password_step(user)
        response = client.post(verify_path, {
            'csrfmiddlewaretoken': client.cookies['csrftoken'].value, 'code': self.next_code(),
        }, secure=True, HTTP_ORIGIN=ORIGIN)
        self.assertRedirects(response, reverse('console_home'))
        return client

    def start_registration(self, client):
        response = self.post(client, 'console_admin_passkey_register_begin', code=self.next_code())
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('no-store', response['Cache-Control'])
        return response.json()['data']

    def register(self, client=None):
        client = client or self.sign_in_with_totp(self.user)
        pending = self.start_registration(client)
        response = self.post(client, 'console_admin_passkey_register_finish', challenge_id=pending['challenge_id'],
                             response=json.dumps(self.authenticator.attestation(pending['public_key'])))
        self.assertEqual(response.status_code, 200, response.content)
        return AdminPasskeyCredential.objects.get(user=self.user)

    def start_passkey_login(self, client):
        response = self.post(client, 'console_admin_passkey_login_begin')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['data']

    def finish_passkey_login(self, client, pending, **attributes):
        proof = self.authenticator.assertion(pending['public_key'], None, **attributes)
        return self.post(client, 'console_admin_passkey_login_finish', challenge_id=pending['challenge_id'],
                         response=json.dumps(proof))

    def test_password_and_passkey_sign_in_with_a_real_assertion(self):
        record = self.register()
        client, verify_path = self.password_step(self.user)
        self.assertContains(client.get(verify_path, secure=True), reverse('console_admin_passkey_login_begin'))
        self.assertEqual(client.post(reverse('console_admin_passkey_login_begin'), secure=True).status_code, 403)
        pending_cookie = client.cookies[SESSION_COOKIE].value
        pending = self.start_passkey_login(client)
        options = pending['public_key']
        self.assertEqual(options['userVerification'], 'required')
        self.assertEqual(options['allowCredentials'], [
            {'id': bytes_to_base64url(bytes(record.credential_id)), 'type': 'public-key'},
        ])
        signed_in = self.finish_passkey_login(client, pending)
        self.assertEqual(signed_in.status_code, 200, signed_in.content)
        self.assertEqual(signed_in.json()['data']['redirect'], reverse('console_home'))
        self.assertNotEqual(client.cookies[SESSION_COOKIE].value, pending_cookie)
        self.assertEqual(client.get(reverse('console_home'), secure=True).status_code, 200)
        self.assertContains(client.get(reverse('console_mfa_security'), secure=True), reverse('console_admin_passkeys'))
        record.refresh_from_db()
        self.assertEqual(record.sign_count, 1)
        self.assertIsNotNone(record.last_used_at)
        self.assertFalse(AdminPasskeyChallenge.objects.exists())
        self.assertTrue(AuditEvent.objects.filter(kind='admin', data__operation='console_passkey_login',
                                                  data__status='success').exists())

        replay = self.browser()
        replay.cookies[SESSION_COOKIE] = pending_cookie
        self.assertEqual(self.finish_passkey_login(replay, pending).status_code, 403)

    def test_register_requires_totp_and_is_bound_to_the_browser(self):
        client = self.sign_in_with_totp(self.user)
        replayed_totp = self.totp.at(self.now)
        denied = self.post(client, 'console_admin_passkey_register_begin', code=replayed_totp)
        self.assertEqual(denied.json()['error_code'], 'PASSKEY_TOTP_INVALID')
        self.assertFalse(AdminPasskeyChallenge.objects.exists())

        other_browser = self.sign_in_with_totp(self.user)
        pending = self.start_registration(client)
        proof = json.dumps(self.authenticator.attestation(pending['public_key']))
        args = {'challenge_id': pending['challenge_id'], 'response': proof}
        self.assertEqual(self.post(other_browser, 'console_admin_passkey_register_finish', **args).json()['error_code'],
                         'PASSKEY_CHALLENGE_INVALID')
        self.assertEqual(self.post(client, 'console_admin_passkey_register_finish', **args).status_code, 200)
        self.assertEqual(self.post(client, 'console_admin_passkey_register_finish', **args).json()['error_code'],
                         'PASSKEY_CHALLENGE_INVALID')

    def test_signed_assertions_require_user_verification_origin_and_pending_browser(self):
        self.register()
        client, _ = self.password_step(self.user)
        other_browser, _ = self.password_step(self.user)
        pending = self.start_passkey_login(client)
        self.assertEqual(self.finish_passkey_login(other_browser, pending).json()['error_code'],
                         'PASSKEY_CHALLENGE_INVALID')
        for attributes in ({'user_verified': False}, {'origin': 'https://other.example.test'}, {'cross_origin': True}):
            with self.subTest(**attributes):
                pending = self.start_passkey_login(client)
                self.assertEqual(self.finish_passkey_login(client, pending, **attributes).json()['error_code'],
                                 'PASSKEY_LOGIN_FAILED')
                self.assertEqual(self.finish_passkey_login(client, pending).json()['error_code'],
                                 'PASSKEY_CHALLENGE_INVALID')
        self.assertEqual(AdminPasskeyCredential.objects.get().sign_count, 0)

    def test_employee_credentials_and_employee_session_are_ignored(self):
        client = self.browser()
        client.force_login(self.user)
        denied = self.post(client, 'console_admin_passkey_login_begin')
        self.assertEqual(denied.json()['error_code'], 'PASSKEY_LOGIN_REQUIRED')
        PasskeyCredential.objects.create(
            realm='default', stable_id=str(self.user.pk), rp_id=RP_ID, credential_id=self.authenticator.identifier,
            public_key=b'offline-employee-key', user_handle=b'e' * 32,
        )
        client, _ = self.password_step(self.user)
        self.assertEqual(self.post(client, 'console_admin_passkey_login_begin').json()['error_code'],
                         'PASSKEY_NOT_FOUND')
        self.assertFalse(AdminPasskeyChallenge.objects.exists())

    def test_password_validation_alone_cannot_enroll_or_use_passkeys(self):
        user = self.admin('unenrolled-admin')
        client, _ = self.password_step(user)
        denied = self.post(client, 'console_admin_passkey_login_begin')
        self.assertEqual(denied.json()['error_code'], 'PASSKEY_TOTP_REQUIRED')
        denied = self.post(client, 'console_admin_passkey_register_begin', code=self.next_code())
        self.assertEqual(denied['Location'], reverse('console_login'))
        self.assertFalse(AdminPasskeyChallenge.objects.exists())

    def test_remove_requires_owner_and_disables_new_assertions(self):
        client = self.sign_in_with_totp(self.user)
        record = self.register(client)
        other = self.sign_in_with_totp(self.other)
        route = {'credential_id': record.pk}
        remove_url = reverse('console_admin_passkey_remove', kwargs=route)
        self.assertContains(client.get(reverse('console_admin_passkeys'), secure=True), remove_url)
        self.assertNotContains(other.get(reverse('console_admin_passkeys'), secure=True), remove_url)
        self.assertEqual(self.post(other, 'console_admin_passkey_remove', route=route, code=self.next_code()).status_code,
                         404)
        pending_browser, _ = self.password_step(self.user)
        pending = self.start_passkey_login(pending_browser)
        self.assertEqual(self.post(client, 'console_admin_passkey_remove', route=route, code=self.next_code()).status_code,
                         200)
        self.assertEqual(self.finish_passkey_login(pending_browser, pending).json()['error_code'], 'PASSKEY_LOGIN_FAILED')
        self.assertFalse(AdminPasskeyCredential.objects.exists())

    def test_pending_challenge_expires_and_sessions_can_be_revoked_without_resetting_credentials(self):
        record = self.register()
        client, _ = self.password_step(self.user)
        pending = self.start_passkey_login(client)
        AdminPasskeyChallenge.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.finish_passkey_login(client, pending).json()['error_code'], 'PASSKEY_CHALLENGE_INVALID')

        pending = self.start_passkey_login(client)
        mfa.revoke_console_sessions(self.user)
        self.assertEqual(self.finish_passkey_login(client, pending).json()['error_code'], 'PASSKEY_LOGIN_REQUIRED')
        client, _ = self.password_step(self.user)
        self.assertEqual(self.finish_passkey_login(client, self.start_passkey_login(client)).status_code, 200)
        self.assertTrue(AdminPasskeyCredential.objects.filter(pk=record.pk).exists())

        mfa.issue_console_activation(self.user, reset=True)
        self.assertFalse(AdminPasskeyCredential.objects.filter(pk=record.pk).exists())

    @override_settings(PUBLIC_ORIGIN='http://passwords.example.test')
    def test_passkey_rejects_an_insecure_public_origin(self):
        client, _ = self.password_step(self.user)
        self.assertEqual(self.post(client, 'console_admin_passkey_login_begin').status_code, 404)
