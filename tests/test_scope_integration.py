import re
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from io import StringIO
from unittest.mock import Mock, patch
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4

from cryptography.fernet import Fernet
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.core.cache.backends.locmem import LocMemCache
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from ldap3 import Connection, MOCK_SYNC, OFFLINE_AD_2012_R2, Server

from apps.control.approval_models import ApprovalRequest
from apps.control.contact_models import PersonalRecoveryContact
from apps.control.factor_models import TotpEnrollment
from apps.control.passkey_models import PasskeyCredential
from apps.password_manager import contacts, views
from apps.password_manager.notifications import notify_operation
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.ldap.ad_adapter import ADAdapter
from utils.sms import SMSFactory


BASE = 'dc=example,dc=invalid'
NORTH = f'ou=North,{BASE}'
SOUTH = f'ou=South,{BASE}'
ARCHIVE = f'ou=Archive,{NORTH}'
OUTSIDE = f'ou=Outside,{BASE}'
GROUP = f'cn=Employees,ou=Groups,{BASE}'
NOW = datetime(2027, 1, 2, 12, tzinfo=timezone.utc)


@override_settings(CONTROL_ENABLED=True)
class ScopeWorkflowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = deepcopy(get_config().to_dict())
        self.config['ldap'].update(type='ad', base_dn=BASE, scope={
            'allowed_ous': [NORTH, SOUTH], 'excluded_ous': [ARCHIVE], 'allowed_groups': [GROUP],
        })
        self.config['auth'].update(providers=['wework'], directory_login=False)
        self.config['sms']['enabled'] = False
        self.config['recovery'] = {}
        self.enterContext(patch.object(get_config(), '_config', self.config))

        server = Server('directory.invalid', get_info=OFFLINE_AD_2012_R2)
        self.connection = Connection(server, client_strategy=MOCK_SYNC)
        self.connection.strategy.add_entry(BASE, {'objectClass': ['domain']})
        for subtree in (NORTH, SOUTH, ARCHIVE, OUTSIDE):
            self.connection.strategy.add_entry(subtree, {'objectClass': ['organizationalUnit']})

        def bind(adapter):
            adapter.conn = self.connection
            adapter.server = server
            adapter._endpoint_index = 0
            adapter.search_controls = None  # The synthetic transport omits AD-only controls.
            self.assertTrue(self.connection.bind())
            return True, ''

        self.enterContext(patch.object(ADAdapter, 'connect', bind))
        self.directory_write = self.enterContext(patch.object(self.connection, 'modify'))
        self.client = Client(enforce_csrf_checks=True)

    def add_employee(self, name, subtree, *, in_group=True):
        dn = f'cn={name},{subtree}'
        identity = uuid4()
        expires_at = NOW + timedelta(days=2)
        filetime = (expires_at - datetime(1601, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1) * 10
        attributes = {
            'objectClass': ['user'], 'sAMAccountName': [name], 'objectGUID': [identity.bytes_le],
            'userAccountControl': ['512'], 'lockoutTime': ['0'], 'mail': [f'{name}@example.invalid'],
            'msDS-UserPasswordExpiryTimeComputed': [str(filetime)],
        }
        if in_group:
            attributes['memberOf'] = [GROUP]
        self.assertTrue(self.connection.strategy.add_entry(dn, attributes))
        return dn, str(identity)

    def oauth(self, name):
        response = self.client.get(reverse('auth'), {'next': 'resetPassword'})
        self.assertEqual(response.status_code, 200)
        flow = response.context['oauth_config']
        callback = urlsplit(flow['redirect_url'])
        params = [*parse_qsl(callback.query), ('code', uuid4().hex), ('state', flow['state'])]
        provider_id = f'offline-{name}'
        user = {'userid': provider_id, 'email': f'{name}@example.invalid', 'status': 1, 'mobile': '13800138000'}
        with patch.object(views.provider, 'get_user_detail', return_value=(True, provider_id, user)):
            return self.client.get(callback.path, dict(params))

    def post(self, route, data):
        token = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        return self.client.post(reverse(route), data, HTTP_X_CSRFTOKEN=token)

    def login_oauth(self, name):
        response = self.oauth(name)
        self.assertRedirects(response, reverse('resetPassword'), fetch_redirect_response=False)
        form = self.client.get(response['Location'])
        self.assertEqual(form.context['username'], name)
        return {'username': name, 'code': form.context['code']}

    def test_oauth_mapping_checks_all_allowed_branches_and_excludes_other_accounts(self):
        self.add_employee('north', NORTH)
        self.add_employee('south', SOUTH)
        self.add_employee('archived', ARCHIVE)
        self.add_employee('outside', OUTSIDE)
        self.add_employee('without-group', NORTH, in_group=False)

        for name in ('north', 'south'):
            with self.subTest(name=name):
                self.login_oauth(name)
        for name in ('archived', 'outside', 'without-group'):
            with self.subTest(name=name):
                response = self.oauth(name)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(urlsplit(response['Location']).path, reverse('messages'))
                self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, self.client.session)

    @override_settings(APPROVALS_ENABLED=True, APPROVAL_OPERATIONS=('reset',))
    def test_existing_oauth_grant_cannot_send_sms_request_approval_or_write_after_removal(self):
        dn, _ = self.add_employee('staff', SOUTH)
        credentials = self.login_oauth('staff')
        self.assertTrue(self.post('api_auth_status', credentials).json()['success'])
        self.connection.strategy.entries[dn].pop('memberOf')

        self.assertEqual(self.post('api_auth_status', credentials).json()['error_code'], 'AUTH_EXPIRED')
        self.assertEqual(
            self.post('api_approvals', {**credentials, 'operation': 'reset'}).json()['error_code'], 'AUTH_EXPIRED',
        )
        self.assertFalse(ApprovalRequest.objects.exists())
        self.config['sms']['enabled'] = True
        with patch.object(SMSFactory, 'get_current_provider') as sms:
            self.assertEqual(self.post('send_sms_code', credentials).json()['error_code'], 'AUTH_EXPIRED')
        sms.assert_not_called()
        self.config['sms']['enabled'] = False
        with self.settings(APPROVALS_ENABLED=False):
            reset = self.post('api_reset_password', {
                **credentials, 'new_password': 'Replacement!45', 'confirm_password': 'Replacement!45',
            }).json()
        self.assertEqual(reset['error_code'], 'DIRECTORY_VALIDATION_FAILED')
        self.assertFalse(reset.get('data', {}).get('authorization_consumed'))
        self.directory_write.assert_not_called()

    @override_settings(PUBLIC_ORIGIN='http://localhost')
    def test_expired_scope_prevents_continuing_totp_and_passkey_enrollment(self):
        self.client = Client(enforce_csrf_checks=True, HTTP_HOST='localhost')
        dn, _ = self.add_employee('staff', NORTH)
        self.config['recovery'] = {'reset': [['totp'], ['passkey']]}
        credentials = self.login_oauth('staff')
        self.assertTrue(self.client.get(reverse('factor_totp_status')).json()['success'])
        self.assertEqual(self.client.get(reverse('passkeys')).status_code, 200)

        self.connection.strategy.entries[dn].pop('memberOf')
        self.assertEqual(
            self.post('factor_totp_confirm', {**credentials, 'totp_code': '123456'}).json()['error_code'],
            'AUTH_EXPIRED',
        )
        self.assertEqual(
            self.post('passkey_register_finish', {'challenge_id': 'offline'}).json()['error_code'],
            'PASSKEY_AUTH_REQUIRED',
        )
        self.assertFalse(TotpEnrollment.objects.exists())
        self.assertFalse(PasskeyCredential.objects.exists())

    def test_recovery_stops_delivery_and_rechecks_scope_before_accepting_existing_email_proof(self):
        dn, _ = self.add_employee('staff', NORTH)
        self.add_employee('archived', ARCHIVE)
        self.config['recovery'] = {'reset': ['email'], 'directory': {'email_attribute': 'mail'}}
        self.client.get(reverse('recover'))
        self.assertEqual(self.post('recover', {'username': 'archived'}).status_code, 302)
        self.assertEqual(mail.outbox, [])

        self.assertEqual(self.post('recover', {'username': 'staff'}).status_code, 302)
        verify_page = self.client.get(reverse('verify'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['staff@example.invalid'])
        code = re.search(r'\d{6}', mail.outbox[0].body).group()
        self.connection.strategy.entries[dn].pop('memberOf')
        response = self.post('verify', {'step': verify_page.context['step'], 'response': code})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, self.client.session)
        self.directory_write.assert_not_called()

    def test_contact_directory_recheck_protects_existing_masked_contact(self):
        dn, stable_id = self.add_employee('staff', NORTH)
        self.config['recovery'] = {
            'reset': ['email'], 'allow_personal_contacts': True,
            'personal_contact_fernet_key': Fernet.generate_key().decode('ascii'),
        }
        self.login_oauth('staff')
        address = 'personal@example.invalid'
        PersonalRecoveryContact.objects.create(
            realm='default', stable_id=stable_id, channel='email',
            encrypted_address=contacts._protect_address('default', stable_id, 'email', address),
        )
        page = reverse('personal_recovery_contacts')
        self.assertContains(self.client.get(page), 'p***@example.invalid')
        self.connection.strategy.entries[dn].pop('memberOf')
        self.assertNotContains(self.client.get(page), 'p***@example.invalid', status_code=403)
        with patch('apps.password_manager.recovery_otp.send_otp') as delivery:
            response = self.post('personal_recovery_contacts', {
                'action': 'start', 'channel': 'email', 'operation': 'save',
                'password': 'OfflinePassword7!', 'address': 'replacement@example.invalid',
            })
        self.assertNotContains(response, 'p***@example.invalid', status_code=403)
        delivery.assert_not_called()
        self.assertEqual(contacts.personal_recovery_contact('default', stable_id, 'email'), address)

    @override_settings(
        PASSWORD_EXPIRY_REMINDER_BASE_DN=BASE, PASSWORD_EXPIRY_REMINDER_DAYS=[2],
        PASSWORD_EXPIRY_REMINDERS_ENABLED=True, PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=True,
    )
    def test_reminder_and_operation_notification_use_scoped_recipients(self):
        _, north_id = self.add_employee('north', NORTH)
        self.add_employee('south', SOUTH)
        _, archived_id = self.add_employee('archived', ARCHIVE)
        self.add_employee('outside', OUTSIDE)
        self.add_employee('without-group', SOUTH, in_group=False)

        output = StringIO()
        with patch('apps.password_manager.expiry_reminders.timezone.now', return_value=NOW):
            call_command('remind_expiry', stdout=output)
            self.assertEqual(mail.outbox, [])
            with (patch('apps.password_manager.management.commands.remind_expiry.RedisCache', LocMemCache),
                  patch('apps.password_manager.expiry_reminders.expiry_task_lock', return_value=nullcontext(Mock()))):
                call_command('remind_expiry', '--send', stdout=output)
        self.assertIn('符合条件 2', output.getvalue())
        self.assertIn('已发送 2', output.getvalue())
        self.assertNotIn(BASE, output.getvalue())
        self.assertNotIn('@example.invalid', output.getvalue())
        self.assertCountEqual(
            [message.to for message in mail.outbox], [['north@example.invalid'], ['south@example.invalid']],
        )
        self.assertFalse(notify_operation('archived', 'reset', stable_id=archived_id))
        self.assertTrue(notify_operation('north', 'reset', stable_id=north_id))
        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual(mail.outbox[-1].to, ['north@example.invalid'])
