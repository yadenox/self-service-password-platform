"""Office OAuth to password operations with synthetic HTTP and LDAP transport."""

from base64 import b64decode
from hashlib import sha1
from itertools import product
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID

from django.conf import settings
from django.core.cache import cache
from django.test import Client, SimpleTestCase, override_settings
from django.urls import reverse
from ldap3 import MODIFY_DELETE, MODIFY_REPLACE

from apps.password_manager.response_handler import SessionManager
from tests.office_fixtures import APPS, EMAIL, USERNAME, office_http
from utils.config import get_config
from utils.storage.memorystorage import MemoryStorage


BASE_DN = 'dc=sspp,dc=invalid'
POLICY_DN = f'cn=fixture-policy,ou=policies,{BASE_DN}'
STABLE_ID = UUID('8413dc55-3199-4e5f-b247-e0d9b05ce7de')
DIRECTORY_NAME = USERNAME.title()
PASSWORD = '  Office!Test982  '


def directory_entry(dn, **attributes):
    return SimpleNamespace(
        entry_dn=dn,
        entry_attributes_as_dict={key: [value] for key, value in attributes.items()},
        entry_raw_attributes={
            key: [value if isinstance(value, bytes) else str(value).encode()]
            for key, value in attributes.items()
        },
    )


class DirectoryTransport:
    """Simulate one directory entry and its lock state at the ldap3 connection boundary."""

    def __init__(self, directory_type):
        self.is_ad = directory_type == 'ad'
        self.username_attribute = 'sAMAccountName' if self.is_ad else 'uid'
        self.dn = f'{"cn" if self.is_ad else "uid"}={DIRECTORY_NAME},ou=employees,{BASE_DN}'
        self.lock_attribute = 'lockoutTime' if self.is_ad else 'pwdAccountLockedTime'
        self.locked = True
        self.search_attributes = []
        self.modify = Mock(side_effect=self.apply_modify)

    def employee(self):
        if self.is_ad:
            return directory_entry(self.dn, **{
                'sAMAccountName': DIRECTORY_NAME,
                'mail': EMAIL,
                'objectGUID': STABLE_ID.bytes_le,
                'userAccountControl': 512,
                'msDS-User-Account-Control-Computed': 16 if self.locked else 0,
                'msDS-UserPasswordExpiryTimeComputed': 2**63 - 1,
                'lockoutTime': 134000000000000000 if self.locked else 0,
            })

        attributes = {'uid': DIRECTORY_NAME, 'mail': EMAIL, 'entryUUID': str(STABLE_ID), 'pwdPolicySubentry': POLICY_DN}
        if self.locked:
            attributes[self.lock_attribute] = '20260101000000Z'
        return directory_entry(self.dn, **attributes)

    def connect(self, _server, *, read_only, **_kwargs):
        connection = Mock(bound=True, socket=None, result={'result': 0}, response=[])
        connection.bind.return_value = True
        connection.modify = Mock(side_effect=AssertionError('Unexpected write on a read-only connection')) if read_only else self.modify

        def search(base, search_filter, *, attributes, **_search_options):
            if base == POLICY_DN and not self.is_ad:
                assert search_filter == '(objectClass=pwdPolicy)'
                connection.entries = [directory_entry(POLICY_DN, pwdMaxAge=0)]
                return True
            assert base == BASE_DN
            assert f'({self.username_attribute}={USERNAME})'.casefold() in search_filter.casefold()
            self.search_attributes.append(tuple(attributes))
            connection.entries = [self.employee()]
            return True

        connection.search.side_effect = search
        return connection

    def apply_modify(self, *, dn, changes, **_kwargs):
        assert dn == (f'<GUID={STABLE_ID}>' if self.is_ad else self.dn)
        if self.lock_attribute in changes:
            self.locked = False
        return True


@override_settings(APPROVALS_ENABLED=False, CONTROL_ENABLED=False)
class OfficeDirectoryMatrixTests(SimpleTestCase):
    def test_office_login_status_reset_and_independent_unlock(self):
        self.addCleanup(cache.clear)
        for provider, directory_type in product(APPS, ('ad', 'openldap')):
            with self.subTest(provider=provider, directory=directory_type):
                cache.clear()
                self.exercise_provider_directory(provider, directory_type)

    def exercise_provider_directory(self, provider, directory_type):
        browser = Client(enforce_csrf_checks=True)
        directory = DirectoryTransport(directory_type)
        config = get_config()
        ldap_config = {
            'type': directory_type,
            'host': 'matrix-directory.invalid',
            'domain': 'sspp.invalid',
            'base_dn': BASE_DN,
            'login_user': 'cn=fixture-service,ou=system,dc=sspp,dc=invalid',
            'login_password': 'fixture-service-password',
        }
        http_disabled = AssertionError('Unexpected HTTP call outside the OAuth callback')
        other_directory = 'openldap' if directory.is_ad else 'ad'
        with (
            patch.dict(config._config, {
                'auth': {**config.get_dict('auth'), 'provider': provider, 'providers': [provider]},
                'oauth_providers': {provider: APPS[provider]},
                'ldap': ldap_config,
            }),
            patch('utils.storage.memorystorage._global_token_storage', MemoryStorage()),
            patch('requests.sessions.Session.send', autospec=True, side_effect=http_disabled) as transport,
            patch(f'utils.ldap.{directory_type}_adapter.Connection', side_effect=directory.connect),
            patch(f'utils.ldap.{other_directory}_adapter.Connection', side_effect=AssertionError('Wrong directory adapter')),
        ):
            reset_form, callback_path, callback_query = self.authorize(browser, transport, provider, 'resetPassword')
            self.assertTrue(any('mail' in attributes for attributes in directory.search_attributes))
            self.assert_account_status(browser, locked=True)
            reset_fields = {**reset_form, 'new_password': PASSWORD, 'confirm_password': PASSWORD}
            self.assert_written(self.post(browser, 'api_reset_password', reset_fields))
            self.assertEqual(directory.modify.call_count, 2)
            password_write, followup_unlock = [call.kwargs for call in directory.modify.call_args_list]
            self.assert_password_write(directory, password_write)
            self.assert_unlock_write(directory, followup_unlock)
            self.assertFalse(directory.locked)

            self.assertFalse(self.post(browser, 'api_reset_password', reset_fields)['success'])
            self.assertFalse(self.post(browser, 'api_unlock_account', reset_form)['success'])
            prior_http_calls = transport.call_count
            replay = browser.get(callback_path, callback_query)
            self.assertEqual(replay.status_code, 302)
            self.assertEqual(urlsplit(replay.headers['Location']).path, reverse('messages'))
            self.assertEqual(transport.call_count, prior_http_calls)
            self.assertEqual(directory.modify.call_count, 2)

            # A new lock after the reset exercises a separate unlock write with a new grant.
            directory.locked = True
            unlock_form, _, _ = self.authorize(browser, transport, provider, 'unlockAccount')
            self.assertNotEqual(unlock_form['code'], reset_form['code'])
            self.assert_account_status(browser, locked=True)
            self.assert_written(self.post(browser, 'api_unlock_account', unlock_form))
            self.assert_unlock_write(directory, directory.modify.call_args.kwargs)
            self.assertFalse(directory.locked)
            self.assertFalse(self.post(browser, 'api_unlock_account', unlock_form)['success'])
            self.assert_account_status(browser, locked=False)
            self.assertEqual(directory.modify.call_count, 3)

    def authorize(self, browser, transport, provider, page):
        start = browser.get(reverse('auth'), {'provider': provider, 'next': page})
        self.assertEqual(start.status_code, 200)
        oauth = start.context['oauth_config']
        self.assertEqual(oauth['provider_type'], provider)
        upstream_code = f'fixture-upstream-{provider}-{page}'
        callback = urlsplit(oauth['redirect_url'])
        query = dict(parse_qsl(callback.query)) | {'state': oauth['state'], 'code': upstream_code}
        previous = transport.side_effect
        http_calls = transport.call_count
        transport.side_effect = office_http(provider, upstream_code, EMAIL, True, oauth['redirect_url'])
        try:
            result = browser.get(callback.path, query)
        finally:
            transport.side_effect = previous
        self.assertGreater(transport.call_count, http_calls)
        self.assertRedirects(result, reverse(page), fetch_redirect_response=False)
        self.assertNotIn(upstream_code, result.headers['Location'])

        grant = browser.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        self.assertEqual((grant['provider'], grant['stable_id']), (provider, str(STABLE_ID)))
        form = browser.get(result.headers['Location'])
        self.assertNotContains(form, upstream_code)
        self.assertEqual(form.context['username'], DIRECTORY_NAME)
        self.assertEqual(form.context['code'], grant['code'])
        self.assertNotEqual(form.context['code'], upstream_code)
        return {'username': form.context['username'], 'code': form.context['code']}, callback.path, query

    @staticmethod
    def post(browser, name, fields):
        token = browser.cookies[settings.CSRF_COOKIE_NAME].value
        return browser.post(reverse(name), fields, HTTP_X_CSRFTOKEN=token).json()

    def assert_account_status(self, browser, *, locked):
        status = browser.get(reverse('api_account_status')).json()
        self.assertTrue(status['success'], status)
        self.assertIs(status['data']['locked'], locked)
        self.assertIs(status['data']['password_expiry_known'], True)
        self.assertIs(status['data']['directory_read_only'], False)

    def assert_written(self, result):
        self.assertTrue(result['success'], result)
        self.assertTrue(result['data']['authorization_consumed'])
        self.assertEqual(result['data']['unlock_status'], 'unlocked')

    def assert_password_write(self, directory, write):
        if directory.is_ad:
            self.assertEqual(write['changes'], {'unicodePwd': [(MODIFY_REPLACE, [f'"{PASSWORD}"'.encode('utf-16-le')])]})
        else:
            action, values = write['changes']['userPassword'][0]
            self.assertEqual(action, MODIFY_REPLACE)
            self.assertTrue(values[0].startswith('{SSHA}'))
            encoded = b64decode(values[0].removeprefix('{SSHA}'), validate=True)
            digest, salt = encoded[:20], encoded[20:]
            self.assertTrue(salt)
            self.assertEqual(digest, sha1(PASSWORD.encode() + salt).digest())
            self.assert_entry_uuid_guard(write)

    def assert_unlock_write(self, directory, write):
        if directory.is_ad:
            self.assertEqual(write['changes'], {'lockoutTime': [(MODIFY_REPLACE, [0])]})
        else:
            self.assertEqual(write['changes'], {'pwdAccountLockedTime': [(MODIFY_DELETE, [])]})
            self.assert_entry_uuid_guard(write)

    def assert_entry_uuid_guard(self, write):
        control, = write['controls']
        self.assertEqual(str(control['controlType']), '1.3.6.1.1.12')
        self.assertTrue(control['criticality'])
        self.assertIn(str(STABLE_ID).encode(), control['controlValue'].asOctets())
