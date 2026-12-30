import json
import re
from copy import deepcopy
from datetime import timedelta
from io import StringIO
from time import time
from unittest.mock import MagicMock, patch

import pyotp
from cryptography.fernet import Fernet
from django.contrib.sessions.backends.cache import SessionStore
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command, CommandError
from django.db import DatabaseError
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.control.factor_models import TotpEnrollment, TotpRecoveryCode
from apps.password_manager import factors
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.realms import use_realm
from utils.ldap.factory import LDAPFactory


@override_settings(CONTROL_ENABLED=True, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class AdditionalFactorTests(TestCase):
    username = 'fixture-employee'
    stable_id = 'd7c81349-a293-4d02-be27-37cee4b9d1f3'
    realm = 'staff'
    other_realm = 'field'
    email = 'employee@example.invalid'
    password = ' Test!Password6 '

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.factory = RequestFactory()
        self.key = Fernet.generate_key()
        config = get_config()
        self.mfa = {
            'email': {'enabled': True, 'rate_limiting': {'verify_max_attempts': 2}},
            'totp': {'enabled': True, 'fernet_key': self.key.decode()},
        }
        self.enterContext(patch.object(config, '_config', {
            **config.to_dict(),
            'realms': {
                realm: {
                    'label': realm,
                    'ldap': deepcopy(config.get_dict('ldap')),
                    'providers': ['wework'],
                    'oauth_providers': deepcopy(config.get_dict('oauth_providers')),
                }
                for realm in (self.realm, self.other_realm)
            },
            'mfa': self.mfa,
        }))
        self.enterContext(use_realm(self.realm))
        self.adapter = MagicMock()
        self.adapter.__enter__.return_value = self.adapter
        self.adapter.resolve_identity.return_value = {'username': self.username, 'stable_id': self.stable_id}
        self.adapter.authenticate.side_effect = lambda _, password: (password == self.password, '')
        self.adapter.search_user.return_value = (True, {'mail': self.email})
        self.enterContext(patch.object(LDAPFactory, 'create_adapter', return_value=self.adapter))
        self.session = self.new_session()

    def new_session(self, *, username=None):
        request = self.factory.get('/')
        request.session = SessionStore()
        SessionManager.bind_oauth_identity(
            request, username or self.username, self.stable_id, 'fixture-oauth-id', {}, provider='wework',
        )
        request.session.save()
        return request.session

    def request(self, data=None, *, session=None):
        if session is None:
            session = self.session
        request = self.factory.post('/', data or {})
        request.session = session
        return request

    def call(self, view, *, session=None, **data):
        if session is None:
            session = self.session
        grant = session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        request = self.request({'username': grant['username'], 'code': grant['code'], **data}, session=session)
        response = view(request)
        self.assertIn('no-store', response['Cache-Control'])
        return json.loads(response.content)

    def send_email(self):
        response = self.call(factors.email_send, email='other@example.invalid')
        self.assertTrue(response['success'], response)
        sent = mail.outbox[-1]
        self.assertEqual(sent.to, [self.email])
        self.assertNotIn(self.email, str(response))
        return re.search(r'\b[0-9]{6}\b', sent.body).group()

    def time_step(self, delta=0):
        return int(time() // 30) * 30 + delta

    def totp(self, view, secret, at, **data):
        with patch('apps.password_manager.factors.time', return_value=at):
            return self.call(view, totp_code=pyotp.TOTP(secret).at(at), **data)

    def enroll(self):
        started = self.call(factors.totp_start, password=self.password)
        self.assertTrue(started['success'], started)
        secret = started['data']['secret']
        self.assertIn('otpauth://totp/', started['data']['provisioning_uri'])
        step = self.time_step()
        self.assertTrue(self.totp(factors.totp_confirm, secret, step)['success'])
        return secret, step

    def test_email_only_uses_bound_directory_address_and_one_grant(self):
        self.mfa['totp']['enabled'] = False
        code = self.send_email()
        anonymous = self.new_session(username='another-employee')
        wrong_grant = self.call(factors.email_verify, session=anonymous, email_code=code)
        self.assertFalse(wrong_grant['success'])
        self.assertTrue(self.call(factors.email_verify, email_code=code)['success'])
        self.assertTrue(factors.check_factors(self.request(), self.username))
        self.assertFalse(self.call(factors.email_verify, email_code=code)['success'])
        self.assertFalse(factors.check_factors(self.request(session=self.new_session()), self.username))

    def test_email_address_change_or_attempt_limit_blocks_verification(self):
        self.mfa['totp']['enabled'] = False
        code = self.send_email()
        wrong = '0' * len(code) if code[0] != '0' else '1' * len(code)
        for _ in range(2):
            self.assertEqual(self.call(factors.email_verify, email_code=wrong)['error_code'], 'EMAIL_CODE_INVALID')
        self.assertEqual(self.call(factors.email_verify, email_code=code)['error_code'], 'EMAIL_TOO_MANY_ATTEMPTS')
        self.assertFalse(factors.check_factors(self.request(), self.username))

        # A different address has an independent send quota.
        self.email = 'updated@example.invalid'
        self.adapter.search_user.return_value = (True, {'mail': self.email})
        code = self.send_email()
        self.adapter.search_user.return_value = (True, {'mail': 'updated-again@example.invalid'})
        response = self.call(factors.email_verify, email_code=code)
        self.assertEqual(response['error_code'], 'EMAIL_ADDRESS_CHANGED')
        self.assertFalse(factors.check_factors(self.request(), self.username))

    def test_totp_requires_password_encrypts_secret_and_rejects_replay(self):
        with patch.object(factors, 'notify_security_change') as notify:
            self.assertFalse(self.call(factors.totp_start, password='incorrect')['success'])
            self.assertEqual(TotpEnrollment.objects.count(), 0)
            notify.assert_not_called()
            secret, step = self.enroll()
            notify.assert_called_once()
            self.assertEqual(notify.call_args.args[1], 'authenticator_bound')
        row = TotpEnrollment.objects.get(realm=self.realm, stable_id=self.stable_id)
        self.assertNotIn(secret, row.encrypted_secret)
        self.assertEqual(json.loads(Fernet(self.key).decrypt(row.encrypted_secret.encode())), [
            self.realm, self.stable_id, secret,
        ])
        self.assertEqual(self.totp(factors.totp_verify, secret, step)['error_code'], 'TOTP_CODE_REUSED')

        step += 30
        self.assertTrue(self.totp(factors.totp_verify, secret, step)['success'])
        self.assertEqual(self.totp(factors.totp_verify, secret, step)['error_code'], 'TOTP_CODE_REUSED')
        self.assertFalse(factors.check_factors(self.request(), self.username))
        self.assertTrue(self.call(factors.email_verify, email_code=self.send_email())['success'])
        self.assertTrue(factors.check_factors(self.request(), self.username))

    def test_same_identity_in_other_realm_does_not_share_enrollment(self):
        secret, step = self.enroll()
        grant = self.session
        with use_realm(self.other_realm):
            self.assertFalse(factors.check_factors(self.request(session=grant), self.username))
            self.session = self.new_session()
            self.assertEqual(self.totp(factors.totp_verify, secret, step + 30)['error_code'], 'TOTP_NOT_ENROLLED')
            new_secret, _ = self.enroll()
            self.assertNotEqual(secret, new_secret)
        self.assertEqual(TotpEnrollment.objects.filter(stable_id=self.stable_id).count(), 2)

    def test_totp_rate_limit_stays_enabled_with_global_limiter_disabled(self):
        self.mfa['totp']['verify_max_attempts'] = 2
        security = get_config().get_dict('security')
        disabled = {'rate_limiting': {**security['rate_limiting'], 'enabled': False}}
        with patch.dict(security, disabled):
            secret, step = self.enroll()
            for _ in range(2):
                rejected = self.call(factors.totp_verify, totp_code='bad')
                self.assertEqual(rejected['error_code'], 'TOTP_CODE_INVALID')
            limited = self.totp(factors.totp_verify, secret, step + 30)
        self.assertEqual(limited['error_code'], 'TOTP_RATE_LIMITED')
        self.assertGreater(limited['data']['wait_seconds'], 0)

    def test_recovery_revokes_proofs_and_can_only_start_enrollment_once(self):
        self.mfa['email']['enabled'] = False
        secret, step = self.enroll()
        self.assertTrue(self.totp(factors.totp_verify, secret, step + 30)['success'])
        self.assertTrue(factors.check_factors(self.request(), self.username))
        with self.assertRaises(CommandError):
            call_command('recover_totp', realm=self.realm, stable_id=self.stable_id, stdout=StringIO())
        self.assertTrue(TotpEnrollment.objects.exists())

        output = StringIO()
        before = timezone.now()
        call_command('recover_totp', realm=self.realm, stable_id=self.stable_id, confirm=True, stdout=output)
        token = output.getvalue().strip()
        self.assertFalse(TotpEnrollment.objects.exists())
        self.assertFalse(factors.check_factors(self.request(), self.username))
        record = TotpRecoveryCode.objects.get(realm=self.realm, stable_id=self.stable_id)
        self.assertRegex(record.code_digest, r'\A[a-f0-9]{64}\Z')
        self.assertNotIn(token, record.code_digest)
        self.assertGreaterEqual(record.expires_at, before + timedelta(minutes=10))

        cache.clear()
        self.session = self.new_session()
        self.assertTrue(self.call(factors.totp_start, recovery_code=token)['success'])
        record.refresh_from_db()
        self.assertEqual(record.code_digest, '')
        self.session = self.new_session()
        self.assertFalse(self.call(factors.totp_start, recovery_code=token)['success'])
        with self.assertRaisesMessage(factors.FactorError, '已有未过期的恢复申请'):
            factors.issue_totp_recovery(self.realm, self.stable_id)

    def test_recovery_is_realm_bound_and_expires(self):
        token = factors.issue_totp_recovery(self.realm, self.stable_id)
        with use_realm(self.other_realm):
            other = self.new_session()
            denied = self.call(factors.totp_start, session=other, recovery_code=token)
        self.assertEqual(denied['error_code'], 'TOTP_ENROLLMENT_AUTH_FAILED')

        TotpRecoveryCode.objects.filter(realm=self.realm, stable_id=self.stable_id).update(
            expires_at=timezone.now() - timedelta(seconds=1),
        )
        self.assertEqual(self.call(factors.totp_start, recovery_code=token)['error_code'], 'TOTP_ENROLLMENT_AUTH_FAILED')
        replacement = factors.issue_totp_recovery(self.realm, self.stable_id)
        self.assertNotEqual(replacement, token)
        self.assertEqual(TotpRecoveryCode.objects.filter(realm=self.realm, stable_id=self.stable_id).count(), 1)
        self.assertTrue(self.call(factors.totp_start, recovery_code=replacement)['success'])

    def test_password_enrollment_invalidates_an_unused_recovery_code(self):
        token = factors.issue_totp_recovery(self.realm, self.stable_id)
        secret, step = self.enroll()
        record = TotpRecoveryCode.objects.get(realm=self.realm, stable_id=self.stable_id)
        self.assertEqual(record.code_digest, '')
        revoked = self.totp(factors.totp_revoke, secret, step + 30, password=self.password)
        self.assertTrue(revoked['success'], revoked)
        self.session = self.new_session()
        self.assertEqual(self.call(factors.totp_start, recovery_code=token)['error_code'], 'TOTP_ENROLLMENT_AUTH_FAILED')

    def test_recovery_issuance_rolls_back_if_binding_cannot_be_removed(self):
        self.enroll()
        with patch.object(factors, '_totp_records') as records:
            records.return_value.delete.side_effect = DatabaseError
            with self.assertRaises(DatabaseError):
                factors.issue_totp_recovery(self.realm, self.stable_id)
        self.assertFalse(TotpRecoveryCode.objects.exists())
        self.assertTrue(TotpEnrollment.objects.filter(realm=self.realm, stable_id=self.stable_id).exists())

    def test_self_service_revocation_requires_password_and_fresh_totp(self):
        self.mfa['email']['enabled'] = False
        secret, step = self.enroll()
        self.assertTrue(self.totp(factors.totp_verify, secret, step + 30)['success'])
        with patch.object(factors, 'notify_security_change') as notify:
            self.assertFalse(self.totp(factors.totp_revoke, secret, step + 30, password=self.password)['success'])
            self.assertFalse(self.totp(factors.totp_revoke, secret, step + 60, password='bad')['success'])
            self.assertTrue(TotpEnrollment.objects.exists())
            notify.assert_not_called()
            self.assertTrue(self.totp(factors.totp_revoke, secret, step + 60, password=self.password)['success'])
            notify.assert_called_once()
            self.assertEqual(notify.call_args.args[1], 'authenticator_unbound')
        self.assertFalse(TotpEnrollment.objects.exists())
        self.assertFalse(factors.check_factors(self.request(), self.username))
