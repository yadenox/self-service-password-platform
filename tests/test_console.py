from datetime import timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from redis.exceptions import RedisError

from apps.control.approval_models import ApprovalRequest
from apps.control.audit_models import AuditEvent
from apps.control.forms import ConsolePasswordChangeForm
from apps.control.lockout_models import LockoutEvent
from apps.control.models import ControlIdentity
from apps.control.permissions import SESSION_COOKIE, bootstrap_roles, grant_role, role_group_name, roles_for
from utils.audit_logger import AuditPersistenceError
from utils.config import get_config


@override_settings(CONTROL_ENABLED=True)
class ConsoleTests(TestCase):
    password = 'console-tests-only-password'
    new_password = 'A-unique-console-passphrase-2047'

    def setUp(self):
        cache.clear()
        self.enterContext(patch.dict(get_config()._config, {'realms': {
            'staff': {'label': '员工域'}, 'branch': {'label': '分支域'},
        }}))
        bootstrap_roles()
        self.user_model = get_user_model()
        self.admin = self.user_model.objects.create_user('system-user', password=self.password)
        self.reviewer = self.user_model.objects.create_user('reviewer', password=self.password)
        self.other = self.user_model.objects.create_user('other-operator', password=self.password)
        grant_role(self.admin, 'system')
        grant_role(self.reviewer, 'approver', 'staff')
        ControlIdentity.objects.create(user=self.reviewer, realm='staff', stable_id='reviewer-directory-id')

    def sign_in(self, user):
        return self.client.post(reverse('console_login'), {'username': user.get_username(), 'password': self.password})

    def request_approval(self, realm, *, stable_id='requester-directory-id', username='synthetic-employee'):
        return ApprovalRequest.objects.create(
            realm=realm, requester=username, stable_id=stable_id, operation='reset',
            expires_at=timezone.now() + timedelta(minutes=10),
        )

    @override_settings(CONTROL_ENABLED=False)
    def test_disabled_routes_return_404(self):
        for name in (
            'console_home', 'console_login', 'console_password_change', 'console_approvals',
            'console_audit', 'console_lockouts',
        ):
            self.assertEqual(self.client.get(reverse(name)).status_code, 404)

    def test_console_database_cookie_isolated_and_logout_ends_session(self):
        self.client.force_login(self.reviewer)
        self.assertRedirects(self.client.get(reverse('console_home')), reverse('console_login'))
        employee_session = self.client.session.session_key
        response = self.sign_in(self.reviewer)
        self.assertRedirects(response, reverse('console_home'))
        cookie = response.cookies[SESSION_COOKIE]
        self.assertEqual(cookie['path'], '/console/')
        self.assertEqual(cookie['samesite'], 'Strict')
        self.assertTrue(cookie['httponly'])
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(employee_session, self.client.session.session_key)
        self.assertEqual(405, self.client.get(reverse('console_logout')).status_code)
        self.assertRedirects(self.client.post(reverse('console_logout')), reverse('console_login'))
        self.client.cookies[SESSION_COOKIE] = cookie.value
        self.assertRedirects(self.client.get(reverse('console_home')), reverse('console_login'))
        self.assertEqual(employee_session, self.client.session.session_key)

    def test_login_requires_csrf_and_uses_failure_rate_limit(self):
        url = reverse('console_login')
        post_data = {'username': 'reviewer', 'password': 'incorrect-password'}
        csrf_client = Client(enforce_csrf_checks=True)
        self.assertEqual(403, csrf_client.post(url, post_data).status_code)
        self.assertEqual('same-origin', csrf_client.get(url, secure=True)['Referrer-Policy'])
        csrf = csrf_client.cookies['csrftoken'].value
        valid = {'username': self.admin.username, 'password': self.password, 'csrfmiddlewaretoken': csrf}
        self.assertEqual(302, csrf_client.post(url, valid, secure=True, HTTP_ORIGIN='https://testserver').status_code)
        for _ in range(5):
            self.assertEqual(401, self.client.post(url, post_data).status_code)
        response = self.sign_in(self.reviewer)
        self.assertEqual(429, response.status_code)
        self.assertGreater(int(response['Retry-After']), 0)
        self.assertNotIn(SESSION_COOKIE, response.cookies)

    def password_form(self):
        return {
            'old_password': self.password,
            'new_password1': self.new_password,
            'new_password2': self.new_password,
        }

    def password_audit(self):
        return AuditEvent.objects.filter(data__operation='console_password_change')

    def test_password_change_updates_only_current_user_and_invalidates_all_console_sessions(self):
        url = reverse('console_password_change')
        login_url = reverse('console_login')
        home_url = reverse('console_home')
        self.assertRedirects(self.client.get(url), login_url)

        employee_session = self.client.session
        employee_session['marker'] = 'employee-session'
        employee_session.save()

        self.sign_in(self.reviewer)
        other_browser = Client()
        old_credentials = {'username': self.reviewer.username, 'password': self.password}
        self.assertRedirects(other_browser.post(login_url, old_credentials), home_url)
        self.assertContains(self.client.get(home_url), f'href="{url}"')
        form = self.client.get(url)
        self.assertTemplateUsed(form, 'control/change_password.html')
        self.assertContains(form, 'name="old_password"')
        self.assertContains(form, 'name="csrfmiddlewaretoken"')
        response = self.client.post(url, {
            **self.password_form(), 'username': self.other.username, 'user_id': self.other.pk,
        })
        self.assertRedirects(response, login_url)
        self.assertEqual('', response.cookies[SESSION_COOKIE].value)
        self.assertRedirects(other_browser.get(home_url), login_url)
        self.assertEqual('employee-session', self.client.session['marker'])
        self.assertEqual(401, self.client.post(login_url, old_credentials).status_code)
        self.assertRedirects(self.client.post(login_url, {**old_credentials, 'password': self.new_password}), home_url)
        self.other.refresh_from_db()
        self.assertTrue(self.other.check_password(self.password))

        event = self.password_audit().get()
        self.assertEqual('staff', event.realm)
        self.assertEqual('success', event.data['status'])
        self.assertTrue(event.actor_id)
        for secret in (self.password, self.new_password, self.reviewer.username):
            self.assertNotIn(secret, repr(event.data))

    def test_password_change_enforces_csrf_for_system_only_account(self):
        csrf_client = Client(enforce_csrf_checks=True)
        origin = {'secure': True, 'HTTP_ORIGIN': 'https://testserver'}
        login_url = reverse('console_login')
        csrf_client.get(login_url, secure=True)
        login_data = {
            'username': self.admin.username, 'password': self.password,
            'csrfmiddlewaretoken': csrf_client.cookies['csrftoken'].value,
        }
        self.assertEqual(302, csrf_client.post(login_url, login_data, **origin).status_code)
        url = reverse('console_password_change')
        self.assertEqual(200, csrf_client.get(url, secure=True).status_code)
        self.assertEqual(403, csrf_client.post(url, self.password_form(), **origin).status_code)
        self.assertFalse(self.password_audit().exists())
        data = {**self.password_form(), 'csrfmiddlewaretoken': csrf_client.cookies['csrftoken'].value}
        self.assertEqual(302, csrf_client.post(url, data, **origin).status_code)

    def test_password_change_validates_all_fields_and_limits_attempts_before_password_check(self):
        self.sign_in(self.reviewer)
        url = reverse('console_password_change')
        data = self.password_form()
        for invalid in (
            {'old_password': 'incorrect-password'},
            {'new_password2': 'different-password'},
            {'new_password1': '12345678', 'new_password2': '12345678'},
            {'new_password1': self.password, 'new_password2': self.password},
            {'new_password1': 'x' * 4097, 'new_password2': 'x' * 4097},
        ):
            response = self.client.post(url, {**data, **invalid})
            self.assertEqual(400, response.status_code)
            self.assertNotContains(response, self.password, status_code=400)
            self.assertNotContains(response, self.new_password, status_code=400)

        with patch('apps.control.forms.check_password') as check:
            response = self.client.post(url, data)
            self.assertEqual(429, response.status_code)
            self.assertGreater(int(response.headers['Retry-After']), 0)
            check.assert_not_called()
        self.assertEqual(6, self.password_audit().filter(data__status='denied').count())
        self.reviewer.refresh_from_db()
        self.assertTrue(self.reviewer.check_password(self.password))

    def test_password_change_fails_closed_on_unavailable_rate_limit_or_failed_audit(self):
        self.sign_in(self.reviewer)
        url = reverse('console_password_change')
        with patch('apps.control.views._credential_attempt_allowed', side_effect=RedisError), \
                patch('apps.control.forms.check_password') as check:
            self.assertEqual(503, self.client.post(url, self.password_form()).status_code)
            check.assert_not_called()

        with patch('apps.control.views.get_audit_logger') as audit:
            method = audit.return_value.log_admin_event
            method.side_effect = [AuditPersistenceError(), None]
            response = self.client.post(url, self.password_form())
            self.assertContains(response, '无法保存密码变更', status_code=503)
        self.reviewer.refresh_from_db()
        self.assertTrue(self.reviewer.check_password(self.password))
        self.assertEqual(200, self.client.get(url).status_code)

    def test_password_change_does_not_overwrite_a_concurrent_password_update(self):
        self.sign_in(self.reviewer)
        form_save = ConsolePasswordChangeForm.save
        winning_password = 'Concurrently-updated-password'

        def save_with_race(form, commit):
            self.user_model.objects.filter(pk=self.reviewer.pk).update(password=make_password(winning_password))
            return form_save(form, commit=commit)

        with patch.object(ConsolePasswordChangeForm, 'save', save_with_race):
            response = self.client.post(reverse('console_password_change'), self.password_form())
        self.assertRedirects(response, reverse('console_login'))
        self.reviewer.refresh_from_db()
        self.assertTrue(self.reviewer.check_password(winning_password))
        self.assertEqual('denied', self.password_audit().get().data['status'])

    def test_role_change_applies_to_existing_session(self):
        self.sign_in(self.reviewer)
        self.assertEqual(200, self.client.get(reverse('console_approvals')).status_code)
        group = Group.objects.get(name=role_group_name('approver', 'staff'))
        group.permissions.clear()
        self.assertEqual(403, self.client.get(reverse('console_approvals')).status_code)

    def test_system_admin_manages_only_other_users_realm_roles(self):
        self.sign_in(self.admin)
        self.assertEqual(403, self.client.get(reverse('console_approvals')).status_code)
        data = {'username': self.other.username, 'realm': 'branch', 'role': 'auditor', 'action': 'grant'}
        self.assertRedirects(self.client.post(reverse('console_roles'), data), reverse('console_roles'))
        self.assertIn('auditor', roles_for(self.other)[1]['branch'])

        response = self.client.post(reverse('console_roles'), {**data, 'username': self.admin.username})
        self.assertContains(response, '请由其他系统管理员调整你的角色。')
        self.assertFalse(roles_for(self.admin)[1])
        self.assertRedirects(self.client.post(reverse('console_roles'), {**data, 'action': 'revoke'}),
                             reverse('console_roles'))
        self.assertFalse(roles_for(self.other)[1])

    def test_role_change_rolls_back_when_audit_save_fails(self):
        self.sign_in(self.admin)
        data = {'username': self.other.username, 'realm': 'branch', 'role': 'auditor', 'action': 'grant'}
        with patch('apps.control.views._admin_audit', side_effect=AuditPersistenceError):
            response = self.client.post(reverse('console_roles'), data)
        self.assertContains(response, '无法保存审计记录')
        self.assertFalse(roles_for(self.other)[1])

    def test_role_table_searches_only_authorized_local_accounts(self):
        active = self.user_model.objects.create_user('find-active')
        inactive = self.user_model.objects.create_user('find-inactive', is_active=False)
        self.user_model.objects.create_user('find-no-role')
        grant_role(active, 'auditor', 'staff')
        grant_role(active, 'operator', 'staff')
        grant_role(inactive, 'auditor', 'staff')
        self.sign_in(self.admin)
        response = self.client.get(reverse('console_roles'), {
            'q': ' FIND-', 'status': 'active', 'role': 'auditor', 'token': 'ignored-secret',
        })
        self.assertEqual(response.status_code, 200)
        page = response.context['page']
        self.assertEqual([user.username for user in page], [active.username])
        self.assertEqual(dict(page.query_fields), {'q': 'FIND-', 'status': 'active', 'role': 'auditor'})
        self.assertNotContains(response, 'ignored-secret')

    @override_settings(APPROVALS_ENABLED=True, APPROVAL_REALMS=None)
    def test_review_filters_out_other_realms_and_rejects_self_approval(self):
        external = self.request_approval('branch', username='branch-employee')
        own = self.request_approval('staff', stable_id='reviewer-directory-id', username='reviewer')
        target = self.request_approval('staff')
        self.sign_in(self.reviewer)

        response = self.client.get(reverse('console_approvals'))
        self.assertContains(response, target.requester)
        self.assertNotContains(response, external.requester)
        self.assertNotContains(response, target.stable_id)
        self.assertEqual(403, self.client.post(reverse('console_realm'), {'realm': 'branch'}).status_code)
        for approval in (external, own):
            command = reverse('console_approval_decision', args=(approval.id, 'approve'))
            self.assertEqual(403, self.client.post(command).status_code)
            approval.refresh_from_db()
            self.assertEqual(ApprovalRequest.Status.PENDING, approval.status)
        with override_settings(APPROVAL_REALMS=('branch',)):
            command = reverse('console_approval_decision', args=(target.id, 'approve'))
            response = self.client.get(reverse('console_approvals'))
            self.assertContains(response, target.requester)
            self.assertNotContains(response, command)
            self.assertEqual(403, self.client.post(command).status_code)
            target.refresh_from_db()
            self.assertEqual(ApprovalRequest.Status.PENDING, target.status)
        for action, status in (('approve', ApprovalRequest.Status.APPROVED), ('revoke', ApprovalRequest.Status.REVOKED)):
            command = reverse('console_approval_decision', args=(target.id, action))
            self.assertRedirects(self.client.post(command), reverse('console_approvals'))
            target.refresh_from_db()
            self.assertEqual(status, target.status)

    def test_approval_filters_keep_deep_links_and_the_reviewers_realm(self):
        wanted = self.request_approval('staff', username='example-approved')
        external = self.request_approval('branch', username='example-external')
        for item in (wanted, external):
            item.reviewer = self.reviewer
            item.status = ApprovalRequest.Status.APPROVED
            item.save(update_fields=('reviewer', 'status'))
        self.sign_in(self.reviewer)
        url = reverse('console_approvals')
        filters = {'q': self.reviewer.username, 'operation': 'reset', 'status': 'approved'}
        response = self.client.get(url, filters)
        self.assertEqual([item.pk for item in response.context['page']], [wanted.pk])
        response = self.client.get(url, {**filters, 'request': str(wanted.pk)})
        self.assertEqual(dict(response.context['page'].table_query_fields), {'request': str(wanted.pk)})
        self.assertNotContains(response, wanted.stable_id)
        response = self.client.get(url, {**filters, 'request': str(external.pk)})
        self.assertFalse(response.context['page'].object_list)

    def test_home_counts_only_visible_operations_in_selected_realm(self):
        grant_role(self.reviewer, 'auditor', 'branch')
        grant_role(self.reviewer, 'analyst', 'branch')
        self.request_approval('staff')
        self.request_approval('branch')
        for realm in ('staff', 'branch'):
            AuditEvent.objects.create(event_id=uuid4(), realm=realm, kind='test')
            LockoutEvent.objects.create(
                realm=realm, kind='ad', occurred_at=timezone.now(), fingerprint='sample-fingerprint',
            )
        self.sign_in(self.reviewer)
        response = self.client.get(reverse('console_home'))
        self.assertEqual([('待审批请求', 1)], response.context['summaries'])
        self.assertRedirects(self.client.post(reverse('console_realm'), {'realm': 'branch'}), reverse('console_home'))
        response = self.client.get(reverse('console_home'))
        self.assertEqual([('今日审计事件', 1), ('近 24 小时锁定事件', 1)], response.context['summaries'])

    def test_binding_command_uses_directory_lookup_without_exposing_stable_id(self):
        stdout = StringIO()
        with patch('apps.control.management.commands.console_bind.LDAPFactory.create_adapter') as create_adapter:
            adapter = create_adapter.return_value.__enter__.return_value
            adapter.resolve_identity.return_value = {'stable_id': 'stable-other-operator'}
            call_command('console_bind', self.other.username, 'branch', directory_user='human-reviewer', stdout=stdout)
        adapter.resolve_identity.assert_called_once_with('human-reviewer')
        self.assertTrue(ControlIdentity.objects.filter(user=self.other, realm='branch', stable_id='stable-other-operator').exists())
        call_command('console_bind', self.other.username, 'branch', remove=True, stdout=stdout)
        self.assertFalse(ControlIdentity.objects.filter(user=self.other, realm='branch').exists())
        self.assertNotIn('stable-other-operator', stdout.getvalue())

    def test_console_user_command_and_cli_role_grant(self):
        stdout = StringIO()
        with patch('apps.control.management.commands.console_user.getpass.getpass', side_effect=[self.password] * 2):
            call_command('console_user', 'new-console-user', stdout=stdout)
        user = self.user_model.objects.get(username='new-console-user')
        self.assertTrue(user.check_password(self.password))
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.is_staff)
        self.assertEqual((False, {}), roles_for(user))
        call_command('console_roles', grant=user.username, role='operator', realm='branch', stdout=stdout)
        self.assertEqual((False, {'branch': frozenset({'operator'})}), roles_for(user))
        self.assertNotIn(self.password, stdout.getvalue())
