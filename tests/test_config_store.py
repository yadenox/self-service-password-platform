import json
import os
from copy import deepcopy
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.test import TestCase, override_settings

from apps.control import config_store as store
from apps.control.audit_models import AuditEvent
from apps.control.config_models import ManagedConfigDraft, ManagedConfigVersion
from apps.control.permissions import bootstrap_roles, grant_role, revoke_role
from utils.audit_logger import AuditPersistenceError
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
class ManagedConfigStoreTests(TestCase):
    def setUp(self):
        self.baseline = ConfigManager()
        self.baseline._config = deepcopy(get_config().to_dict())
        self.baseline._config["control"].update(enabled=True, database={"engine": "sqlite", "name": "test-control.sqlite3"})
        self.enterContext(patch.dict(os.environ, {"APP_ENV": "dev"}, clear=True))
        self.enterContext(patch("utils.config.managed_runtime.get_yaml_baseline", return_value=self.baseline))
        bootstrap_roles()
        self.operator = self._create_user("settings-operator", system=True)
        self.other = self._create_user("settings-other", system=True)

    def _create_user(self, name, *, system=False, **attributes):
        user = get_user_model().objects.create_user(username=name, **attributes)
        if system:
            grant_role(user, "system")
        return user

    def _save(self, changes, *, current=0, token=None):
        return store.save_draft(self.operator, changes, expected_version=current, draft_token=token)["draft"]

    def _publish(self, changes, *, current=0):
        draft = self._save(changes, current=current)
        return store.publish(self.operator, expected_version=current, draft_token=draft["token"])

    def test_edit_providers_keeps_directory_login_across_editors_and_realms(self):
        from apps.control.config_forms import ManagedSettingsForm
        from apps.control.config_yaml import parse_managed_yaml
        from utils.config.managed import describe_managed_fields, safe_diff

        base = self.baseline._config
        base['auth'].update(providers=[], provider='')
        base['auth'].pop('directory_login', None)
        base['oauth_providers']['wework'].update(corp_id='ww1234567890123456', agent_id=1000001, agent_secret='fixture')
        for multi in (False, True):
            if multi:
                base['realms'] = {name: {'ldap': base['ldap'], 'providers': [],
                                         'oauth_providers': base['oauth_providers']} for name in ('east', 'west')}
            scope = base['realms']['west'] if multi else base['auth']
            prefix = 'realms.west.' if multi else 'auth.'
            for enabled in (True, False):
                scope['providers'] = [] if enabled else ['wework']
                selected = ['wework'] if enabled else []
                providers = prefix + 'providers'
                directory = prefix + 'directory_login'
                rows = [row for row in describe_managed_fields(base) if row['path'] in (providers, directory)]
                form = ManagedSettingsForm(rows, {'config-' + providers: ''.join(selected),
                                                  'config-' + directory: str(enabled)})
                self.assertTrue(form.is_valid(), form.errors)
                yml = {'providers': selected, 'directory_login': enabled}
                parsed = parse_managed_yaml(json.dumps({'realms': {'west': yml}} if multi else {'auth': yml}), rows)
                self.assertEqual(parsed, form.changes())
                if enabled:
                    preview = store.preview_draft(self.operator, parsed, expected_version=0)
                else:
                    for edit in (parsed, {providers: []}):
                        with self.assertRaisesRegex(ConfigurationError, "请保留至少一种员工登录方式"):
                            store.preview_draft(self.operator, edit, expected_version=0)
                        with self.assertRaisesRegex(ConfigurationError, "请保留至少一种员工登录方式"):
                            self._save(edit)
                    self.assertEqual(store.get_published_version(), 0)
                    preview = store.preview_draft(self.operator, {providers: [], directory: True}, expected_version=0)
                self.assertIs(preview['overrides'][directory], True)
                self.assertEqual({row['path'] for row in preview['diff']}, {directory, providers})
                explicit = store.preview_draft(self.operator, {providers: selected, directory: not enabled},
                                               expected_version=0)
                self.assertIs(explicit['overrides'][directory], not enabled)
                derived = {row['path']: row for row in safe_diff(base, {}, {providers: selected})}
                self.assertIs(derived[directory]['before'], enabled)
                self.assertIs(derived[directory]['after'], not enabled)

    def test_dormant_realm_is_preserved_but_cannot_lose_login_after_activation(self):
        base = self.baseline._config
        base['auth'].update(provider='', providers=[])
        base['realms'] = {name: {'ldap': base['ldap'], 'providers': [], 'directory_login': name == 'west'}
                          for name in ('east', 'west')}
        self._publish({'app.title': 'Updated'})
        self._publish({'realms.east.directory_login': True}, current=1)
        with self.assertRaisesRegex(ConfigurationError, 'realms.east.providers'):
            store.rollback(self.operator, 1, expected_version=2)
        with self.assertRaisesRegex(ConfigurationError, 'realms.east.providers'):
            store.rescue_rollback(1, expected_version=2)
        with self.assertRaisesRegex(ConfigurationError, 'realms.east.providers'):
            self._save({'realms.east.directory_login': False}, current=2)
        self.assertEqual(store.get_published_version(), 2)

    def test_publish_and_rollback_recheck_available_employee_login(self):
        auth = self.baseline._config['auth']
        auth.update(provider='', providers=['wework'], directory_login=True)
        self.baseline._config['oauth_providers']['wework'].update(
            corp_id='ww1234567890123456', agent_id=1000001, agent_secret='fixture')
        draft = self._save({'auth.directory_login': False})
        auth['providers'] = []
        with self.assertRaisesRegex(ConfigurationError, '请保留至少一种员工登录方式'):
            store.publish(self.operator, expected_version=0, draft_token=draft['token'])
        self.assertEqual(store.get_published_version(), 0)
        auth['providers'] = ['wework']
        store.publish(self.operator, expected_version=0, draft_token=draft['token'])
        self._publish({'auth.directory_login': True}, current=1)
        auth['providers'] = []
        with self.assertRaisesRegex(ConfigurationError, '请保留至少一种员工登录方式'):
            store.rollback(self.operator, 1, expected_version=2)
        self.assertEqual(store.get_published_version(), 2)

    def test_published_directory_pin_can_be_removed_without_repinning(self):
        from utils.config.managed import merge_overrides

        base = self.baseline._config
        base['auth'].update(providers=[], provider='')
        base['auth'].pop('directory_login', None)
        base['oauth_providers']['wework'].update(corp_id='ww1234567890123456', agent_id=1000001,
                                                agent_secret='fixture')
        self._publish({'auth.providers': ['wework']})
        overrides = store.get_editor_state(self.operator)['active_overrides']
        self.assertTrue(merge_overrides(base, overrides).directory_login_enabled())
        preview = store.preview_draft(self.operator, {}, expected_version=1, remove=['auth.directory_login'])
        self.assertNotIn('auth.directory_login', preview['overrides'])
        self.assertEqual(preview['diff'][0]['source_note'], '沿用部署配置')
        self.assertIs(preview['diff'][0]['after'], False)

    def test_switch_and_system_role_are_required(self):
        self.assertEqual(store.get_editor_state(self.operator)["active_version"], 0)
        self.assertIsNone(store.get_published_configuration())
        local_superuser = self._create_user("local-superuser", is_superuser=True)
        grant_role(local_superuser, "operator", "default")
        with self.assertRaises(store.ConfigStoreAccessError):
            store.get_editor_state(local_superuser)
        with self.settings(SSPP_MANAGED_CONFIG=False), self.assertRaises(store.ConfigStoreAccessError):
            self._save({"app.title": "Changed"})
        with self.settings(CONTROL_ENABLED=False), self.assertRaises(store.ConfigStoreAccessError):
            store.rescue_rollback(0, expected_version=0)
        revoke_role(self.operator, "system")
        with self.assertRaises(store.ConfigStoreAccessError):
            store.history(self.operator)
        self.assertFalse(ManagedConfigDraft.objects.exists())

    def test_drafts_are_private_and_tokens_detect_edits_and_stale_base(self):
        first = self._save({"app.title": "Office"})
        self.assertIsNone(store.get_editor_state(self.other)["draft"])
        with self.assertRaises(store.ConfigStoreConflict):
            store.publish(self.other, expected_version=0, draft_token=first["token"])
        updated = self._save({"branding.name": "Employee Help"}, token=first["token"])
        self.assertNotEqual(first["token"], updated["token"])
        self.assertEqual(updated["overrides"], {"app.title": "Office", "branding.name": "Employee Help"})
        with self.assertRaises(store.ConfigStoreConflict):
            self._save({"app.title": "Lost update"}, token=first["token"])
        latest = store.save_draft(self.other, {"app.title": "Other Site"}, expected_version=0)["draft"]
        self.assertEqual(store.publish(self.other, expected_version=0, draft_token=latest["token"]), 1)
        with self.assertRaises(store.ConfigStoreConflict):
            store.publish(self.operator, expected_version=0, draft_token=updated["token"])
        with self.assertRaises(store.ConfigStoreConflict):
            self._save({"app.title": "Stale"}, current=1, token=updated["token"])
        store.discard_draft(self.operator, draft_token=updated["token"])
        self.assertIsNone(store.get_editor_state(self.operator)["draft"])

    def test_secret_is_encrypted_and_diff_only_records_presence(self):
        path = "oauth_providers.wework.agent_secret"
        new_secret = "synthetic-test-values-are-never-present-in-the-console"
        draft = self._save({path: new_secret, "app.title": "Office"})
        self.assertEqual(draft["overrides"][path], store.SECRET_MASK)
        self.assertNotIn(new_secret, ManagedConfigDraft.objects.get(user=self.operator).encrypted_overrides)
        preview = store.preview_draft(self.operator, {"app.title": "Preview"}, expected_version=0, draft_token=draft["token"])
        self.assertEqual(preview["overrides"]["app.title"], "Preview")
        self.assertEqual(store.get_editor_state(self.operator)["draft"], draft)
        self.assertEqual(store.publish(self.operator, expected_version=0, draft_token=draft["token"]), 1)
        loaded = store.get_published_configuration()
        self.assertEqual(loaded.overrides[path], new_secret)
        self.assertNotIn(new_secret, repr(loaded))
        self.assertNotIn(new_secret, ManagedConfigVersion.objects.get().encrypted_overrides)
        diff = {row["path"]: row for row in store.diff(self.operator, 0, 1)}
        self.assertTrue(diff[path]["secret"])
        self.assertEqual((diff[path]["before"], diff[path]["after"]), ("已配置", "已配置"))
        self.assertNotIn(new_secret, repr(store.history(self.operator)))
        self.assertNotIn(new_secret, repr(list(AuditEvent.objects.values())))
        kept = self._save({path: store.SECRET_MASK}, current=1)
        self.assertEqual(store.publish(self.operator, expected_version=1, draft_token=kept["token"]), 2)
        self.assertEqual(store.get_published_configuration().overrides[path], new_secret)

    def test_rollback_creates_versions_and_revalidates_yaml(self):
        self.assertEqual(self._publish({"app.title": "Office"}), 1)
        self.assertEqual(self._publish({"app.title": "Portal"}, current=1), 2)
        self.assertEqual(store.rollback(self.operator, 1, expected_version=2), 3)
        self.assertEqual(store.get_published_configuration().overrides, {"app.title": "Office"})
        self.assertEqual(store.rollback(self.operator, 0, expected_version=3), 4)
        self.assertEqual(store.get_editor_state(self.operator)["active_source"], "yaml")
        self.assertEqual(store.get_published_configuration().overrides, {})
        rows = store.history(self.operator)
        self.assertEqual([(row["version"], row["previous_version"], row["restored_from"]) for row in rows],
                         [(4, 3, 0), (3, 2, 1), (2, 1, None), (1, 0, None)])
        self.baseline._config["ldap"]["host"] = ""
        with self.assertRaises(ConfigurationError):
            store.rollback(self.operator, 1, expected_version=4)
        self.assertEqual(store.get_published_version(), 4)

    def test_invalid_patch_does_not_change_saved_draft(self):
        draft = self._save({"app.title": "Office"})
        with self.assertRaises(ConfigurationError):
            self._save({"password_policy.min_length": 200, "password_policy.max_length": 16}, token=draft["token"])
        with self.assertRaises(ConfigurationError):
            self._save({"app.secret_key": "blocked"}, token=draft["token"])
        self.assertEqual(store.get_editor_state(self.operator)["draft"], draft)
        self.baseline._config["ldap"]["host"] = ""
        with self.assertRaises(ConfigurationError):
            store.publish(self.operator, expected_version=0, draft_token=draft["token"])
        self.assertEqual(store.get_published_version(), 0)

    def test_audit_failure_preserves_draft_and_release_head(self):
        draft = self._save({"app.title": "Office"})
        with patch.object(AuditEvent.objects, "create", side_effect=DatabaseError):
            with self.assertRaises(AuditPersistenceError):
                self._save({"app.title": "Not saved"}, token=draft["token"])
            with self.assertRaises(AuditPersistenceError):
                store.publish(self.operator, expected_version=0, draft_token=draft["token"])
        self.assertEqual(store.get_editor_state(self.operator)["draft"], draft)
        self.assertFalse(ManagedConfigVersion.objects.exists())
        self.assertEqual(store.publish(self.operator, expected_version=0, draft_token=draft["token"]), 1)
        with patch.object(AuditEvent.objects, "create", side_effect=DatabaseError), self.assertRaises(AuditPersistenceError):
            store.rescue_rollback(0, expected_version=1)
        self.assertEqual(store.get_published_version(), 1)

    def test_ciphertext_cannot_be_swapped_and_rescue_recovers_without_reading_head(self):
        self._publish({"app.title": "Office"})
        self._publish({"app.title": "Portal"}, current=1)
        older = ManagedConfigVersion.objects.get(pk=1)
        ManagedConfigVersion.objects.filter(pk=2).update(encrypted_overrides=older.encrypted_overrides)
        with self.assertRaises(store.ConfigStoreIntegrityError):
            store.get_published_configuration()
        with self.assertRaises(store.ConfigStoreConflict):
            store.rescue_rollback(0, expected_version=1)
        self.assertEqual(store.rescue_rollback(0, expected_version=2), 3)
        self.assertEqual(store.get_published_configuration().overrides, {})
        with self.settings(SECRET_KEY="different-offline-key"), self.assertRaises(store.ConfigStoreIntegrityError):
            store.get_published_configuration()

    def test_yaml_destination_changes_invalidate_old_credentials(self):
        path = "ldap.login_password"
        self._publish({path: "new-offline-directory-password"})
        standby_draft = self._save({"app.title": "Standby"}, current=1)
        ldap = self.baseline._config["ldap"]
        for field, new_value in (("host", "other-directory.invalid"), ("read_hosts", ["replica.invalid"]),
                                 ("login_user", "other-service-account")):
            with self.subTest(field=field), patch.dict(ldap, {field: new_value}):
                with self.assertRaises(store.ConfigStoreDestinationError):
                    store.get_published_configuration()
        ldap["host"] = "other-directory.invalid"
        self.assertEqual(store.rescue_rollback(0, expected_version=1), 2)
        self.assertTrue(store.get_editor_state(self.operator)["draft"]["invalid"])
        store.discard_draft(self.operator, draft_token=standby_draft["token"])
        self.assertIsNone(store.get_editor_state(self.operator)["draft"])

    def test_yaml_auth_and_smtp_changes_require_fresh_credentials_and_survive_publish(self):
        from apps.control.config_yaml import parse_managed_yaml
        from utils.config.managed import describe_managed_fields

        base = self.baseline._config
        base['oauth_providers']['wework'] = dict(corp_id='old-corp', agent_id='123', agent_secret='corp-old')
        base['oauth_providers']['oidc'] = dict(issuer='https://before.invalid', client_id='client',
                                                client_secret='oidc-old', allowed_email_domains=['example.invalid'])
        base.setdefault('notifications', {})['email'] = dict(host='before.invalid', host_user='mail',
                                                             host_password='mail-old')
        edits = parse_managed_yaml('''
oauth_providers:
  wework:
    corp_id: new-corp
  oidc:
    issuer: https://after.invalid
    allowed_email_domains: [after.invalid]
notifications:
  email:
    host: after.invalid
    port: 465
    use_ssl: true
''', describe_managed_fields(self.baseline))
        with self.assertRaises(ConfigurationError):
            self._save(edits)
        secrets = {'oauth_providers.wework.agent_secret': 'new-corp-password',
                   'oauth_providers.oidc.client_secret': 'new-oidc-password',
                   'notifications.email.host_password': 'new-smtp-password'}
        self._publish({**edits, **secrets})
        published = store.get_published_configuration()
        for key, value in {**edits, **secrets}.items():
            self.assertEqual(published.overrides[key], value)
        for key, value in [('oauth_providers.wework.corp_id', 'another'),
                           ('oauth_providers.oidc.issuer', 'https://another.invalid'),
                           ('notifications.email.host', 'another.invalid')]:
            with self.subTest(key=key), self.assertRaises(ConfigurationError):
                self._save({key: value}, current=1)
        self.assertEqual(store.get_published_configuration().version, 1)

    def test_editing_smtp_account_requires_replacing_managed_password(self):
        path = "notifications.email.host_password"
        user = "notifications.email.host_user"
        self._publish({user: "first-mailbox", path: "first-synthetic-smtp-password"})
        with self.assertRaises(ConfigurationError):
            self._save({user: "second-mailbox"}, current=1)
        newer = self._save({user: "second-mailbox", path: "second-synthetic-smtp-password"}, current=1)
        self.assertEqual(newer["overrides"][path], store.SECRET_MASK)
        with patch.dict(self.baseline._config["notifications"]["email"], {"host": "different-mail.invalid"}):
            with self.assertRaises(store.ConfigStoreDestinationError):
                store.get_published_configuration()

    def test_sms_default_region_and_paired_key_rotation(self):
        self.baseline._config["sms"]["aliyun"] = {}
        key, secret = "sms.aliyun.access_key_id", "sms.aliyun.access_key_secret"
        self._publish({key: "first-id", secret: "first-secret"})
        self.assertEqual(store.get_published_configuration().overrides[key], "first-id")
        with self.assertRaises(ConfigurationError):
            self._save({key: "second-id"}, current=1)
        self._publish({key: "second-id", secret: "second-secret"}, current=1)
        with patch.dict(self.baseline._config["sms"]["aliyun"], {"region_id": "other-region"}):
            with self.assertRaises(store.ConfigStoreDestinationError):
                store.get_published_configuration()

    def test_changing_registered_app_without_initial_secret_still_needs_new_secret(self):
        self.baseline._config["oauth_providers"]["feishu"] = {"app_id": "original"}
        with self.assertRaises(ConfigurationError):
            self._save({"oauth_providers.feishu.app_id": "other"})

    def test_application_rotation_and_credential_restore_are_atomic(self):
        prefix = "oauth_providers.wework."
        app, secret = prefix + "agent_id", prefix + "agent_secret"
        self.baseline._config["oauth_providers"]["wework"].update(
            corp_id="corp-test", agent_id=101, agent_secret="fixture-base")
        self._publish({app: 102, secret: "fixture-two"})
        self.assertEqual(store.get_published_configuration().overrides[app], 102)
        with self.assertRaises(ConfigurationError):
            self._save({app: 103}, current=1)
        with self.assertRaises(ConfigurationError):
            store.save_draft(self.operator, {}, expected_version=1, remove=[secret])
        draft = store.save_draft(self.operator, {}, expected_version=1, remove=[app, secret])
        self.assertEqual(draft["draft"]["overrides"], {})

    def test_office_provider_secret_is_pinned_to_its_deployed_application(self):
        self._publish({"oauth_providers.wework.agent_secret": "new-synthetic-application-secret"})
        provider = self.baseline._config["oauth_providers"]["wework"]
        with patch.dict(provider, {"corp_id": "another-offline-tenant"}):
            with self.assertRaises(store.ConfigStoreDestinationError):
                store.get_published_configuration()
