import json
from copy import deepcopy
from time import time
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from apps.control.audit_models import AuditEvent
from apps.control.contact_models import PersonalRecoveryContact
from apps.password_manager import contacts
from apps.password_manager.response_handler import SessionManager
from utils.audit_logger import AuditPersistenceError
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.realms import current_realm


CONTACTS = 'apps.password_manager.contacts'
DELIVERY = 'apps.password_manager.recovery_otp'
ACTOR = 'staff1'
STABLE_ID = 'synthetic-entry-1'
PASSWORD = '  Test-Directory-Password  '
ADDRESS = 'new-address@example.invalid'
OLD_ADDRESS = 'old-address@example.invalid'


@override_settings(CONTROL_ENABLED=True)
class PersonalRecoveryContactTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = deepcopy(get_config().to_dict())
        self.config['recovery'] = {
            'reset': [['email'], ['sms']], 'allow_personal_contacts': True,
            'personal_contact_fernet_key': Fernet.generate_key().decode('ascii'),
            'personal_contact_sms_notice_template': 'security-notice-template',
        }
        self.enterContext(patch.object(get_config(), '_config', self.config))
        self.realm = current_realm()
        self.path = reverse('personal_recovery_contacts')
        directory = self.enterContext(patch(f'{CONTACTS}.LDAPFactory.create_adapter'))
        self.adapter = directory.return_value.__enter__.return_value
        self.adapter.resolve_identity.return_value = {'username': ACTOR, 'stable_id': STABLE_ID}
        self.adapter.authenticate.return_value = (True, 'success')
        self.send = self.enterContext(patch(f'{DELIVERY}.send_otp', return_value=True))
        self.client = self._login()

    def _login(self, *, recovery=False, csrf=False):
        client = Client(enforce_csrf_checks=csrf)
        request = RequestFactory().get(self.path)
        request.session = client.session
        if recovery:
            SessionManager.bind_recovery_identity(request, ACTOR, STABLE_ID, 'reset', ['email'])
        else:
            SessionManager.bind_oauth_identity(request, ACTOR, STABLE_ID, 'offline-oauth', {}, provider='wework')
        request.session.save()
        client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
        return client

    def _begin(self, *, channel='email', operation='save', address=ADDRESS, client=None):
        return (client or self.client).post(self.path, {
            'action': 'start', 'channel': channel, 'operation': operation, 'address': address, 'password': PASSWORD,
        })

    def _confirm(self, nonce, *, channel='email', new='', old='', client=None):
        return (client or self.client).post(self.path, {
            'action': 'confirm', 'channel': channel, 'challenge': nonce, 'new_code': new, 'old_code': old,
        })

    def _seed_contact(self, channel='email', address=OLD_ADDRESS):
        return PersonalRecoveryContact.objects.create(
            realm=self.realm, stable_id=STABLE_ID, channel=channel,
            encrypted_address=contacts._protect_address(self.realm, STABLE_ID, channel, address),
        )

    def test_requires_feature_gate_and_normal_authentication_and_csrf(self):
        self.config['recovery']['allow_personal_contacts'] = False
        self.assertEqual(self._begin().status_code, 404)
        self.config['recovery']['allow_personal_contacts'] = True
        self.assertEqual(self._begin(client=Client()).status_code, 403)
        self.assertEqual(self._begin(client=self._login(recovery=True)).status_code, 403)
        self.assertEqual(self._begin(client=self._login(csrf=True)).status_code, 403)
        self.adapter.authenticate.assert_not_called()
        self.send.assert_not_called()

    def test_bind_requires_current_ad_password_and_otp_and_only_displays_masked_address(self):
        started = self._begin()
        self.assertEqual(started.status_code, 200)
        challenge = started.context['challenge']
        self.assertFalse(challenge['old_required'])
        self.assertTrue(challenge['new_required'])
        self.adapter.authenticate.assert_called_once_with(ACTOR, PASSWORD)
        method, address, code = self.send.call_args.args
        self.assertEqual((method, address), ('email', ADDRESS))
        self.assertFalse(PersonalRecoveryContact.objects.exists())
        self.assertNotContains(started, ADDRESS)
        self.assertNotContains(started, PASSWORD)
        self.assertIn('no-store', started['Cache-Control'])

        with patch.object(contacts, 'notify_security_change') as notify:
            self.assertEqual(self._confirm(challenge['id'], new=code).status_code, 200)
            notify.assert_called_once()
            self.assertEqual(notify.call_args.args[1], 'contact_bind')
        record = PersonalRecoveryContact.objects.get()
        self.assertNotIn(ADDRESS, record.encrypted_address)
        self.assertEqual(contacts.personal_recovery_contact(self.realm, STABLE_ID, 'email'), ADDRESS)
        self.assertIsNone(contacts.personal_recovery_contact('unrelated', STABLE_ID, 'email'))
        self.assertIsNone(contacts.personal_recovery_contact(self.realm, 'other-staff', 'email'))
        self.assertEqual(self._confirm(challenge['id'], new=code).status_code, 400)
        response = self.client.get(self.path)
        self.assertContains(response, 'n***@example.invalid')
        self.assertNotContains(response, ADDRESS)

        log_events = list(AuditEvent.objects.filter(kind='recovery').values_list('data', flat=True))
        log_text = json.dumps(log_events)
        self.assertIn('contact_bind', log_text)
        self.assertNotIn(ADDRESS, log_text)
        self.assertNotIn(PASSWORD, log_text)
        self.assertNotIn(code, log_text)

    def test_limits_incorrect_current_password_before_ldap_and_delivery(self):
        self.adapter.authenticate.return_value = (False, 'private directory diagnostic')
        for _ in range(5):
            response = self._begin()
            self.assertContains(response, '无法验证企业账号', status_code=403)
            self.assertNotContains(response, 'private directory diagnostic', status_code=403)
        self.assertEqual(self._begin().status_code, 429)
        self.assertEqual(self.adapter.authenticate.call_count, 5)
        self.send.assert_not_called()

    def test_verify_binds_the_browser_grant_and_rejects_expiry(self):
        challenge = self._begin().context['challenge']['id']
        code = self.send.call_args.args[-1]
        self.assertEqual(self._confirm(challenge, new=code, client=self._login()).status_code, 400)
        with patch(f'{CONTACTS}.time', return_value=time() + 600):
            self.assertEqual(self._confirm(challenge, new=code).status_code, 400)
        self.assertFalse(PersonalRecoveryContact.objects.exists())

    def test_rejects_replaced_directory_account_at_confirmation(self):
        nonce = self._begin().context['challenge']['id']
        code = self.send.call_args.args[-1]
        self.adapter.resolve_identity.return_value['stable_id'] = 'replacement-entry'
        self.assertEqual(self._confirm(nonce, new=code).status_code, 403)
        self.assertFalse(PersonalRecoveryContact.objects.exists())

    def test_limited_otp_attempts_never_create_contact(self):
        nonce = self._begin().context['challenge']['id']
        code = self.send.call_args.args[-1]
        wrong = '000000' if code != '000000' else '111111'
        for _ in range(5):
            self.assertEqual(self._confirm(nonce, new=wrong).status_code, 400)
        self.assertEqual(self._confirm(nonce, new=code).status_code, 429)
        self.assertFalse(PersonalRecoveryContact.objects.exists())

    def test_update_requires_both_proofs_and_notifies_previous_address(self):
        self._seed_contact()
        started = self._begin()
        nonce = started.context['challenge']['id']
        previous, new = [attempt.args for attempt in self.send.call_args_list]
        self.assertEqual(previous[:2], ('email', OLD_ADDRESS))
        self.assertEqual(new[:2], ('email', ADDRESS))
        self.assertNotEqual(previous[-1], new[-1])
        self.assertEqual(self._confirm(nonce, new=new[-1], old=new[-1]).status_code, 400)
        self.assertEqual(contacts.personal_recovery_contact(self.realm, STABLE_ID, 'email'), OLD_ADDRESS)

        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self._confirm(nonce, new=new[-1], old=previous[-1]).status_code, 200)
            self.assertEqual(mail.outbox, [])
        self.assertEqual(contacts.personal_recovery_contact(self.realm, STABLE_ID, 'email'), ADDRESS)
        self.assertEqual(mail.outbox[0].to, [OLD_ADDRESS])
        self.assertNotIn(ADDRESS, mail.outbox[0].body)
        self.assertIn('已更新', mail.outbox[0].body)

    def test_delete_requires_previous_verified_number_and_uses_approved_sms_notice_template(self):
        self._seed_contact('sms', '13800138000')
        provider = Mock()
        provider.send_verification_code.return_value = (True, 'accepted')
        with patch(f'{DELIVERY}.configured_sms_provider', return_value=provider):
            started = self._begin(channel='sms', operation='delete', address='')
            self.assertEqual(started.status_code, 200)
            nonce = started.context['challenge']['id']
            method, address, code = self.send.call_args.args
            self.assertEqual((method, address), ('sms', '13800138000'))
            self.assertFalse(started.context['challenge']['new_required'])
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self._confirm(nonce, channel='sms', old=code).status_code, 200)

        self.assertFalse(PersonalRecoveryContact.objects.exists())
        provider.send_verification_code.assert_called_once_with('13800138000', '删除', template_id='security-notice-template')

    def test_binds_phone_only_after_normalization_and_verification(self):
        with patch(f'{DELIVERY}.configured_sms_provider', return_value=Mock()):
            response = self._begin(channel='sms', address='+86 138-0013-8000')
        self.assertEqual(response.status_code, 200)
        method, number, code = self.send.call_args.args
        self.assertEqual((method, number), ('sms', '13800138000'))
        self.assertIsNone(contacts.personal_recovery_contact(self.realm, STABLE_ID, 'sms'))
        self.assertEqual(self._confirm(response.context['challenge']['id'], channel='sms', new=code).status_code, 200)
        self.assertEqual(contacts.personal_recovery_contact(self.realm, STABLE_ID, 'sms'), number)

    def test_rejects_changed_contact_revision_before_saving(self):
        row = self._seed_contact()
        nonce = self._begin().context['challenge']['id']
        prior, new = [attempt.args[-1] for attempt in self.send.call_args_list]
        PersonalRecoveryContact.objects.filter(pk=row.pk).delete()
        self._seed_contact(address='changed-separately@example.invalid')
        self.assertEqual(self._confirm(nonce, old=prior, new=new).status_code, 409)
        self.assertEqual(contacts.personal_recovery_contact(self.realm, STABLE_ID, 'email'), 'changed-separately@example.invalid')
        self.assertEqual(mail.outbox, [])

    def test_rolls_back_mutation_if_persistent_audit_fails(self):
        nonce = self._begin().context['challenge']['id']
        code = self.send.call_args.args[-1]
        original = contacts._audit

        def audit(action, status, grant, channel, *, required=False):
            if required:
                raise AuditPersistenceError
            original(action, status, grant, channel)

        with patch.object(contacts, '_audit', side_effect=audit):
            self.assertEqual(self._confirm(nonce, new=code).status_code, 503)
        self.assertFalse(PersonalRecoveryContact.objects.exists())

    def test_personal_contact_configuration_requires_an_independent_key_and_sms_notice(self):
        contacts.validate_personal_contact_configuration(get_config(), control_enabled=True)
        self.config['recovery']['personal_contact_sms_notice_template'] = ''
        with self.assertRaisesMessage(ConfigurationError, 'personal_contact_sms_notice_template'):
            contacts.validate_personal_contact_configuration(get_config(), control_enabled=True)
        self.config['recovery']['personal_contact_fernet_key'] = 'invalid-key'
        with self.assertRaisesMessage(ConfigurationError, 'personal_contact_fernet_key'):
            contacts.validate_personal_contact_configuration(get_config(), control_enabled=True)
