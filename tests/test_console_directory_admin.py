import hashlib
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

import pyotp
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.control import directory_admin_actions as actions
from apps.control import mfa
from apps.control.audit_models import AuditEvent
from apps.control.directory_role_models import DirectoryConsolePrincipal, DirectoryRoleGrant
from apps.control.mfa_models import ConsoleMFA
from apps.control.permissions import SESSION_COOKIE, bootstrap_roles, grant_role
from utils.audit_logger import AuditPersistenceError
from utils.config import get_config
from utils.ldap import directory_admin
from utils.ldap.errors import LDAPErrorCode, LDAPException


@override_settings(CONTROL_ENABLED=True, CONSOLE_MFA_REQUIRED=True,
                   PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ConsoleDirectoryAdminTests(TestCase):
    password = 'fixture-only-console-password'
    identity = {'username': 'offline-admin', 'stable_id': '58119427-4835-4ab7-aa41-7eafbc7f2806'}
    group = {'name': 'offline-admins', 'dn': 'cn=offline-admins,ou=Groups,dc=example,dc=test',
             'stable_id': '1ebff384-088b-4131-86c3-3d942afd1567'}

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch.dict(get_config()._config, {'realms': {'staff': {}, 'field': {}}}))
        self.now = 1_820_000_000
        self.enterContext(patch.object(mfa, '_now', lambda: self.now))
        self.user_lookup = self.enterContext(patch.object(directory_admin, 'resolve_user', return_value=self.identity))
        self.enterContext(patch.object(directory_admin, 'resolve_group', return_value=self.group))
        self.memberships = self.enterContext(patch.object(directory_admin, 'check_membership', return_value=set()))
        bootstrap_roles()
        self.url = reverse('console_directory_roles')
        self.admin = get_user_model().objects.create_user('offline-local-admin', password=self.password)
        grant_role(self.admin, 'system')

    def _enroll_totp(self, user):
        factor, _ = ConsoleMFA.objects.get_or_create(user=user)
        totp = pyotp.TOTP('JBSWY3DPEHPK3PXP')
        factor.encrypted_secret = mfa._cipher(factor).encrypt(totp.secret.encode()).decode()
        factor.save(update_fields=['encrypted_secret'])
        return totp

    def _sign_in(self, user=None):
        user = user or self.admin
        totp = self._enroll_totp(user)
        client = Client(enforce_csrf_checks=True)
        login = reverse('console_login')
        client.get(login)
        response = self.post(client, login, username=user.username, password=self.password)
        self.assertRedirects(response, reverse('console_mfa_challenge'), fetch_redirect_response=False)
        self.now += 30
        response = self.post(client, response['Location'], code=totp.at(self.now))
        self.assertRedirects(response, reverse('console_home'), fetch_redirect_response=False)
        self.assertIn(SESSION_COOKIE, client.cookies)
        return client

    @staticmethod
    def post(client, url, **fields):
        return client.post(url, {**fields, 'csrfmiddlewaretoken': client.cookies['csrftoken'].value})

    @staticmethod
    def run_command(*args):
        output, errors = StringIO(), StringIO()
        call_command('console_directory', *args, stdout=output, stderr=errors)
        return output.getvalue().strip(), errors.getvalue()

    def test_web_requires_system_recent_mfa_and_csrf(self):
        self.assertRedirects(self.client.get(self.url), reverse('console_login'), fetch_redirect_response=False)
        operator = get_user_model().objects.create_user('offline-operator', password=self.password)
        grant_role(operator, 'operator', 'staff')
        self.assertEqual(self._sign_in(operator).get(self.url).status_code, 403)
        admin = self._sign_in()
        self.assertContains(admin.get(reverse('console_roles')), self.url)
        self.assertEqual(admin.post(self.url, {'action': 'grant_lookup'}).status_code, 403)
        self.now += 301
        self.assertEqual(admin.get(self.url).status_code, 403)

    def test_directory_table_searches_visible_fields_and_filters_grants(self):
        changes = DirectoryRoleGrant.objects.bulk_create([
            DirectoryRoleGrant(realm=realm, subject_type=subject, role=role, name='test-grant',
                               dn='cn=test-grant,ou=Sandbox,dc=example', stable_id=str(uuid4()))
            for realm, subject, role in (
                ('staff', 'group', 'operator'), ('field', 'group', 'operator'), ('staff', 'user', 'auditor'),
            )
        ])
        response = self._sign_in().get(self.url, {
            'q': 'OU=SANDBOX', 'realm': 'staff', 'subject_type': 'group', 'role': 'operator',
        })
        self.assertEqual([row.pk for row in response.context['page']], [changes[0].pk])
        self.assertNotContains(response, changes[0].stable_id)
        self.user_lookup.assert_not_called()

    def test_web_grant_accounts_only_after_same_browser_confirmation_and_recheck(self):
        admin = self._sign_in()
        second_browser = self._sign_in()
        lookup_fields = {'action': 'grant_lookup', 'realm': 'staff', 'subject_type': 'user',
                         'identifier': self.identity['username'], 'role': 'system'}
        response = self.post(admin, self.url, **lookup_fields)
        self.assertContains(response, self.identity['username'])
        self.assertNotContains(response, self.identity['stable_id'])
        self.assertIn('no-store', response['Cache-Control'])
        token = response.context['confirmation']['token']
        self.assertFalse(DirectoryRoleGrant.objects.exists())
        self.assertEqual(self.post(second_browser, self.url, action='confirm', confirmation=token).status_code, 400)

        self.user_lookup.return_value = {**self.identity, 'stable_id': str(uuid4())}
        self.assertEqual(self.post(admin, self.url, action='confirm', confirmation=token).status_code, 400)
        self.assertFalse(DirectoryRoleGrant.objects.exists())

        self.user_lookup.return_value = self.identity
        token = self.post(admin, self.url, **lookup_fields).context['confirmation']['token']
        self.assertRedirects(self.post(admin, self.url, action='confirm', confirmation=token), self.url)
        self.assertEqual(DirectoryRoleGrant.objects.get().stable_id, self.identity['stable_id'])
        self.assertFalse(DirectoryConsolePrincipal.objects.exists())
        self.assertEqual(self.post(admin, self.url, action='confirm', confirmation=token).status_code, 400)

    def test_web_revoke_checks_realm_and_revision_and_works_without_ldap(self):
        self.run_command('grant', 'group', self.group['dn'], 'operator', '--realm', 'staff')
        grant = DirectoryRoleGrant.objects.get()
        admin = self._sign_in()
        fields = {'action': 'revoke_lookup', 'grant_id': grant.pk, 'realm': 'staff'}
        denied = self.post(admin, self.url, **{**fields, 'realm': 'field'})
        self.assertEqual(denied.status_code, 400)
        token = self.post(admin, self.url, **fields).context['confirmation']['token']
        DirectoryRoleGrant.objects.filter(pk=grant.pk).update(revision=uuid4())
        self.assertEqual(self.post(admin, self.url, action='confirm', confirmation=token).status_code, 400)
        self.user_lookup.side_effect = AssertionError('Revocation must not require directory reads')
        self.memberships.side_effect = AssertionError('Revocation must not require group reads')
        token = self.post(admin, self.url, **fields).context['confirmation']['token']
        self.assertRedirects(self.post(admin, self.url, action='confirm', confirmation=token), self.url)
        self.assertFalse(DirectoryRoleGrant.objects.exists())

    def test_web_group_member_activation_is_separate_and_no_store(self):
        self.run_command('grant', 'group', self.group['name'], 'operator')
        admin = self._sign_in()
        fields = {'action': 'activation_lookup', 'realm': 'staff', 'identifier': self.identity['username']}
        token = self.post(admin, self.url, **fields).context['confirmation']['token']
        self.assertEqual(self.post(admin, self.url, action='confirm', confirmation=token).status_code, 400)
        self.assertFalse(DirectoryConsolePrincipal.objects.exists())
        self.memberships.return_value = {self.group['stable_id']}
        token = self.post(admin, self.url, **fields).context['confirmation']['token']
        issued = self.post(admin, self.url, action='confirm', confirmation=token)
        self.assertEqual(issued.status_code, 200)
        self.assertIn('no-store', issued['Cache-Control'])
        code = issued.context['activation_code']
        self.assertRegex(code, r'^[A-Za-z0-9_-]{43}$')
        self.assertNotContains(admin.get(self.url), code)
        self.assertNotIn(code, str(list(AuditEvent.objects.values())))
        shadow = DirectoryConsolePrincipal.objects.get().user
        self.assertNotEqual(ConsoleMFA.objects.get(user=shadow).activation_digest, code)

    def test_cli_requires_matching_stable_id_and_never_issues_code_on_grant(self):
        stable_hash = hashlib.sha256(self.identity['stable_id'].encode()).hexdigest()
        arguments = ('grant', 'user', self.identity['username'], 'system', '--expected-id-sha256', stable_hash)
        self.user_lookup.side_effect = [self.identity, {**self.identity, 'stable_id': str(uuid4())}]
        with self.assertRaises(CommandError):
            self.run_command(*arguments)
        self.assertFalse(DirectoryRoleGrant.objects.exists())
        self.user_lookup.side_effect = None
        output, errors = self.run_command(*arguments)
        grant = DirectoryRoleGrant.objects.get()
        self.assertIn(str(grant.pk), output)
        self.assertEqual(errors, '')
        self.assertFalse(ConsoleMFA.objects.exists())
        listing, _ = self.run_command('list')
        self.assertIn(f'{grant.pk}\tstaff\tuser\t{self.identity["username"]}\tsystem', listing)

    def test_cli_group_member_activation_reset_and_revoke_sessions_have_distinct_effects(self):
        self.run_command('grant', 'group', self.group['name'], 'operator')
        self.memberships.return_value = {self.group['stable_id']}
        code, errors = self.run_command('activate', self.identity['username'])
        self.assertRegex(code, r'^[A-Za-z0-9_-]{43}$')
        self.assertNotIn(code, errors)
        user = DirectoryConsolePrincipal.objects.get().user
        self.assertFalse(user.has_usable_password())
        self._enroll_totp(user)
        epoch = mfa.console_mfa_epoch(user)
        self.run_command('revoke-sessions', self.identity['username'])
        self.assertNotEqual(mfa.console_mfa_epoch(user), epoch)
        self.assertTrue(mfa.console_mfa_enrolled(user))
        self.memberships.return_value = set()
        with self.assertRaises(CommandError):
            self.run_command('reset', self.identity['username'])
        self.assertTrue(mfa.console_mfa_enrolled(user))
        self.memberships.return_value = {self.group['stable_id']}
        new_code, _ = self.run_command('reset', self.identity['username'])
        self.assertRegex(new_code, r'^[A-Za-z0-9_-]{43}$')
        self.assertNotEqual(code, new_code)
        self.assertFalse(mfa.console_mfa_enrolled(user))
        self.assertEqual(DirectoryRoleGrant.objects.count(), 1)

    def test_shadow_cannot_be_changed_through_local_commands(self):
        self.run_command('grant', 'user', self.identity['username'], 'system')
        self.run_command('activate', self.identity['username'])
        user = DirectoryConsolePrincipal.objects.get().user
        for cmd in (
            ('console_user', user.username),
            ('console_roles', '--grant', user.username, '--role', 'operator', '--realm', 'staff'),
            ('console_bind', user.username, 'staff', '--directory-user', self.identity['username']),
        ):
            with self.subTest(cmd=cmd[0]), self.assertRaises(CommandError):
                call_command(*cmd, stdout=StringIO(), stderr=StringIO())
        self.assertFalse(user.groups.exists())
        with self.assertRaises(actions.DirectoryAdminActionError):
            actions.grant_role('staff', 'user', self.identity['username'], 'operator', actor=user,
                               expected_stable_id=self.identity['stable_id'])

    def test_audit_persistence_failure_reverts_cli_grant_and_ldap_error_is_redacted(self):
        with patch.object(actions, '_audit', side_effect=AuditPersistenceError):
            with self.assertRaises(CommandError):
                self.run_command('grant', 'user', self.identity['username'], 'system')
        self.assertFalse(DirectoryRoleGrant.objects.exists())
        self.user_lookup.side_effect = LDAPException(LDAPErrorCode.SEARCH_FAILED, 'internal-debug-marker')
        with self.assertRaises(CommandError) as error:
            self.run_command('grant', 'user', self.identity['username'], 'system')
        self.assertNotIn('internal-debug-marker', str(error.exception))
