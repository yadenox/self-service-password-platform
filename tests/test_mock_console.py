from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from redis.exceptions import RedisError

from apps.control.audit_models import AuditEvent
from apps.control.permissions import bootstrap_roles, grant_role, roles_for
from utils.audit_logger import AuditPersistenceError
from utils.config import get_config


@override_settings(CONTROL_ENABLED=True, MOCK_ENABLED=True)
class MockConsoleTests(TestCase):
    password = 'offline-console-tester-password'
    code = '612095'

    def setUp(self):
        cache.clear()
        self.enterContext(patch.dict(get_config()._config, {
            'realms': {'staff': {}, 'branch': {}, 'office': {}},
            'mock': {
                'enabled': True, 'inbox': {'enabled': True}, 'email': {'enabled': True},
                'scope': {'allowed_realms': ['staff', 'branch']},
            },
        }))
        bootstrap_roles()
        model = get_user_model()
        self.tester = model.objects.create_user('offline-tester', password=self.password)
        self.admin = model.objects.create_user('offline-system', password=self.password, is_superuser=True)
        self.auditor = model.objects.create_user('offline-auditor', password=self.password)
        grant_role(self.tester, 'tester', 'staff')
        grant_role(self.tester, 'auditor', 'branch')
        grant_role(self.tester, 'operator', 'office')
        grant_role(self.auditor, 'auditor', 'staff')
        grant_role(self.admin, 'system')
        self.index = reverse('console_testing')
        self.message_id = '123-4-123456abcdef1234'
        self.reveal = reverse('console_testing_reveal', args=(self.message_id,))
        now = timezone.now()
        self.metadata = {
            'id': self.message_id, 'recipient': '测试账号-3de5d027', 'channel': 'email', 'purpose': 'reset',
            'created_at': now, 'expires_at': now + timedelta(minutes=5), 'status': 'delivered', 'available': True,
        }

    def sign_in(self, user, *, client=None):
        if client is None:
            client = self.client
        url = reverse('console_login')
        client.get(url)
        response = client.post(url, {
            'username': user.username, 'password': self.password, 'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        })
        self.assertRedirects(response, reverse('console_home'))

    def test_tester_lists_only_current_realm_and_must_switch_realms_explicitly(self):
        self.sign_in(self.tester)
        self.client.post(reverse('console_realm'), {'realm': 'staff'})
        with patch('apps.control.mock_inbox.list_messages', return_value=[self.metadata]) as listing:
            response = self.client.get(self.index, {'realm': 'branch'})
            listing.assert_called_once_with('staff', tester=self.tester)
            self.assertContains(response, '测试账号-3de5d027')
            self.assertContains(response, self.reveal)
            self.assertNotContains(response, self.code)
            self.assertNotContains(response, self.password)
            self.assertIn('no-store', response['Cache-Control'])
            self.assertEqual(self.client.get(self.reveal).status_code, 405)

        self.assertEqual(self.client.post(reverse('console_realm'), {'realm': 'branch'}).status_code, 302)
        self.assertEqual(self.client.get(self.index, {'realm': 'staff'}).status_code, 403)
        self.assertEqual(self.client.post(self.reveal, {'password': self.password, 'realm': 'staff'}).status_code, 403)
        self.assertEqual(self.client.post(reverse('console_realm'), {'realm': 'office'}).status_code, 302)
        self.assertEqual(self.client.get(self.index).status_code, 404)

    def test_inbox_pagination_keeps_reveal_on_post_and_drops_untrusted_query_fields(self):
        self.sign_in(self.tester)
        self.client.post(reverse('console_realm'), {'realm': 'staff'})
        messages = [{**self.metadata, 'id': f'123-{number}-123456abcdef1234', 'recipient': f'Masked {number:02}'}
                    for number in range(12)]
        with patch('apps.control.mock_inbox.list_messages', return_value=messages):
            first = self.client.get(self.index, {'password': 'query-credential', 'realm': 'branch'})
            self.assertContains(first, 'Masked 00')
            self.assertNotContains(first, 'Masked 11')
            self.assertNotContains(first, 'query-credential')
            page = first.context['page']
            self.assertEqual(page.query_fields, [])
            self.assertEqual(page.next_url, '?page=2')
            second = self.client.get(self.index + page.next_url)
            action = reverse('console_testing_reveal', args=(messages[-1]['id'],))
            self.assertContains(second, f'action="{action}"')
            self.assertContains(second, 'Masked 11')
            self.assertNotContains(second, 'Masked 00')
            self.assertNotContains(second, self.code)
        with patch('apps.control.mock_inbox.get_message',
                   return_value={**messages[-1], 'code': self.code}) as lookup:
            result = self.client.post(action, {'password': self.password})
            self.assertContains(result, self.code)
            lookup.assert_called_once_with('staff', messages[-1]['id'], tester=self.tester)

    def test_inbox_search_and_filters_use_only_masked_metadata(self):
        self.sign_in(self.tester)
        self.client.post(reverse('console_realm'), {'realm': 'staff'})
        messages = [
            {**self.metadata, 'recipient': 'Masked receiver', 'channel': 'sms', 'purpose': 'unlock',
             'status': 'delivered', 'code': self.code},
            {**self.metadata, 'recipient': 'Masked receiver', 'channel': 'email', 'purpose': 'reset',
             'status': 'failed'},
        ]
        with patch('apps.control.mock_inbox.list_messages', return_value=messages):
            response = self.client.get(self.index, {
                'q': 'MASKED', 'channel': 'sms', 'purpose': 'unlock', 'status': 'delivered',
            })
            self.assertEqual(response.context['page'].paginator.count, 1)
            self.assertContains(response, 'Masked receiver')
            self.assertNotContains(response, self.code)
            response = self.client.get(self.index, {'q': self.code})
            self.assertEqual(response.context['page'].paginator.count, 0)

    def test_feature_disabled_hides_menu_and_roles_and_denies_old_console_session(self):
        self.sign_in(self.tester)
        self.client.post(reverse('console_realm'), {'realm': 'staff'})
        with override_settings(MOCK_ENABLED=False), patch('apps.control.mock_inbox.list_messages') as listing:
            self.assertNotIn('staff', roles_for(self.tester)[1])
            self.assertNotContains(self.client.get(reverse('console_home')), self.index)
            self.assertEqual(self.client.get(self.index).status_code, 404)
            self.assertEqual(self.client.post(self.reveal, {'password': self.password}).status_code, 404)
            self.assertEqual(Client().get(self.index).status_code, 404)
            listing.assert_not_called()
            with self.assertRaises(CommandError):
                call_command('console_roles', grant=self.admin.username, role='tester', realm='staff', stdout=StringIO())

    def test_existing_roles_cannot_read_or_grant_tester_access_from_the_console(self):
        for user in (self.auditor, self.admin):
            self.sign_in(user)
            self.assertEqual(self.client.get(self.index).status_code, 403)
            self.assertEqual(self.client.post(self.reveal, {'password': self.password}).status_code, 403)
            self.assertNotContains(self.client.get(reverse('console_home')), self.index)
            self.client.post(reverse('console_logout'))

        self.sign_in(self.admin)
        roles = reverse('console_roles')
        self.assertNotContains(self.client.get(roles), 'value="tester"')
        for username in (self.admin.username, self.auditor.username):
            self.client.post(roles, {'username': username, 'action': 'grant', 'realm': 'staff', 'role': 'tester'})
        self.assertNotIn('tester', roles_for(self.admin)[1].get('staff', ()))
        self.assertNotIn('tester', roles_for(self.auditor)[1]['staff'])

        call_command('console_roles', grant=self.auditor.username, role='tester', realm='staff', stdout=StringIO())
        self.assertIn('tester', roles_for(self.auditor)[1]['staff'])
        self.client.post(reverse('console_logout'))
        self.sign_in(self.auditor)
        with patch('apps.control.mock_inbox.list_messages', return_value=[]):
            self.assertEqual(self.client.get(self.index).status_code, 200)
        call_command('console_roles', revoke=self.auditor.username, role='tester', realm='staff', stdout=StringIO())
        self.assertEqual(self.client.get(self.index).status_code, 403)

    def test_reveal_requires_csrf_and_current_console_password(self):
        client = Client(enforce_csrf_checks=True)
        self.sign_in(self.tester, client=client)
        token = {'csrfmiddlewaretoken': client.cookies['csrftoken'].value}
        client.post(reverse('console_realm'), {'realm': 'staff', **token})
        with patch('apps.control.mock_inbox.get_message', return_value={**self.metadata, 'code': self.code}) as result:
            self.assertEqual(client.post(self.reveal, {'password': self.password}).status_code, 403)
            self.assertEqual(client.post(self.reveal, {'password': 'incorrect', **token}).status_code, 401)
            result.assert_not_called()
            response = client.post(self.reveal, {'password': self.password, **token})
            result.assert_called_once_with('staff', self.message_id, tester=self.tester)
        self.assertContains(response, self.code)
        self.assertNotContains(response, self.password)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertNotIn('Location', response)
        for cookie in response.cookies.values():
            self.assertNotIn(self.code, cookie.value)
        event = AuditEvent.objects.get(data__operation='mock_code_reveal', data__status='success')
        self.assertEqual(event.realm, 'staff')
        self.assertNotIn(self.code, str(event.data))
        self.assertNotIn(self.password, str(event.data))

    def test_reveal_fails_closed_on_unavailable_code_rate_limit_or_failed_audit(self):
        self.sign_in(self.tester)
        self.client.post(reverse('console_realm'), {'realm': 'staff'})
        with patch('apps.control.mock_inbox.get_message', return_value=None):
            response = self.client.post(self.reveal, {'password': self.password})
            self.assertNotContains(response, self.code, status_code=404)
        with patch('apps.control.mock_inbox.get_message', return_value={**self.metadata, 'code': self.code}) as result:
            with patch('apps.control.views._credential_attempt_allowed', side_effect=RedisError):
                response = self.client.post(self.reveal, {'password': self.password})
                self.assertNotContains(response, self.code, status_code=503)
                result.assert_not_called()
            with patch('apps.control.views._admin_audit', side_effect=AuditPersistenceError):
                response = self.client.post(self.reveal, {'password': self.password})
                self.assertNotContains(response, self.code, status_code=503)
        self.assertFalse(AuditEvent.objects.filter(data__operation='mock_code_reveal', data__status='success').exists())

    def test_reveal_limits_password_attempts_per_console_user(self):
        self.sign_in(self.tester)
        self.client.post(reverse('console_realm'), {'realm': 'staff'})
        with patch('apps.control.mock_inbox.get_message') as result:
            for _ in range(5):
                self.assertEqual(self.client.post(self.reveal, {'password': 'incorrect'}).status_code, 401)
            response = self.client.post(self.reveal, {'password': self.password})
            self.assertNotContains(response, self.code, status_code=429)
            self.assertGreater(int(response['Retry-After']), 0)
            result.assert_not_called()
