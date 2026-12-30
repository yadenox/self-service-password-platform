from copy import deepcopy
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import authenticate, get_user_model
from django.test import TestCase, override_settings

from apps.control.directory_role_models import DirectoryConsolePrincipal, DirectoryRoleGrant
from apps.control.directory_roles import (
    DirectoryRoleError, directory_stable_id, grant_directory_role, has_access, is_directory_user,
    list_directory_roles, resolve_principal, revoke_directory_role, session_roles,
)
from apps.control.models import ControlIdentity
from apps.control.permissions import bootstrap_roles, grant_role, revoke_role, role_group_name, roles_for
from utils.config import get_config
from utils.ldap.errors import LDAPErrorCode, LDAPException


@override_settings(CONTROL_ENABLED=True, CONSOLE_MFA_REQUIRED=True)
class DirectoryRoleTests(TestCase):
    realm = 'staff'
    username = 'same-login-name'

    def setUp(self):
        self.stable = str(uuid4())
        self.group_stable = str(uuid4())
        config = get_config()
        data = deepcopy(config.to_dict())
        data['realms'] = {'staff': {'label': '员工'}, 'field': {'label': '外勤'}}
        self.enterContext(patch.object(config, '_config', data))
        self.user_lookup = self.enterContext(patch(
            'utils.ldap.directory_admin.resolve_user', return_value={'username': self.username, 'stable_id': self.stable},
        ))
        self.group_lookup = self.enterContext(patch('utils.ldap.directory_admin.resolve_group', return_value={
            'name': 'Fixture Admins', 'dn': 'cn=Fixture Admins,ou=Groups,dc=example,dc=invalid',
            'stable_id': self.group_stable,
        }))
        self.membership = self.enterContext(patch('utils.ldap.directory_admin.check_membership', return_value=set()))

    def grant(self, role='auditor', *, realm=None, subject='user'):
        return grant_directory_role(realm or self.realm, subject, 'fixture-directory-reference', role)[0]

    def test_grant_checks_live_subject_and_expected_stable_identity(self):
        with self.assertRaises(DirectoryRoleError):
            grant_directory_role('staff', 'user', self.username, 'system', expected_stable_id=str(uuid4()))
        with self.assertRaises(DirectoryRoleError):
            grant_directory_role('staff', 'user', self.username, 'tester')
        self.assertFalse(DirectoryRoleGrant.objects.exists())
        self.assertEqual(self.user_lookup.call_count, 1)

        first, created = grant_directory_role('staff', 'user', self.username, 'system', expected_stable_id=self.stable)
        self.assertTrue(created)
        second, created = grant_directory_role('staff', 'user', self.username, 'system')
        self.assertFalse(created)
        self.assertEqual((second.pk, second.revision), (first.pk, first.revision))

    def test_eligible_employee_read_does_not_create_a_shadow(self):
        self.grant()
        self.assertTrue(has_access(self.realm, self.username, self.stable))
        self.assertIsNone(resolve_principal(self.realm, self.username, self.stable))
        self.assertFalse(DirectoryConsolePrincipal.objects.exists())
        self.membership.assert_called_with(self.realm, self.username, self.stable, [])

    def test_shadow_is_independent_of_local_account_roles_and_password(self):
        local = get_user_model().objects.create_user(username=self.username, password='local-fixture-password')
        ControlIdentity.objects.create(user=local, realm=self.realm, stable_id=self.stable)
        bootstrap_roles()
        grant_role(local, 'system')
        self.grant('approver')
        shadow = resolve_principal(self.realm, self.username, self.stable, create=True)
        self.assertNotEqual(shadow.pk, local.pk)
        self.assertNotEqual(shadow.get_username(), self.username)
        self.assertTrue(is_directory_user(shadow))
        self.assertFalse(shadow.has_usable_password())
        self.assertIsNone(authenticate(username=shadow.get_username(), password='local-fixture-password'))
        self.assertEqual(directory_stable_id(shadow, self.realm), self.stable)
        self.assertIsNone(directory_stable_id(shadow, 'field'))
        self.assertEqual(roles_for(shadow), (False, {self.realm: frozenset({'approver'})}))
        self.assertEqual(roles_for(local), (True, {}))
        self.assertEqual(resolve_principal(self.realm, self.username, self.stable).pk, shadow.pk)

        with self.assertRaises(ValueError):
            grant_role(shadow, 'system')
        with self.assertRaises(ValueError):
            revoke_role(shadow, 'system')
        shadow.groups.set(local.groups.filter(name=role_group_name('system')))
        self.assertEqual(roles_for(shadow), (False, {self.realm: frozenset({'approver'})}))

    def test_realms_separate_same_stable_id_and_system_scope_is_global(self):
        self.grant('system')
        self.assertFalse(has_access('field', self.username, self.stable))
        first = resolve_principal('staff', self.username, self.stable, create=True)
        self.assertEqual(session_roles(first)[:2], (True, {}))
        self.grant('operator', realm='field')
        second = resolve_principal('field', self.username, self.stable, create=True)
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(session_roles(second)[:2], (False, {'field': frozenset({'operator'})}))
        self.assertEqual(list(list_directory_roles('field').values_list('role', flat=True)), ['operator'])

    def test_group_membership_is_rechecked_and_uses_the_stable_group_id(self):
        grant = self.grant('analyst', subject='group')
        self.assertFalse(has_access('staff', self.username, self.stable))
        self.membership.return_value = {self.group_stable}
        user = resolve_principal('staff', self.username, self.stable, create=True)
        self.membership.assert_called_with('staff', self.username, self.stable, [{
            'stable_id': grant.stable_id, 'name': grant.name, 'dn': grant.dn,
        }])
        self.assertEqual(session_roles(user)[:2], (False, {'staff': frozenset({'analyst'})}))
        self.membership.return_value = {str(uuid4())}
        self.assertEqual(session_roles(user), (False, {}, None))

    def test_revoke_and_regrant_do_not_revive_a_preexisting_session(self):
        grant = self.grant()
        user = resolve_principal(self.realm, self.username, self.stable, create=True)
        old_token = session_roles(user)[2]
        self.assertIsNotNone(old_token)
        self.assertFalse(revoke_directory_role('field', grant.pk))
        self.assertFalse(revoke_directory_role('staff', grant.pk, expected_revision=uuid4()))
        self.assertTrue(revoke_directory_role('staff', grant.pk, expected_revision=grant.revision))
        self.assertEqual(session_roles(user), (False, {}, None))
        new_grant = self.grant()
        self.assertNotEqual(new_grant.revision, grant.revision)
        self.assertNotEqual(session_roles(user)[2], old_token)

    def test_user_recreated_under_same_name_cannot_inherit_the_existing_grant(self):
        self.grant()
        original = resolve_principal(self.realm, self.username, self.stable, create=True)
        replacement = str(uuid4())
        self.assertIsNone(resolve_principal(self.realm, self.username, replacement, create=True))
        self.membership.side_effect = LDAPException(LDAPErrorCode.SEARCH_FAILED, 'fixture identity changed')
        self.assertEqual(session_roles(original), (False, {}, None))
        self.assertEqual(DirectoryConsolePrincipal.objects.count(), 1)

    def test_directory_failure_keeps_local_emergency_access_available(self):
        self.grant()
        shadow = resolve_principal(self.realm, self.username, self.stable, create=True)
        local = get_user_model().objects.create_user(username='local-emergency', password='local-emergency-fixture')
        bootstrap_roles()
        grant_role(local, 'system')
        for error in (LDAPErrorCode.ACCOUNT_DISABLED, LDAPErrorCode.ACCOUNT_LOCKED, LDAPErrorCode.SEARCH_FAILED):
            with self.subTest(error=error):
                self.membership.side_effect = LDAPException(error)
                self.assertEqual(session_roles(shadow), (False, {}, None))
        self.membership.reset_mock()
        self.assertEqual(roles_for(local), (True, {}))
        self.membership.assert_not_called()

    @override_settings(CONSOLE_MFA_REQUIRED=False)
    def test_disabled_console_mfa_blocks_directory_access_without_connecting(self):
        self.grant()
        self.assertFalse(has_access(self.realm, self.username, self.stable))
        self.assertIsNone(resolve_principal(self.realm, self.username, self.stable, create=True))
        self.membership.assert_not_called()
