from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from redis.exceptions import RedisError

from apps.control.audit_models import AuditEvent
from apps.control.permissions import bootstrap_roles, grant_role
from utils.audit_logger import AuditPersistenceError, _identity_digest
from utils.config import get_config
from utils.config.realms import current_realm
from utils.ldap.errors import LDAPErrorCode, LDAPException


@override_settings(CONTROL_ENABLED=True)
class AccountDiagnosticsTests(TestCase):
    password = 'offline-console-operator-password'
    target = 'Synthetic.Employee'

    def setUp(self):
        cache.clear()
        self.enterContext(patch.dict(get_config()._config, {'realms': {
            'staff': {'label': '员工域'}, 'branch': {'label': '分支域'},
        }}))
        bootstrap_roles()
        users = get_user_model().objects
        self.operator = users.create_user('offline-operator', password=self.password)
        self.admin = users.create_user('offline-system', password=self.password, is_superuser=True)
        grant_role(self.operator, 'operator', 'staff')
        grant_role(self.operator, 'auditor', 'branch')
        grant_role(self.admin, 'system')
        self.url = reverse('console_account_diagnostics')
        self.factory = self.enterContext(patch('apps.control.account_diagnostics.LDAPFactory.create_adapter'))
        self.adapter = self.factory.return_value.__enter__.return_value
        self.adapter.probe_base.return_value = True
        self.adapter.diagnose_scope.return_value = {
            'eligible': True, 'reason': 'eligible', 'match': 'unique', 'ou': 'allowed', 'group': 'allowed',
            'disabled': False, 'expired': False, 'locked': None, 'protected': False,
            'dn': 'cn=should-not-render,ou=example,dc=offline', 'mail': 'private@example.invalid',
        }

    def sign_in(self, user=None, *, client=None):
        client = self.client if client is None else client
        user = self.operator if user is None else user
        url = reverse('console_login')
        client.get(url)
        response = client.post(url, {
            'username': user.username, 'password': self.password,
            'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        })
        self.assertRedirects(response, reverse('console_home'))

    def events(self):
        return AuditEvent.objects.filter(kind='admin', data__operation='account_diagnostics')

    def test_current_realm_operator_permission_and_method(self):
        self.sign_in(self.admin)
        self.assertEqual(self.client.post(self.url, {'username': self.target}).status_code, 403)
        self.client.post(reverse('console_logout'))
        self.sign_in()
        self.assertEqual(self.client.get(self.url, {'username': self.target}).status_code, 405)
        page = self.client.get(reverse('console_diagnostics'))
        self.assertContains(page, self.url)
        self.assertContains(page, 'name="username"')
        self.client.post(reverse('console_realm'), {'realm': 'branch'})
        self.assertEqual(self.client.post(self.url, {'username': self.target}).status_code, 403)
        self.factory.assert_not_called()

    def test_csrf_readonly_and_redacted_response_and_audit(self):
        client = Client(enforce_csrf_checks=True)
        self.sign_in(client=client)
        self.assertEqual(client.post(self.url, {'username': self.target}).status_code, 403)
        self.factory.assert_not_called()

        def diagnose(username):
            self.assertEqual(current_realm(), 'staff')
            self.assertEqual(username, self.target)
            return self.adapter.diagnose_scope.return_value

        self.adapter.diagnose_scope.side_effect = diagnose
        response = client.post(self.url, {
            'username': self.target, 'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        })
        self.factory.assert_called_once_with(read_only=True)
        self.adapter.probe_base.assert_called_once_with()
        self.assertContains(response, '唯一匹配')
        self.assertContains(response, '符合安全组要求')
        for private in (self.target, 'should-not-render', 'private@example.invalid'):
            self.assertNotContains(response, private)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIn('Cookie', response['Vary'])
        self.assertEqual(response.context['realm_label'], '员工域')
        event = self.events().get()
        self.assertEqual(event.realm, 'staff')
        self.assertEqual(event.target_id, _identity_digest('staff', 'object', self.target.casefold()))
        self.assertEqual(event.data, {'operation': 'account_diagnostics', 'status': 'success'})

    def test_rejects_passwords_explicit_realm_filters_and_multiple_usernames(self):
        self.sign_in()
        valid = {'username': self.target}
        for query, payload in (
            ('?realm=branch', valid), ('', {**valid, 'password': 'not-for-diagnostics'}),
            ('', {**valid, 'filter': 'invalid-field'}), ('', {**valid, 'host': 'example.invalid'}),
            ('', {'username': ['one', 'two']}),
        ):
            with self.subTest(query=query, payload_fields=payload.keys()):
                self.assertEqual(self.client.post(self.url + query, payload).status_code, 400)
        self.factory.assert_not_called()
        self.assertEqual(self.events().filter(data__status='denied').count(), 5)

    def test_scope_blockers_unknown_state_and_no_match_stay_distinct(self):
        self.sign_in()
        self.adapter.diagnose_scope.return_value = {
            'eligible': False, 'reason': 'excluded_ou', 'match': 'unique', 'ou': 'excluded',
        }
        response = self.client.post(self.url, {'username': self.target})
        self.assertFalse(response.context['result']['eligible'])
        self.assertContains(response, '在排除范围内')
        self.assertContains(response, '无法确认')
        self.adapter.diagnose_scope.return_value = {
            'eligible': False, 'reason': 'group_required', 'match': 'unique', 'ou': 'allowed', 'group': 'required',
        }
        self.assertContains(self.client.post(self.url, {'username': self.target}), '未满足安全组要求')
        self.adapter.diagnose_scope.return_value = {
            'eligible': False, 'reason': 'disabled', 'match': 'unique', 'ou': 'allowed', 'group': 'allowed',
            'disabled': True, 'expired': True, 'locked': None, 'protected': True,
        }
        response = self.client.post(self.url, {'username': self.target})
        for status in ('已禁用', '已过期', '无法确认', '受保护'):
            self.assertContains(response, status)
        for reason, match, message in (
            ('not_found', 'none', '当前范围无匹配'), ('ambiguous', 'ambiguous', '多个匹配'),
        ):
            self.adapter.diagnose_scope.return_value = {'eligible': False, 'reason': reason, 'match': match}
            response = self.client.post(self.url, {'username': self.target})
            self.assertContains(response, message)
            self.assertEqual(len(response.context['result']['rows']), 2)

    def test_dependency_failure_removes_private_values_and_audit_failure_hides_result(self):
        self.sign_in()
        self.adapter.probe_base.side_effect = LDAPException(LDAPErrorCode.BIND_FAILED, 'private directory exception')
        response = self.client.post(self.url, {'username': self.target})
        self.assertContains(response, '无法读取当前目录查询基准', status_code=503)
        self.assertNotContains(response, 'private directory exception', status_code=503)
        self.adapter.diagnose_scope.assert_not_called()
        self.assertEqual(self.events().get().data['status'], 'failure')
        self.adapter.probe_base.side_effect = None
        with patch('apps.control.account_diagnostics._admin_audit', side_effect=AuditPersistenceError):
            response = self.client.post(self.url, {'username': self.target})
        self.assertEqual(response.status_code, 503)
        self.assertIsNone(response.context['result'])

    def test_rate_limit_and_unavailable_limiter_prevent_directory_queries(self):
        self.sign_in()
        with patch('apps.control.account_diagnostics._credential_attempt_allowed', side_effect=RedisError):
            self.assertEqual(self.client.post(self.url, {'username': self.target}).status_code, 503)
        self.factory.assert_not_called()
        for index in range(5):
            self.assertEqual(self.client.post(self.url, {'username': f'employee-{index}'}).status_code, 200)
        response = self.client.post(self.url, {'username': self.target})
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response['Retry-After']), 0)
        self.assertEqual(self.factory.call_count, 5)
