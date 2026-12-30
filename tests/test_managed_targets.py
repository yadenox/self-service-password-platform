import os
from copy import deepcopy
from unittest.mock import patch

import yaml
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.control import config_store
from apps.control.config_models import ManagedConfigVersion
from apps.control.permissions import bootstrap_roles, grant_role
from tests.test_managed_identity import directory_fixture
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.managed import describe_managed_fields, merge_overrides, validate_overrides
from utils.config.realms import use_realm


PREFIX = 'realms.staff.ldap.'
HOST = PREFIX + 'host'
PORT = PREFIX + 'port'
REPLICAS = PREFIX + 'read_hosts'
PASSWORD = PREFIX + 'login_password'
TARGETS = PREFIX + 'managed_targets'
ALT = 'alternate-staff.example.invalid'
NEXT = 'second-staff.example.invalid'
REPLICA_A = 'read-a-staff.example.invalid'
REPLICA_B = 'read-b-staff.example.invalid'
REPLICA_C = 'read-c-staff.example.invalid'
FIRST_PASSWORD = 'offline-first-target-secret'
SECOND_PASSWORD = 'offline-second-target-secret'
ENVIRON = {'APP_ENV': 'dev'}


def baseline_with_targets():
    config = ConfigManager()
    data = directory_fixture()
    ldap = data['realms']['staff']['ldap']
    # Keep the approved combinations distinct from the deployed connection.
    ldap['managed_targets'] = [
        {'host': ALT, 'port': 1636, 'read_hosts': [REPLICA_A, REPLICA_B]},
        {'host': NEXT, 'read_hosts': [REPLICA_C]},
    ]
    config._config = data
    return config


def first_target():
    return {HOST: ALT, PORT: 1636, REPLICAS: [REPLICA_A, REPLICA_B], PASSWORD: FIRST_PASSWORD}


def second_target():
    return {HOST: NEXT, PORT: 636, REPLICAS: [REPLICA_C], PASSWORD: SECOND_PASSWORD}


class ManagedTargetValidationTests(SimpleTestCase):
    def setUp(self):
        self.baseline = baseline_with_targets()

    def test_all_realms_can_edit_connections_but_not_the_deployment_allowlist(self):
        rows = {row['path']: row for row in describe_managed_fields(self.baseline)}
        for path in (HOST, PORT, REPLICAS, PREFIX + 'login_user', PREFIX + 'base_dn',
                     PREFIX + 'ad.tls.validate_hostname', 'realms.branch.ldap.host'):
            self.assertFalse(rows[path]['read_only'])
        self.assertTrue(rows[TARGETS]['read_only'])
        for path, value in ((TARGETS, []), (PREFIX + 'scope.allowed_ous', ['ou=outside,dc=other,dc=invalid'])):
            with self.subTest(path=path), self.assertRaises(ConfigurationError):
                merge_overrides(self.baseline, {path: value})

    def test_approved_rotation_is_valid_without_contacting_directory(self):
        with patch('utils.ldap.factory.LDAPFactory.create_adapter') as directory:
            updated, _ = validate_overrides(self.baseline, first_target(), ENVIRON)
        directory.assert_not_called()
        with use_realm('staff', config=updated):
            self.assertEqual(updated.get('ldap.host'), ALT)
            self.assertEqual(updated.get('ldap.port'), 1636)
            self.assertEqual(updated.get('ldap.read_hosts'), [REPLICA_A, REPLICA_B])
            self.assertEqual(updated.get('ldap.login_password'), FIRST_PASSWORD)
            self.assertEqual(updated.get('ldap.base_dn'), self.baseline.get('ldap.base_dn'))
        with use_realm('branch', config=updated):
            self.assertEqual(updated.get('ldap.host'), self.baseline.get('ldap.host'))
            self.assertEqual(updated.get('ldap.login_password'), self.baseline.get('ldap.login_password'))
        rows = {row['path']: row for row in describe_managed_fields(self.baseline, first_target())}
        self.assertIsNone(rows[PASSWORD]['value'])
        self.assertNotIn(FIRST_PASSWORD, repr(rows))

    def test_mixed_combinations_and_reordered_replicas_are_rejected(self):
        for updates in (
            {PORT: 636}, {HOST: 'unlisted.example.invalid'}, {REPLICAS: [REPLICA_A, REPLICA_C]},
            {REPLICAS: [REPLICA_B, REPLICA_A]}, {REPLICAS: []}, {HOST: 'ldaps://' + ALT}, {HOST: ALT + '.'},
        ):
            with self.subTest(update=updates), self.assertRaises(ConfigurationError) as raised:
                validate_overrides(self.baseline, {**first_target(), **updates}, ENVIRON)
            self.assertNotIn(FIRST_PASSWORD, str(raised.exception))

    def test_new_target_does_not_inherit_deployed_password(self):
        changes = first_target()
        changes.pop(PASSWORD)
        with self.assertRaises(ConfigurationError) as missing:
            validate_overrides(self.baseline, changes, ENVIRON)
        self.assertEqual(missing.exception.field, PASSWORD)
        with use_realm('staff', config=self.baseline):
            baseline_password = self.baseline.get('ldap.login_password')
        with self.assertRaises(ConfigurationError) as unchanged:
            validate_overrides(self.baseline, {**changes, PASSWORD: baseline_password}, ENVIRON)
        self.assertEqual(unchanged.exception.field, PASSWORD)
        self.assertNotIn(baseline_password, str(unchanged.exception))

    def test_opt_in_requires_verified_ldaps_even_in_development(self):
        ldap = self.baseline._config['realms']['staff']['ldap']
        for values in ({'use_ssl': False}, {'ad': {**ldap['ad'], 'tls': {'validate': 'none'}}},
                       {'ad': {**ldap['ad'], 'tls': {'validate_hostname': False}}}):
            with self.subTest(values=values), patch.dict(ldap, values), self.assertRaises(ConfigurationError) as raised:
                validate_overrides(self.baseline, first_target(), ENVIRON)
            self.assertEqual(raised.exception.field, TARGETS)

    def test_no_allowlist_accepts_new_targets_with_fresh_credentials_only(self):
        self.baseline._config['realms']['staff']['ldap'].pop('managed_targets')
        changes = first_target()
        updated, _ = validate_overrides(self.baseline, changes, ENVIRON)
        self.assertEqual(updated.get(HOST), ALT)
        for key, value in ((HOST, ALT), (PORT, 1636), (REPLICAS, [REPLICA_A]),
                           (PREFIX + 'login_user', 'new-user'), (PREFIX + 'domain', 'OTHER'),
                           (PREFIX + 'ad.tls.validate_hostname', False)):
            with self.subTest(key=key), self.assertRaises(ConfigurationError) as error:
                validate_overrides(self.baseline, {key: value}, ENVIRON)
            self.assertEqual(error.exception.field, PASSWORD)
        for key, value in ((HOST, 'ldap://unsafe.invalid'), (PORT, 0), (PORT, 65536),
                           (PREFIX + 'base_dn', 'invalid'), (PREFIX + 'type', 'missing'),
                           (PREFIX + 'user_dn_template', 'invalid'), (PREFIX + 'search_filter', '(broken')):
            with self.subTest(key=key), self.assertRaises(ConfigurationError):
                validate_overrides(self.baseline, {key: value, PASSWORD: FIRST_PASSWORD}, ENVIRON)

    def test_base_dn_scope_and_startup_checks_are_validated_together(self):
        base = 'ou=New,dc=example,dc=invalid'
        updated, runtime = validate_overrides(self.baseline, {
            PREFIX + 'base_dn': base, PREFIX + 'scope.allowed_ous': ['ou=IT,' + base],
            PREFIX + 'search_filter': '(&(objectClass=user)(sAMAccountName={}))',
            PREFIX + 'user_dn_template': 'cn={username},' + base,
            PREFIX + 'security.validate_permissions_on_startup': False,
        }, ENVIRON)
        self.assertEqual(updated.get(PREFIX + 'base_dn'), base)
        self.assertEqual(runtime['LDAP_STARTUP_CHECK_MODES']['staff'], 'disabled')

    def test_adapter_switch_accepts_new_settings_in_one_draft_and_renders_only_selected_type(self):
        from apps.control.config_yaml import dump_managed_yaml, parse_managed_yaml

        rows = describe_managed_fields(self.baseline)
        changes = parse_managed_yaml("""
realms:
  staff:
    ldap:
      type: openldap
      login_user: uid=readonly,ou=services,dc=example,dc=invalid
      openldap:
        authentication: simple
        tls:
          version: TLSv1.2
""", rows)
        changes[PASSWORD] = FIRST_PASSWORD
        updated, _ = validate_overrides(self.baseline, changes, ENVIRON)
        self.assertEqual(updated.get(PREFIX + 'type'), 'openldap')
        rows = describe_managed_fields(self.baseline, changes)
        doc = dump_managed_yaml(rows)
        ldap = yaml.safe_load(doc)['realms']['staff']['ldap']
        self.assertNotIn('ad', ldap)
        self.assertNotIn('domain', ldap)
        self.assertEqual(ldap['openldap']['tls']['version'], 'TLSv1.2')
        self.assertEqual(parse_managed_yaml(doc, rows), {})

    def test_startup_validates_deployment_combinations_without_connecting(self):
        ldap = self.baseline._config['realms']['staff']['ldap']
        invalid = (
            {'host': ALT}, [{'host': 'https://' + ALT}], [{'host': ALT, 'port': True}],
            [{'host': ALT, 'read_hosts': [ALT]}], [{'host': ALT, 'login_password': FIRST_PASSWORD}],
            [{'host': ALT}, {'host': ALT.upper(), 'port': 636, 'read_hosts': []}],
        )
        with patch('utils.ldap.factory.LDAPFactory.create_adapter') as directory:
            build_runtime_settings(self.baseline, ENVIRON)
            for entries in invalid:
                with self.subTest(entries=entries), patch.dict(ldap, {'managed_targets': entries}):
                    with self.assertRaises(ConfigurationError) as raised:
                        build_runtime_settings(self.baseline, ENVIRON)
                    self.assertEqual(raised.exception.field, TARGETS)
                    self.assertNotIn(FIRST_PASSWORD, str(raised.exception))
            with patch.dict(ldap, {'managed_targets': [], 'use_ssl': False}):
                build_runtime_settings(self.baseline, ENVIRON)
        directory.assert_not_called()


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
class ManagedTargetStoreTests(TestCase):
    def setUp(self):
        self.baseline = baseline_with_targets()
        self.enterContext(patch.dict(os.environ, ENVIRON, clear=True))
        self.enterContext(patch('utils.config.managed_runtime.get_yaml_baseline', return_value=self.baseline))
        bootstrap_roles()
        self.actor = get_user_model().objects.create_user('managed-target-fixture')
        grant_role(self.actor, 'system')

    def save(self, changes, *, version=0, draft=None, remove=()):
        result = config_store.save_draft(
            self.actor, changes, expected_version=version,
            draft_token=draft['token'] if draft else None, remove=remove,
        )
        return result['draft']

    def publish(self, draft, *, version=0):
        return config_store.publish(self.actor, expected_version=version, draft_token=draft['token'])

    def test_saved_draft_and_published_target_only_use_explicit_replacements(self):
        first = self.save(first_target())
        self.assertEqual(first['overrides'][PASSWORD], config_store.SECRET_MASK)
        reused = second_target()
        reused.pop(PASSWORD)
        with self.assertRaises(ConfigurationError):
            self.save(reused, draft=first)
        self.assertEqual(config_store.get_editor_state(self.actor)['draft'], first)

        self.assertEqual(self.publish(first), 1)
        with self.assertRaises(ConfigurationError):
            self.save(reused, version=1)
        second = self.save(second_target(), version=1)
        self.assertEqual(self.publish(second, version=1), 2)
        self.assertEqual(config_store.get_published_configuration().overrides, second_target())
        self.assertNotIn(SECOND_PASSWORD, ManagedConfigVersion.objects.first().encrypted_overrides)

    def test_return_to_deployment_requires_explicit_password_in_a_normal_draft(self):
        self.publish(self.save(first_target()))
        with self.assertRaises(ConfigurationError):
            self.save({}, version=1, remove=(HOST, PORT, REPLICAS, PASSWORD))
        restored = self.save({PASSWORD: 'offline-return-password'}, version=1, remove=(HOST, PORT, REPLICAS))
        with self.assertRaises(ConfigurationError):
            self.save({}, version=1, draft=restored, remove=(PASSWORD,))
        self.assertEqual(self.publish(restored, version=1), 2)
        self.assertEqual(config_store.get_published_configuration().overrides, {PASSWORD: 'offline-return-password'})

    def test_previous_approved_versions_and_deployment_can_still_be_restored(self):
        self.publish(self.save(first_target()))
        self.publish(self.save(second_target(), version=1), version=1)
        self.assertEqual(config_store.rollback(self.actor, 1, expected_version=2), 3)
        self.assertEqual(config_store.get_published_configuration().overrides, first_target())
        self.assertEqual(config_store.rescue_rollback(0, expected_version=3), 4)
        self.assertEqual(config_store.get_published_configuration().overrides, {})

    def test_unapproved_retired_target_cannot_be_restored(self):
        self.publish(self.save(first_target()))
        self.publish(self.save(second_target(), version=1), version=1)
        ldap = self.baseline._config['realms']['staff']['ldap']
        approved = deepcopy(ldap['managed_targets'])
        with patch.dict(ldap, {'managed_targets': approved[1:]}):
            with self.assertRaises(ConfigurationError):
                config_store.rollback(self.actor, 1, expected_version=2)
        self.assertEqual(config_store.get_published_version(), 2)

    def test_console_form_and_yaml_switch_use_a_separate_password_input(self):
        cache.clear()
        self.enterContext(patch('utils.config.config_manager._config_manager', self.baseline))
        console_password = 'offline-config-console-password'
        self.actor.set_password(console_password)
        self.actor.save(update_fields=['password'])
        client = Client(enforce_csrf_checks=True)
        login_url = reverse('console_login')
        client.get(login_url)
        response = client.post(login_url, {
            'username': self.actor.username, 'password': console_password,
            'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        })
        self.assertRedirects(response, reverse('console_home'))

        settings_url = reverse('console_settings')
        group = next(row['group'] for row in describe_managed_fields(self.baseline) if row['path'] == HOST)
        response = client.get(settings_url, {'group': group, 'mode': 'yaml'})
        self.assertContains(response, '部署批准的目录连接组合')
        self.assertContains(response, ALT)
        password_input = f'config-{PASSWORD}'
        self.assertContains(response, f'name="{password_input}"')
        self.assertNotIn('login_password', response.context['yaml_text'])
        fields = {
            'group': group, 'mode': 'yaml', 'expected_version': 0, 'draft_revision': '',
            'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
            'yaml_text': yaml.safe_dump({'realms': {'staff': {'ldap': {
                'host': ALT, 'port': 1636, 'read_hosts': [REPLICA_A, REPLICA_B],
            }}}}),
        }
        response = client.post(settings_url, {**fields, 'action': 'preview'})
        self.assertContains(response, '替换服务账号密码', status_code=400)
        self.assertIsNone(config_store.get_editor_state(self.actor)['draft'])

        response = client.post(settings_url, {**fields, 'action': 'preview', password_input: FIRST_PASSWORD})
        self.assertEqual(response.status_code, 200, response.context['error'])
        self.assertContains(response, ALT)
        self.assertNotContains(response, FIRST_PASSWORD)
        self.assertTrue(response.context['diff_is_preview'])
        response = client.post(settings_url, {**fields, 'action': 'save', password_input: FIRST_PASSWORD})
        self.assertEqual(response.status_code, 302)

        draft = config_store.get_editor_state(self.actor)['draft']
        fields.pop('yaml_text')
        response = client.post(settings_url, {
            **fields, 'action': 'publish', 'draft_revision': draft['token'], 'password': console_password,
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(config_store.get_published_configuration().overrides, first_target())

        response = client.post(settings_url, {
            'action': 'preview', 'group': group, 'expected_version': 1, 'draft_revision': '',
            'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
            f'config-{HOST}': NEXT, f'config-{PORT}': '636', f'config-{REPLICAS}': REPLICA_C,
            password_input: SECOND_PASSWORD,
        })
        self.assertContains(response, NEXT)
        self.assertNotContains(response, SECOND_PASSWORD)
        self.assertTrue(response.context['diff_is_preview'])
