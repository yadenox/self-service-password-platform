from datetime import datetime, timezone
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse

from apps.password_manager.account import LDAPFactory
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.ldap.errors import LDAPErrorCode, LDAPException


class AccountStatusTests(SimpleTestCase):
    username = 'employee'
    stable_id = 'employee-object-id'
    expires_at = datetime(2030, 2, 1, 9, 30, tzinfo=timezone.utc)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse('api_account_status')
        self.factory = self.enterContext(patch.object(LDAPFactory, 'create_adapter'))
        self.adapter = self.factory.return_value.__enter__.return_value
        self.adapter.connection_info.return_value = {'role': 'primary', 'replica_index': None, 'read_only': True}
        self.adapter.resolve_identity.return_value = {
            'username': self.username,
            'stable_id': self.stable_id,
            'dn': 'cn=employee,dc=example,dc=invalid',
        }
        self.adapter.get_account_status.return_value = True, {
            'locked': True,
            'password_expired': False,
            'password_expiry_known': True,
            'password_expires_at': self.expires_at,
            'details': {'dn': 'cn=employee,dc=example,dc=invalid'},
        }

    def authorize(self):
        request = RequestFactory().get(self.url)
        request.session = self.client.session
        SessionManager.bind_oauth_identity(request, self.username, self.stable_id, 'oauth-id', {})
        grant = SessionManager.get_authorization(request)
        request.session.save()
        self.client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
        return grant

    def test_request_parameters_cannot_authorize_or_select_an_account(self):
        denied = self.client.get(self.url, {'username': self.username, 'code': 'untrusted'})
        self.assertEqual(denied.status_code, 403)
        self.assertIn('no-store', denied.headers['Cache-Control'])
        self.factory.assert_not_called()

        self.authorize()
        result = self.client.get(self.url, {'username': 'someone-else'})
        self.assertEqual(result.status_code, 200)
        self.assertIn('no-store', result.headers['Cache-Control'])
        self.assertEqual(result.json()['data'], {
            'locked': True,
            'password_expired': False,
            'password_expiry_known': True,
            'password_expires_at': self.expires_at.isoformat(),
            'directory_read_only': False,
        })
        self.factory.assert_called_once_with(read_only=True)
        self.adapter.resolve_identity.assert_called_once_with(self.username)
        self.adapter.get_account_status.assert_called_once_with(
            self.username, include_display_name=True, include_upn=False,
        )
        self.factory.return_value.__exit__.assert_called_once()

    def test_changed_directory_object_does_not_disclose_status(self):
        self.authorize()
        self.adapter.resolve_identity.return_value['stable_id'] = 'different-id'
        result = self.client.get(self.url)
        self.assertEqual(result.status_code, 403)
        self.assertFalse(result.json()['success'])
        self.adapter.get_account_status.assert_not_called()

    def test_directory_error_returns_unknown_status(self):
        self.authorize()
        self.adapter.get_account_status.side_effect = LDAPException(
            LDAPErrorCode.SEARCH_FAILED, 'private diagnostic'
        )
        result = self.client.get(self.url)
        self.assertNotContains(result, 'private diagnostic')
        self.assertEqual(result.json()['data'], {
            'locked': None,
            'password_expired': None,
            'password_expiry_known': False,
            'password_expires_at': None,
            'directory_read_only': False,
        })

    def test_status_identifies_replica_reads(self):
        self.authorize()
        self.adapter.connection_info.return_value = {'role': 'replica', 'replica_index': 0, 'read_only': True}
        result = self.client.get(self.url)
        self.assertTrue(result.json()['data']['directory_read_only'])

    def test_only_enabled_profile_fields_and_known_booleans_are_returned(self):
        self.authorize()
        status = self.adapter.get_account_status.return_value[1]
        status.update(display_name='  张 三  ', user_principal_name='Employee@login.example.invalid',
                      disabled=False, expired=True, mail='hidden@example.invalid')
        with patch('apps.password_manager.branding.employee_account_preferences', return_value={
            'display_name': True, 'username_format': 'upn',
        }):
            data = self.client.get(self.url).json()['data']

        self.assertEqual(data['display_name'], '张 三')
        self.assertEqual(data['account_display'], 'Employee@login.example.invalid')
        self.assertIs(data['disabled'], False)
        self.assertIs(data['account_expired'], True)
        self.assertNotIn('mail', data)
        self.assertNotIn('details', data)
        self.adapter.get_account_status.assert_called_once_with(
            self.username, include_display_name=True, include_upn=True,
        )

    def test_preferences_disable_profile_projection_even_if_adapter_returns_values(self):
        self.authorize()
        self.adapter.get_account_status.return_value[1].update(
            display_name='Directory name', user_principal_name='employee@example.invalid',
        )
        with patch('apps.password_manager.branding.employee_account_preferences', return_value={
            'display_name': False, 'username_format': 'username',
        }):
            data = self.client.get(self.url).json()['data']

        self.assertNotIn('display_name', data)
        self.assertNotIn('account_display', data)
        self.adapter.get_account_status.assert_called_once_with(
            self.username, include_display_name=False, include_upn=False,
        )

    def test_current_realm_profile_preferences_override_the_site(self):
        config = get_config()
        data = config.to_dict()
        data['branding'] = {'account': {'display_name': True, 'username_format': 'username'}}
        data['realms'] = {'west': {
            'ldap': config.get_dict('ldap'),
            'branding': {'account': {'display_name': False, 'username_format': 'upn'}},
        }}
        self.adapter.get_account_status.return_value[1].update(
            display_name='Directory name', user_principal_name='employee@west.example.invalid',
        )
        with patch.object(config, '_config', data):
            self.authorize()
            result = self.client.get(self.url)

        self.assertEqual(result.status_code, 200)
        self.assertNotIn('display_name', result.json()['data'])
        self.assertEqual(result.json()['data']['account_display'], 'employee@west.example.invalid')
        self.adapter.get_account_status.assert_called_once_with(
            self.username, include_display_name=False, include_upn=True,
        )

    def test_invalid_profile_values_and_unknown_status_do_not_replace_fallback(self):
        self.authorize()
        status = self.adapter.get_account_status.return_value[1]
        with patch('apps.password_manager.branding.employee_account_preferences', return_value={
            'display_name': True, 'username_format': 'upn',
        }):
            for display_name, upn in (
                ('  ', None), ('A' * 257, 'employee'), ('A\x00B', 'employee@'),
                ('A\n B', 'employee@domain@invalid'), (['Directory name'], 'employee@invalid example'),
            ):
                with self.subTest(display_name=display_name, upn=upn):
                    status.update(display_name=display_name, user_principal_name=upn, disabled=0, expired='false')
                    data = self.client.get(self.url).json()['data']
                    for field in ('display_name', 'account_display', 'disabled', 'account_expired'):
                        self.assertNotIn(field, data)

    def test_ineligible_directory_identity_does_not_read_profile(self):
        self.authorize()
        for code in (LDAPErrorCode.ACCOUNT_DISABLED, LDAPErrorCode.ACCOUNT_EXPIRED):
            self.adapter.resolve_identity.side_effect = LDAPException(code)
            data = self.client.get(self.url).json()['data']
            self.assertIsNone(data['locked'])
            self.assertNotIn('display_name', data)
            self.assertNotIn('disabled', data)
            self.assertNotIn('account_expired', data)
        self.adapter.get_account_status.assert_not_called()

    def test_reading_does_not_consume_authorization(self):
        grant = self.authorize()
        self.assertEqual(self.client.get(self.url).status_code, 200)
        request = RequestFactory().get(self.url)
        request.session = self.client.session
        self.assertTrue(SessionManager.consume_authorization(request, self.username, grant['code']))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.adapter.get_account_status.assert_called_once_with(
            self.username, include_display_name=True, include_upn=False,
        )

    def test_forms_post_authorization_and_link_to_clean_pages(self):
        grant = self.authorize()
        for view, action, other in (
            ('resetPassword', 'api_reset_password', 'unlockAccount'),
            ('unlockAccount', 'api_unlock_account', 'resetPassword'),
        ):
            with self.subTest(view=view):
                form = self.client.get(reverse(view))
                self.assertContains(form, 'method="post"')
                self.assertContains(form, f'action="{reverse(action)}"')
                self.assertContains(form, f'href="{reverse("changePassword")}"')
                self.assertContains(form, f'name="code" value="{grant["code"]}"')
                self.assertContains(form, f'href="{reverse(other)}"')
                self.assertNotContains(form, f'{reverse(other)}?')

    def test_explicit_change_password_remains_accessible_with_auto_redirect(self):
        self.enterContext(patch.dict(get_config().get_dict('auth'), {'providers': ['wework'], 'directory_login': False}))
        for config, user_agent in (
            ({'landing_page': 'auth', 'auto_redirect_in_mobile': False}, 'Desktop'),
            ({'landing_page': 'index', 'auto_redirect_in_mobile': True}, 'Mobile'),
        ):
            with self.subTest(config=config), patch.dict(get_config().get('app'), config):
                home = self.client.get(reverse('index'), HTTP_USER_AGENT=user_agent)
                self.assertEqual(home.status_code, 200)
                self.assertNotContains(home, 'provider=wework')
                with patch.dict(get_config().get_dict('auth'), {'providers': ['oidc']}):
                    web = self.client.get(reverse('index'), HTTP_USER_AGENT=user_agent)
                    self.assertRedirects(web, f"{reverse('auth')}?next=serviceCenter", fetch_redirect_response=False)
                    form = self.client.get(reverse('changePassword'), HTTP_USER_AGENT=user_agent)
                    self.assertContains(form, 'id="changePasswordForm"')
                form = self.client.get(reverse('changePassword'), HTTP_USER_AGENT=user_agent)
                self.assertContains(form, 'id="changePasswordForm"')
