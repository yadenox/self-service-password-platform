from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.control.approval_models import ApprovalRequest
from apps.control.models import ControlIdentity
from apps.control.permissions import bootstrap_roles, grant_role, revoke_role
from apps.password_manager import api
from apps.password_manager.approvals import ApprovalUnavailable, consume_approval, decide_approval
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.realms import REALM_SESSION_KEY, use_realm


@override_settings(CONTROL_ENABLED=True, APPROVALS_ENABLED=True, APPROVAL_OPERATIONS=('reset', 'unlock'))
class EmployeeApprovalTests(TestCase):
    username = 'offline-employee'
    stable_id = 'b7a489db-e69a-44c2-9ed9-e41c9fa45342'
    reviewer_stable_id = '831052d9-d17f-461b-8c7a-a65a0ed7c752'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        bootstrap_roles()
        self.reviewer = get_user_model().objects.create_user(username='approver')
        grant_role(self.reviewer, 'approver', 'default')
        ControlIdentity.objects.create(user=self.reviewer, realm='default', stable_id=self.reviewer_stable_id)

        self.adapter = MagicMock()
        self.adapter.__enter__.return_value = self.adapter
        self.adapter.resolve_identity.return_value = {
            'username': self.username, 'stable_id': self.stable_id,
            'dn': 'uid=offline-employee,dc=example,dc=invalid',
        }
        self.adapter.change_password.return_value = (True, 'changed')
        self.adapter.reset_password.return_value = (True, 'reset')
        self.adapter.unlock_account.return_value = (True, 'unlocked')
        self.adapter.is_account_locked.return_value = (True, True)
        self.create_adapter = self.enterContext(patch.object(api.LDAPFactory, 'create_adapter', return_value=self.adapter))
        self.notify = self.enterContext(patch.object(api, 'notify_operation'))

    def grant(self, client=None, *, realm='default', stable_id=None):
        client = self.client if client is None else client
        request = RequestFactory().post('/auth')
        request.session = SessionStore()
        request.session[REALM_SESSION_KEY] = realm
        with use_realm(realm):
            SessionManager.bind_oauth_identity(request, self.username, stable_id or self.stable_id, 'offline-subject', {})
            request.session.save()
            code = SessionManager.get_authorization(request)['code']
        client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
        return {'username': self.username, 'code': code}

    def submit_approval(self, credentials, operation='unlock'):
        response = self.client.post(reverse('api_approvals'), credentials | {'operation': operation}).json()
        self.assertTrue(response['success'], response)
        return response['data']['approval']

    def decide(self, approval_id, decision):
        return decide_approval(
            approval_id, decision, realm='default', reviewer=self.reviewer, reviewer_stable_id=self.reviewer_stable_id,
        )

    def test_pending_request_survives_reauthentication_and_approved_write_consumes_once(self):
        fields = self.grant()
        approval = self.submit_approval(fields, 'reset')
        self.assertEqual(approval['status'], 'pending')
        password = ' exact!Pass123 '
        submission = {'approval_id': approval['id'], 'new_password': password, 'confirm_password': password}
        pending = self.client.post(reverse('api_reset_password'), fields | submission).json()
        self.assertEqual(pending['error_code'], 'APPROVAL_REQUIRED')
        self.create_adapter.assert_not_called()

        self.assertTrue(self.decide(approval['id'], 'approve'))
        fresh_fields = self.grant()
        confirmed = self.client.get(reverse('api_approvals'), {'operation': 'reset'}).json()
        self.assertEqual(confirmed['data']['approval']['id'], approval['id'])
        self.assertEqual(confirmed['data']['approval']['status'], 'approved')
        completed = self.client.post(reverse('api_reset_password'), fresh_fields | submission).json()
        self.assertTrue(completed['success'], completed)
        self.assertTrue(completed['data']['authorization_consumed'])
        self.assertEqual(completed['data']['unlock_status'], 'approval_required')
        self.assertEqual(ApprovalRequest.objects.get().status, 'consumed')
        self.adapter.reset_password.assert_called_once_with(self.username, password)
        self.adapter.unlock_account.assert_not_called()

        repeated = self.client.post(reverse('api_reset_password'), self.grant() | submission).json()
        self.assertEqual(repeated['error_code'], 'APPROVAL_REQUIRED')
        self.adapter.reset_password.assert_called_once()

    def test_request_is_idempotent_and_collects_no_password(self):
        credentials = self.grant()
        invalid = self.client.post(reverse('api_approvals'), credentials | {
            'operation': 'unlock', 'new_password': 'private-password',
        }).json()
        self.assertEqual(invalid['error_code'], 'INVALID_PARAMS')
        self.assertNotIn('private-password', str(invalid))
        self.assertFalse(ApprovalRequest.objects.exists())
        first = self.submit_approval(credentials)
        self.assertEqual(self.submit_approval(credentials), first)
        self.assertEqual(ApprovalRequest.objects.count(), 1)
        self.create_adapter.assert_not_called()

    def test_approved_request_cannot_change_operation_or_directory_object(self):
        credentials = self.grant()
        approval = self.submit_approval(credentials)
        self.assertTrue(self.decide(approval['id'], 'approve'))
        params = {'approval_id': approval['id'], 'new_password': 'New!Pass123', 'confirm_password': 'New!Pass123'}
        different_operation = self.client.post(reverse('api_reset_password'), credentials | params).json()
        self.assertEqual(different_operation['error_code'], 'APPROVAL_REQUIRED')
        unrelated_credentials = self.grant(stable_id='recreated-employee-object')
        different_object = self.client.post(reverse('api_unlock_account'), unrelated_credentials | {
            'approval_id': approval['id'],
        }).json()
        self.assertEqual(different_object['error_code'], 'APPROVAL_REQUIRED')
        self.create_adapter.assert_not_called()

    def test_same_stable_id_in_another_realm_cannot_view_review_or_use_approval(self):
        config = get_config()
        realms = {name: {'providers': ['wework']} for name in ('default', 'other')}
        with patch.dict(config._config, {'realms': realms}):
            bootstrap_roles()
            grant_role(self.reviewer, 'approver', 'other')
            ControlIdentity.objects.create(user=self.reviewer, realm='other', stable_id=self.reviewer_stable_id)
            approval = self.submit_approval(self.grant())
            with use_realm('other'):
                self.assertFalse(decide_approval(
                    approval['id'], 'approve', realm='other', reviewer=self.reviewer,
                    reviewer_stable_id=self.reviewer_stable_id,
                ))
            self.assertTrue(self.decide(approval['id'], 'approve'))
            other_grant = self.grant(realm='other')
            receipt = self.client.get(reverse('api_approvals'), {'operation': 'unlock'}).json()
            self.assertIsNone(receipt['data']['approval'])
            denied = self.client.post(reverse('api_unlock_account'), other_grant | {'approval_id': approval['id']}).json()
            self.assertEqual(denied['error_code'], 'APPROVAL_REQUIRED')
        self.create_adapter.assert_not_called()

    @override_settings(APPROVAL_REALMS=('default',))
    def test_realm_rollout_uses_authenticated_context_for_pages_requests_and_writes(self):
        config = get_config()
        realms = {name: {'providers': ['wework']} for name in ('default', 'other')}
        password = 'New!Pass123'
        submission = {'new_password': password, 'confirm_password': password}
        with patch.dict(config._config, {'realms': realms}):
            credentials = self.grant()
            page = self.client.get(reverse('resetPassword'), {'realm': 'other'})
            self.assertTrue(page.context['approval_required'])
            spoofed = self.client.post(reverse('api_approvals'), credentials | {
                'operation': 'reset', 'realm': 'other',
            }).json()
            self.assertEqual(spoofed['error_code'], 'INVALID_PARAMS')
            self.assertFalse(ApprovalRequest.objects.exists())

            for claimed_realm in ('other', 'not-configured'):
                rejected = self.client.post(reverse('api_reset_password'), credentials | submission | {
                    'realm': claimed_realm,
                }).json()
                self.assertEqual(rejected['error_code'], 'APPROVAL_REQUIRED')
            unlock = self.client.post(reverse('api_unlock_account'), credentials | {'realm': 'other'}).json()
            self.assertEqual(unlock['error_code'], 'APPROVAL_REQUIRED')
            self.create_adapter.assert_not_called()

            approval = self.submit_approval(credentials, 'reset')
            self.assertTrue(self.decide(approval['id'], 'approve'))
            approved = self.client.post(reverse('api_reset_password'), credentials | submission | {
                'approval_id': approval['id'],
            }).json()
            self.assertTrue(approved['success'], approved)
            self.assertEqual(approved['data']['unlock_status'], 'approval_required')
            self.adapter.unlock_account.assert_not_called()

            other_credentials = self.grant(realm='other')
            page = self.client.get(reverse('resetPassword'), {'realm': 'default'})
            self.assertFalse(page.context['approval_required'])
            service = self.client.get(reverse('serviceCenter'))
            self.assertEqual(service.context['approvals'], [])
            exempt = self.client.post(reverse('api_approvals'), other_credentials | {
                'operation': 'reset',
            }).json()
            self.assertEqual(exempt['error_code'], 'APPROVAL_NOT_REQUIRED')
            completed = self.client.post(reverse('api_reset_password'), other_credentials | submission).json()
            self.assertTrue(completed['success'], completed)
            self.assertEqual(completed['data']['unlock_status'], 'unlocked')
            self.adapter.unlock_account.assert_called_once_with(self.username)

        self.assertEqual(ApprovalRequest.objects.count(), 1)

    def test_paused_realm_allows_revocation_but_no_new_approval_or_consumption(self):
        request = self.submit_approval(self.grant(), 'unlock')
        with override_settings(APPROVAL_REALMS=('other',)):
            self.assertFalse(self.decide(request['id'], 'approve'))
        self.assertTrue(self.decide(request['id'], 'approve'))
        with override_settings(APPROVAL_REALMS=('other',)):
            with self.assertRaises(PermissionDenied):
                consume_approval(
                    request['id'], realm='default', stable_id=self.stable_id, operation='unlock',
                    username=self.username,
                )
            self.assertTrue(self.decide(request['id'], 'revoke'))

    def test_removed_operation_can_be_denied_but_no_longer_approved(self):
        item = self.submit_approval(self.grant())
        with override_settings(APPROVAL_OPERATIONS=('reset',)):
            self.assertFalse(self.decide(item['id'], 'approve'))
            self.assertTrue(self.decide(item['id'], 'deny'))

    def test_unsupported_unlock_preserves_approval_and_employee_authorization(self):
        fields = self.grant()
        item = self.submit_approval(fields)
        self.assertTrue(self.decide(item['id'], 'approve'))
        ldap = get_config().get_dict('ldap')
        with patch.dict(ldap, {'type': 'openldap', 'openldap': {'account_status': {'lock_detection': []}}}):
            request = self.client.post(reverse('api_approvals'), fields | {'operation': 'unlock'}).json()
            self.assertEqual(request['error_code'], 'DIRECTORY_OPERATION_UNSUPPORTED')
            response = self.client.post(reverse('api_unlock_account'), fields | {'approval_id': item['id']}).json()
            self.assertEqual(response['error_code'], 'DIRECTORY_OPERATION_UNSUPPORTED')
            self.assertFalse(response['data'].get('authorization_consumed'))
        self.assertEqual(ApprovalRequest.objects.get().status, 'approved')
        self.create_adapter.assert_not_called()
        self.assertTrue(self.client.post(reverse('api_unlock_account'), fields | {'approval_id': item['id']}).json()['success'])

    @override_settings(APPROVAL_OPERATIONS=('unlock',))
    def test_reset_without_lock_detection_reports_unsupported_unlock_without_writing_it(self):
        fields = self.grant()
        ldap = get_config().get_dict('ldap')
        with patch.dict(ldap, {'type': 'openldap', 'openldap': {'account_status': {'lock_detection': []}}}):
            response = self.client.post(reverse('api_reset_password'), fields | {
                'new_password': 'Violet#Ridge582', 'confirm_password': 'Violet#Ridge582',
            }).json()
        self.assertTrue(response['success'], response)
        self.assertEqual(response['data']['unlock_status'], 'not_supported')
        self.adapter.reset_password.assert_called_once()
        self.adapter.unlock_account.assert_not_called()

    def test_role_revocation_and_own_identity_binding_prevent_review(self):
        approval = self.submit_approval(self.grant())
        binding = ControlIdentity.objects.get(user=self.reviewer, realm='default')
        binding.stable_id = self.stable_id
        binding.save(update_fields=['stable_id'])
        self.assertFalse(decide_approval(
            approval['id'], 'approve', realm='default', reviewer=self.reviewer, reviewer_stable_id=self.stable_id,
        ))
        binding.stable_id = self.reviewer_stable_id
        binding.save(update_fields=['stable_id'])
        with self.assertRaises(PermissionDenied):
            decide_approval(approval['id'], 'approve', realm='default', reviewer=self.reviewer, reviewer_stable_id='forged')
        revoke_role(self.reviewer, 'approver', 'default')
        with self.assertRaises(PermissionDenied):
            self.decide(approval['id'], 'approve')
        self.assertEqual(ApprovalRequest.objects.get().status, 'pending')

    def test_denial_revocation_and_expiry_block_writes(self):
        credentials = self.grant()
        for states in (('deny', 'denied'), ('approve', 'revoke', 'revoked'), ('expired',)):
            with self.subTest(status=states[-1]):
                approval = self.submit_approval(credentials)
                for decision in states[:-1]:
                    self.assertTrue(self.decide(approval['id'], decision))
                if states[-1] == 'expired':
                    ApprovalRequest.objects.filter(pk=approval['id']).update(expires_at=timezone.now() - timedelta(seconds=1))
                    self.assertFalse(self.decide(approval['id'], 'approve'))
                receipt = self.client.get(reverse('api_approvals'), {'operation': 'unlock'}).json()['data']['approval']
                self.assertEqual(receipt['status'], states[-1])
                response = self.client.post(
                    reverse('api_unlock_account'), credentials | {'approval_id': approval['id']},
                ).json()
                self.assertEqual(response['error_code'], 'APPROVAL_REQUIRED')
        self.create_adapter.assert_not_called()

    def test_revocation_at_write_boundary_cannot_be_bypassed(self):
        credentials = self.grant()
        approval = self.submit_approval(credentials)
        self.assertTrue(self.decide(approval['id'], 'approve'))

        def resolve(username):
            self.assertTrue(self.decide(approval['id'], 'revoke'))
            return self.adapter.resolve_identity.return_value

        self.adapter.resolve_identity.side_effect = resolve
        refused = self.client.post(reverse('api_unlock_account'), credentials | {'approval_id': approval['id']}).json()
        self.assertEqual(refused['error_code'], 'APPROVAL_REQUIRED')
        self.assertTrue(refused['data']['authorization_consumed'])
        self.adapter.unlock_account.assert_not_called()

    def test_approval_does_not_replace_required_factors(self):
        credentials = self.grant()
        approval = self.submit_approval(credentials)
        self.assertTrue(self.decide(approval['id'], 'approve'))
        fields = credentials | {'approval_id': approval['id']}
        with patch('apps.password_manager.factors.required_factors', return_value=['email', 'totp']):
            with patch('apps.password_manager.factors.check_factors', return_value=False):
                denied = self.client.post(reverse('api_unlock_account'), fields).json()
            self.assertEqual(denied['error_code'], 'FACTORS_NOT_VERIFIED')
            self.assertEqual(denied['data']['required_factors'], ['email', 'totp'])
            self.assertEqual(ApprovalRequest.objects.get().status, 'approved')
            self.create_adapter.assert_not_called()
            with patch('apps.password_manager.factors.check_factors', return_value=True):
                self.assertTrue(self.client.post(reverse('api_unlock_account'), fields).json()['success'])
        self.adapter.unlock_account.assert_called_once_with(self.username)

    def test_factor_expiry_at_write_boundary_keeps_approval_unconsumed(self):
        credentials = self.grant()
        approval = self.submit_approval(credentials)
        self.assertTrue(self.decide(approval['id'], 'approve'))
        fields = credentials | {'approval_id': approval['id']}
        with patch('apps.password_manager.factors.required_factors', return_value=['totp']), patch(
            'apps.password_manager.factors.check_factors', side_effect=[True, False],
        ):
            response = self.client.post(reverse('api_unlock_account'), fields).json()
        self.assertEqual(response['error_code'], 'FACTORS_NOT_VERIFIED')
        self.assertNotIn('authorization_consumed', response['data'])
        self.assertEqual(ApprovalRequest.objects.get().status, 'approved')
        self.adapter.resolve_identity.assert_called_once_with(self.username)
        self.adapter.unlock_account.assert_not_called()
        self.assertTrue(self.client.post(reverse('api_auth_status'), credentials).json()['success'])

    @override_settings(CONTROL_ENABLED=False)
    def test_enabled_approval_fails_closed_when_control_is_unavailable(self):
        fields = self.grant()
        unavailable = self.client.post(reverse('api_unlock_account'), fields).json()
        self.assertEqual(unavailable['error_code'], 'APPROVAL_UNAVAILABLE')
        self.create_adapter.assert_not_called()

    @override_settings(APPROVAL_OPERATIONS=('unlock',))
    def test_reset_without_its_own_approval_cannot_implicitly_unlock(self):
        password = 'New!Pass123'
        self.adapter.is_account_locked.return_value = (True, False)
        response = self.client.post(reverse('api_reset_password'), self.grant() | {
            'new_password': password, 'confirm_password': password,
        }).json()
        self.assertTrue(response['success'], response)
        self.assertEqual(response['data']['unlock_status'], 'not_locked')
        self.adapter.reset_password.assert_called_once()
        self.adapter.unlock_account.assert_not_called()

    def test_change_rate_limit_is_scoped_to_realm(self):
        config = get_config()
        realms = {name: {'providers': ['wework']} for name in ('default', 'other')}
        limit = {'max_attempts': 1, 'window_seconds': 60}
        rate_limiting = config.get('security.rate_limiting')
        fields = {'username': self.username, 'old_password': 'Original',
                  'new_password': 'New!Pass123', 'confirm_password': 'New!Pass123'}
        with patch.dict(config._config, {'realms': realms}), patch.dict(rate_limiting, {'user': limit, 'ip': limit}):
            for realm in ('default', 'other'):
                first = self.client.post(reverse('api_change_password'), fields | {'realm': realm}).json()
                second = self.client.post(reverse('api_change_password'), fields | {'realm': realm}).json()
                self.assertTrue(first['success'], first)
                self.assertEqual(second['error_code'], 'RATE_LIMIT_EXCEEDED')
        self.assertEqual(self.adapter.change_password.call_count, 2)


@override_settings(CONTROL_ENABLED=True, APPROVALS_ENABLED=True)
class ApprovalConcurrencyTests(TransactionTestCase):
    def test_only_one_transaction_consumes_an_approval(self):
        approval = ApprovalRequest.objects.create(
            realm='default', requester='offline-employee', stable_id='stable-employee-id', operation='unlock',
            status='approved', expires_at=timezone.now() + timedelta(seconds=300),
        )
        arrived = Barrier(2)

        def consume(_):
            arrived.wait(timeout=5)
            try:
                return consume_approval(
                    approval.id, realm=approval.realm, stable_id=approval.stable_id,
                    operation=approval.operation, username=approval.requester,
                )
            except ApprovalUnavailable:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(consume, range(2))), [False, True])
        approval.refresh_from_db()
        self.assertEqual(approval.status, 'consumed')
