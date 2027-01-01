from copy import deepcopy
from datetime import timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.conf import settings
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.control.audit_models import AuditEvent
from apps.password_manager.response_handler import SessionManager
from utils.audit_logger import _identity_digest
from utils.config import get_config
from utils.config.realms import REALM_SESSION_KEY
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.factory import LDAPFactory


@override_settings(CONTROL_ENABLED=True)
class EmployeePortalTests(TestCase):
    username = 'employee'
    password = '  Fixture-Password!  '
    stable_id = '7bc32ef2-9c4a-4370-8c7d-5147f93620bc'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.browser = Client(enforce_csrf_checks=True)
        self.config = get_config()
        self.enterContext(patch.dict(self.config.get_dict('auth'), {'directory_login': True}))
        self.directory = MagicMock()
        self.directory.__enter__.return_value = self.directory
        self.directory.resolve_identity.return_value = {
            'username': self.username, 'stable_id': self.stable_id, 'dn': 'uid=employee,dc=example,dc=invalid',
        }
        self.directory.authenticate.return_value = (True, 'Authenticated')
        self.factory = self.enterContext(patch.object(LDAPFactory, 'create_adapter', return_value=self.directory))

    def post(self, name, data=None):
        csrf = self.browser.cookies[settings.CSRF_COOKIE_NAME].value
        return self.browser.post(reverse(name), data or {}, HTTP_X_CSRFTOKEN=csrf)

    def sign_in(self, **overrides):
        response = self.browser.get(reverse('login'), {'realm': overrides.get('realm', 'default')})
        self.assertEqual(response.status_code, 200)
        return self.post('login', {'username': self.username, 'password': self.password, **overrides})

    def test_directory_password_proves_identity_without_a_reset_or_unlock_grant(self):
        response = self.sign_in()
        self.assertRedirects(response, reverse('serviceCenter'), fetch_redirect_response=False)
        self.directory.authenticate.assert_called_once_with(self.username, self.password)
        page = self.browser.get(reverse('serviceCenter'))
        self.assertTrue(page.context['authenticated'])
        self.assertEqual(page.context['provider'], 'directory')
        self.assertTrue(page.context['can_operate']['query'])
        self.assertTrue(page.context['can_operate']['manage_factors'])
        self.assertFalse(page.context['can_operate']['reset'])
        self.assertFalse(page.context['can_operate']['unlock'])
        self.assertNotContains(page, self.password)
        self.assertNotIn(self.password, str(self.browser.session.items()))

        for name in ('api_reset_password', 'api_unlock_account'):
            result = self.post(name, {
                'username': self.username, 'code': page.context['code'],
                'new_password': 'Next!Fixture7', 'confirm_password': 'Next!Fixture7',
            }).json()
            self.assertFalse(result['success'], result)
        self.directory.reset_password.assert_not_called()
        self.directory.unlock_account.assert_not_called()

    def test_empty_password_and_csrf_failure_do_not_contact_directory(self):
        self.assertEqual(self.browser.post(reverse('login'), {
            'username': self.username, 'password': self.password,
        }).status_code, 403)
        response = self.sign_in(password='')
        self.assertEqual(response.status_code, 401)
        self.factory.assert_not_called()
        self.assertNotIn(self.password, str(self.browser.session.items()))

    def test_directory_disabled_or_missing_account_uses_same_public_error(self):
        for code in (LDAPErrorCode.ACCOUNT_DISABLED, LDAPErrorCode.ACCOUNT_NOT_FOUND):
            with self.subTest(code=code):
                self.directory.resolve_identity.side_effect = LDAPException(code)
                response = self.sign_in()
                self.assertContains(response, '未能登录，请核对企业账号和密码。', status_code=401)
        self.directory.authenticate.assert_not_called()

    def test_changed_directory_object_does_not_issue_a_session(self):
        identity = self.directory.resolve_identity.return_value
        self.directory.resolve_identity.side_effect = [identity, {**identity, 'stable_id': 'another-directory-object'}]
        self.assertEqual(self.sign_in().status_code, 401)
        self.assertRedirects(self.browser.get(reverse('history')), '/login?next=history', fetch_redirect_response=False)

    def test_exhausted_login_limit_blocks_before_directory_bind(self):
        user_policy = self.config.get_dict('security.rate_limiting.user')
        self.directory.authenticate.return_value = (False, 'Invalid credentials')
        with patch.dict(user_policy, {'max_attempts': 1}):
            self.assertEqual(self.sign_in().status_code, 401)
            response = self.sign_in()
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response.headers)
        self.directory.authenticate.assert_called_once()

    def test_logout_is_post_only_and_revokes_the_old_session(self):
        self.assertEqual(self.sign_in().status_code, 302)
        session_id = self.browser.cookies[settings.SESSION_COOKIE_NAME].value
        self.assertEqual(self.browser.get(reverse('logout')).status_code, 405)
        self.assertEqual(self.browser.post(reverse('logout')).status_code, 403)
        response = self.post('logout')
        self.assertRedirects(response, reverse('serviceCenter'), fetch_redirect_response=False)
        stale = Client()
        stale.cookies[settings.SESSION_COOKIE_NAME] = session_id
        self.assertRedirects(stale.get(reverse('security')), '/login?next=security', fetch_redirect_response=False)

    def test_history_uses_stable_object_and_realm_and_returns_only_public_fields(self):
        self.assertEqual(self.sign_in().status_code, 302)
        own_digest = _identity_digest('default', 'target', self.stable_id)
        same_name = _identity_digest('default', 'actor', self.username)
        for realm, subject, operation in (
            ('default', own_digest, 'change_password'),
            ('default', '', 'reset_password'),
            ('default', _identity_digest('default', 'target', 'old-employee'), 'reset_password'),
            ('another-realm', own_digest, 'unlock_account'),
        ):
            AuditEvent.objects.create(
                event_id=uuid4(), realm=realm, kind='ldap_operation', actor_id=same_name, target_id=subject,
                data={'operation': operation, 'status': 'success', 'internal': 'operator-only-data'},
            )
        response = self.browser.get(reverse('history'), {'username': 'another-user', 'realm': 'another-realm'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {item['action'] for item in response.context['entries']}, {'修改密码', '账号密码登录'},
        )
        self.assertNotContains(response, own_digest)
        self.assertNotContains(response, 'operator-only-data')

    def test_history_pagination_keeps_the_recent_cap_and_ignores_identity_query(self):
        self.assertEqual(self.sign_in().status_code, 302)
        subject = _identity_digest('default', 'target', self.stable_id)
        now = timezone.now()
        AuditEvent.objects.bulk_create([
            AuditEvent(event_id=uuid4(), realm='default', target_id=subject, kind='ldap_operation',
                       created_at=now - timedelta(days=index + 1),
                       data={'operation': 'change_password', 'status': 'success'})
            for index in range(55)
        ] + [
            AuditEvent(event_id=uuid4(), realm='another-realm', target_id=subject, kind='ldap_operation',
                       created_at=now, data={'operation': 'unlock_account', 'status': 'success'}),
        ])
        url = reverse('history')
        response = self.browser.get(url, {
            'page': 2, 'per_page': 25, 'realm': 'another-realm', 'token': 'query-credential',
        })
        self.assertEqual(response.status_code, 200)
        page = response.context['page']
        self.assertEqual((page.number, page.paginator.count), (2, 50))
        self.assertEqual(len(response.context['entries']), 25)
        self.assertTrue(all(entry['action'] == '修改密码' for entry in response.context['entries']))
        self.assertFalse(page.has_next())
        self.assertNotContains(response, 'query-credential')
        self.assertNotContains(response, 'another-realm')
        self.assertNotContains(response, subject)
        response = self.browser.get(url, {'q': '修改密码', 'action': 'change_password', 'status': 'success'})
        self.assertEqual(response.context['page'].paginator.count, 49)
        self.assertEqual(dict(response.context['page'].query_fields), {
            'q': '修改密码', 'action': 'change_password', 'status': 'success',
        })
        response = self.browser.get(url, {'q': '解锁账号', 'realm': 'another-realm'})
        self.assertEqual(response.context['page'].paginator.count, 0)
        self.assertContains(response, '当前条件下没有操作记录。')

    def test_get_and_failed_post_do_not_change_the_session_realm(self):
        base = self.config.to_dict()
        realm = {'ldap': base['ldap'], 'oauth_providers': base['oauth_providers'], 'directory_login': True}
        with patch.dict(self.config._config, {'realms': {'east': deepcopy(realm), 'west': deepcopy(realm)}}):
            self.assertEqual(self.sign_in(realm='east').status_code, 302)
            self.assertEqual(self.browser.session[REALM_SESSION_KEY], 'east')
            page = self.browser.get(reverse('login'), {'realm': 'west'})
            self.assertEqual(page.context['selected_realm'], 'west')
            self.assertTrue(page.context['authenticated'])
            self.assertEqual(self.browser.session[REALM_SESSION_KEY], 'east')
            self.directory.authenticate.return_value = (False, 'Invalid credentials')
            self.assertEqual(self.sign_in(realm='west').status_code, 401)
            self.assertEqual(self.browser.session[REALM_SESSION_KEY], 'east')

    def test_pure_web_security_entry_returns_to_security_after_login(self):
        with patch.dict(self.config.get_dict('auth'), {'provider': '', 'providers': []}):
            response = self.browser.get(reverse('security'))
            self.assertRedirects(response, '/login?next=security', fetch_redirect_response=False)
            form = self.browser.get(response.url)
            self.assertContains(form, 'name="next" value="security"')
            self.assertContains(form, f'href="{reverse("forgot_password")}"')
            self.assertContains(form, f'href="{reverse("recover")}?operation=unlock"')
            self.assertNotContains(form, '使用办公平台或单点登录')
            response = self.post('login', {
                'username': self.username, 'password': self.password, 'next': 'security',
            })
            self.assertRedirects(response, reverse('security'), fetch_redirect_response=False)
            security = self.browser.get(response.url)
            self.assertEqual(security.status_code, 200)
            self.assertContains(security, '安全中心')

    def test_external_login_destination_is_ignored(self):
        response = self.sign_in(next='https://unexpected.example.invalid/')
        self.assertRedirects(response, reverse('serviceCenter'), fetch_redirect_response=False)

    def test_recovery_grant_cannot_open_security_or_history(self):
        request = RequestFactory().post(reverse('login'))
        request.session = self.browser.session
        with patch.dict(self.config._config, {'recovery': {'unlock': ['email']}}):
            SessionManager.bind_recovery_identity(request, self.username, self.stable_id, 'unlock', ['email'])
            request.session.save()
            self.browser.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
            for name in ('security', 'history'):
                response = self.browser.get(reverse(name))
                self.assertRedirects(response, reverse('serviceCenter'), fetch_redirect_response=False)

    def test_security_page_links_to_enabled_setup_options(self):
        self.assertEqual(self.sign_in().status_code, 302)
        with (
            patch('apps.password_manager.contacts.contacts_enabled', return_value=True),
            patch('apps.password_manager.factors.totp_enabled', return_value=True),
            patch('apps.password_manager.passkeys.passkeys_enabled', return_value=True),
            patch('apps.password_manager.personal_codes.personal_codes_enabled', return_value=True),
        ):
            response = self.browser.get(reverse('security'))
        self.assertContains(response, 'id="totp"')
        for name in ('personal_recovery_codes', 'passkeys', 'personal_recovery_contacts'):
            self.assertContains(response, f'href="{reverse(name)}"')
