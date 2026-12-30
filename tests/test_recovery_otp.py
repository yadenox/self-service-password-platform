import json
import re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import UUID

from django.contrib.sessions.backends.cache import SessionStore
from django.core import mail
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.utils.crypto import constant_time_compare

from apps.password_manager import recovery_otp
from utils.config import get_config
from utils.config.realms import use_realm
from utils.ldap.ad_adapter import ADAdapter
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.factory import LDAPFactory
from utils.sms import SMSFactory


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class RecoveryOTPTests(SimpleTestCase):
    address = 'employee@example.invalid'
    mobile = '13800138000'
    identity = {
        'realm': 'employees',
        'username': 'employee',
        'stable_id': '00000000-0000-4000-8000-000000000000',
        'dn': 'cn=employee,ou=staff,dc=example,dc=invalid',
    }

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.factory = RequestFactory()
        self.request = self.new_request()
        config = get_config()
        self.recovery = {
            'reset': ['email', 'sms'],
            'unlock': ['email'],
            'directory': {'email_attribute': 'mail', 'sms_attribute': 'mobile'},
        }
        self.sms = {**config.get_dict('sms'), 'provider': 'aliyun', 'enabled': False}
        self.enterContext(patch.object(config, '_config', {
            **config.to_dict(),
            'mfa': {'email': {'enabled': False}},
            'sms': self.sms,
            'recovery': self.recovery,
            'realms': {'employees': {}, 'other': {}},
        }))
        self.enterContext(use_realm('employees'))

        self.adapter = MagicMock()
        self.adapter.__enter__.return_value = self.adapter
        self.adapter.resolve_identity.return_value = self.identity.copy()
        self.adapter.get_unique_recovery_contact.side_effect = lambda _, attr, normalize, **options: normalize(
            self.address if attr == 'mail' else '+86 138-0013-8000',
        )[0]
        self.enterContext(patch.object(LDAPFactory, 'create_adapter', return_value=self.adapter))
        self.provider = MagicMock(provider_type='aliyun')
        self.provider.send_verification_code.return_value = (True, 'accepted')
        self.get_provider = self.enterContext(patch.object(
            SMSFactory, 'get_current_provider', return_value=self.provider,
        ))
        self.context = {
            'method': 'email',
            'identity': self.identity,
            'challenge_id': 'server-challenge',
            'operation': 'reset',
            'expires_at': time() + 600,
        }

    def new_request(self):
        request = self.factory.post('/', {'email': 'changed@example.invalid', 'mobile': '13900139000'})
        request.session = SessionStore()
        request.session.create()
        return request

    def begin(self, **overrides):
        return recovery_otp.begin_recovery_otp(self.request, **{**self.context, **overrides})

    def verify(self, otp, *, request=None, **overrides):
        return recovery_otp.verify_recovery_otp(
            self.request if request is None else request,
            response=otp,
            **{**self.context, **overrides},
        )

    def email_code(self):
        return re.search(r'\b[0-9]{6}\b', mail.outbox[-1].body).group()

    def test_email_and_sms_use_directory_addresses_without_enabling_mfa(self):
        with patch('utils.sms.code_manager.cache.set', wraps=cache.set) as stored:
            self.assertTrue(self.begin())
        self.assertEqual(mail.outbox[-1].to, [self.address])
        code = self.email_code()
        saved_records = [call.args[1] for call in stored.call_args_list if isinstance(call.args[1], dict)]
        self.assertEqual(len(saved_records), 1)
        record = saved_records[0]
        self.assertRegex(record['digest'], r'^[a-f0-9]{64}$')
        self.assertRegex(record['recipient'], r'^[a-f0-9]{64}$')
        self.assertNotIn(self.address, json.dumps(record))
        self.assertTrue(self.verify(code))
        self.assertFalse(self.verify(code))

        self.assertTrue(self.begin(method='sms'))
        sent = self.provider.send_verification_code.call_args.kwargs
        self.assertEqual(sent['mobile'], self.mobile)
        self.assertRegex(sent['code'], r'^[0-9]{6}$')
        self.assertTrue(self.verify(sent['code'], method='sms'))

    def test_unknown_targets_ambiguous_directory_and_mock_sms_do_not_send(self):
        self.assertFalse(self.begin(identity=None))
        self.assertFalse(self.begin(method='sms', operation='unlock'))
        self.assertFalse(self.begin(expires_at=time() - 1))
        with patch.dict(self.sms, {'provider': 'mock'}):
            self.assertFalse(self.begin(method='sms'))
        self.get_provider.assert_not_called()
        self.adapter.get_unique_recovery_contact.side_effect = LDAPException(LDAPErrorCode.SEARCH_FAILED)
        self.assertFalse(self.begin())
        self.assertFalse(getattr(mail, 'outbox', []))
        self.provider.send_verification_code.assert_not_called()

    def test_otp_is_bound_to_realm_browser_challenge_operation_and_stable_id(self):
        self.assertTrue(self.begin())
        code = self.email_code()
        self.assertFalse(self.verify(code, request=self.new_request()))
        self.assertFalse(self.verify(code, challenge_id='another-challenge'))
        self.assertFalse(self.verify(code, operation='unlock'))
        self.assertFalse(self.verify(code, identity={**self.identity, 'stable_id': 'replacement'}))
        with use_realm('other'):
            self.assertFalse(self.verify(code))
        self.assertTrue(self.verify(code))

    def test_update_of_directory_contact_invalidates_previous_code(self):
        self.assertTrue(self.begin())
        code = self.email_code()
        self.address = 'changed@example.invalid'
        self.assertFalse(self.verify(code))
        self.address = 'employee@example.invalid'
        self.assertFalse(self.verify(code))

    def test_personal_contact_is_used_only_as_fallback_and_rechecked(self):
        personal = 'verified-personal@example.invalid'
        with (
            patch.dict(self.recovery, {'allow_personal_contacts': True}),
            patch('apps.password_manager.contacts.personal_recovery_contact', return_value=personal) as contact,
        ):
            self.assertTrue(self.begin())
            self.assertEqual(mail.outbox[-1].to, [self.address])
            contact.assert_not_called()
            self.adapter.get_unique_recovery_contact.side_effect = LDAPException(LDAPErrorCode.SEARCH_FAILED)
            self.assertFalse(self.begin(challenge_id='ambiguous-directory'))
            contact.assert_not_called()

            self.adapter.get_unique_recovery_contact.side_effect = None
            self.adapter.get_unique_recovery_contact.return_value = None
            self.assertTrue(self.begin(challenge_id='personal-only'))
            self.assertEqual(mail.outbox[-1].to, [personal])
            contact.assert_called_once_with('employees', self.identity['stable_id'], 'email')

            code = self.email_code()
            contact.return_value = 'replacement-personal@example.invalid'
            self.assertFalse(self.verify(code, challenge_id='personal-only'))
            self.assertEqual(contact.call_count, 2)

    def test_replacement_directory_object_and_console_delivery_do_not_send(self):
        self.adapter.resolve_identity.return_value = {**self.identity, 'stable_id': 'different-object'}
        self.assertFalse(self.begin())
        self.adapter.get_unique_recovery_contact.assert_not_called()
        self.adapter.resolve_identity.return_value = self.identity
        with (
            self.settings(EMAIL_BACKEND='django.core.mail.backends.console.EmailBackend'),
            patch('apps.password_manager.recovery_otp.send_mail') as deliver,
        ):
            self.assertFalse(self.begin())
        deliver.assert_not_called()

    def test_failed_attempts_time_limit_and_send_cooldown(self):
        self.assertTrue(self.begin())
        code = self.email_code()
        self.assertFalse(self.begin(challenge_id='another-challenge'))
        self.assertEqual(len(mail.outbox), 1)
        invalid = '0' * 6 if code[0] != '0' else '1' * 6
        for _ in range(5):
            self.assertFalse(self.verify(invalid))
        self.assertFalse(self.verify(code))

        cache.clear()
        self.request = self.new_request()
        self.assertTrue(self.begin())
        code = self.email_code()
        with patch('utils.sms.code_manager.time', SimpleNamespace(time=lambda: time() + 301)):
            self.assertFalse(self.verify(code))
        self.assertFalse(self.verify(code, expires_at=time() - 1))

    def test_failed_transport_does_not_activate_code_or_release_cooldown(self):
        self.provider.send_verification_code.return_value = (False, 'provider returned private information')
        self.assertFalse(self.begin(method='sms'))
        otp = self.provider.send_verification_code.call_args.kwargs['code']
        self.assertFalse(self.verify(otp, method='sms'))
        self.assertFalse(self.begin(method='sms', challenge_id='another-challenge'))
        self.provider.send_verification_code.assert_called_once()

    def test_concurrent_verification_consumes_code_once(self):
        self.assertTrue(self.begin())
        code = self.email_code()
        barrier = Barrier(2, timeout=5)

        def compare(actual, supplied):
            barrier.wait()
            return constant_time_compare(actual, supplied)

        def verify(_):
            with use_realm('employees'):
                return self.verify(code)

        with patch('utils.sms.code_manager.constant_time_compare', side_effect=compare):
            with ThreadPoolExecutor(max_workers=2) as workers:
                results = list(workers.map(verify, range(2)))
        self.assertEqual(results.count(True), 1)


class DirectoryRecoveryContactTests(SimpleTestCase):
    def setUp(self):
        self.adapter = ADAdapter.__new__(ADAdapter)
        self.adapter._endpoint_index = 0
        self.adapter._read_only = False
        self.adapter.ldap_type = 'ad'
        self.adapter.stable_id_attr = 'objectGUID'
        self.adapter.base_dn = 'ou=staff,dc=example,dc=invalid'
        self.identity = RecoveryOTPTests.identity.copy()
        self.adapter._identity = self.identity
        self.entry = SimpleNamespace(
            entry_dn=self.identity['dn'],
            entry_attributes_as_dict={'mail': ['employee*alias@example.invalid'], 'mobile': ['+86 138-0013-8000']},
            entry_raw_attributes={'objectGUID': [UUID(self.identity['stable_id']).bytes_le]},
        )
        self.enterContext(patch.object(self.adapter, '_target', return_value=(self.entry, self.identity, {})))
        self.search = self.enterContext(patch.object(self.adapter, '_search_entries', return_value=[self.entry]))

    def test_directory_search_escapes_mail_value_and_bounds_scope(self):
        result = self.adapter.get_unique_recovery_contact('employee', 'mail', recovery_otp._directory_email)
        self.assertEqual(result, 'employee*alias@example.invalid')
        base_dn, search_filter, attributes = self.search.call_args.args
        self.assertEqual(base_dn, self.adapter.base_dn)
        self.assertEqual(search_filter, r'(|(mail=employee\2aalias@example.invalid))')
        self.assertEqual(attributes, ['objectGUID'])
        self.assertEqual(self.search.call_args.kwargs, {'size_limit': 2})

    def test_duplicate_phone_or_changed_directory_identity_is_rejected(self):
        for matches in (
            [self.entry, self.entry],
            [SimpleNamespace(entry_dn='cn=other,' + self.adapter.base_dn,
                             entry_raw_attributes=self.entry.entry_raw_attributes)],
        ):
            self.search.return_value = matches
            with self.assertRaises(LDAPException):
                self.adapter.get_unique_recovery_contact('employee', 'mobile', recovery_otp._directory_mobile, phone=True)
        self.assertEqual(self.search.call_args.args[1], '(mobile=*1*3*8*0*0*1*3*8*0*0*0*)')

    def test_missing_or_multiple_values_and_invalid_attribute(self):
        self.entry.entry_attributes_as_dict['mail'] = []
        self.assertIsNone(self.adapter.get_unique_recovery_contact('employee', 'mail', recovery_otp._directory_email))
        self.entry.entry_attributes_as_dict['mail'] = ['employee@example.invalid', 'second@example.invalid']
        with self.assertRaises(LDAPException):
            self.adapter.get_unique_recovery_contact('employee', 'mail', recovery_otp._directory_email)
        with self.assertRaises(LDAPException):
            self.adapter.get_unique_recovery_contact('employee', 'mail)(cn=*', recovery_otp._directory_email)
        self.search.assert_not_called()
