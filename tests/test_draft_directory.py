import os
from copy import deepcopy
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.control import config_store
from apps.control.audit_models import AuditEvent
from apps.control.permissions import bootstrap_roles, grant_role
from tests.test_managed_identity import directory_fixture
from utils.config import get_config
from utils.config.config_manager import ConfigManager
from utils.config.realms import current_realm, use_realm
from utils.ldap.adapter import LDAPAdapter
from utils.ldap.errors import LDAPErrorCode, LDAPException


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
class DraftDirectoryTests(TestCase):
    password = 'offline-console-draft-check-password'
    candidate_password = 'offline-new-bind-password'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch.dict(os.environ, {'APP_ENV': 'dev'}))
        runtime = directory_fixture()
        runtime['realms']['branch']['ldap']['read_hosts'] = ['branch-replica.example.invalid']
        self.baseline = ConfigManager()
        self.baseline._config = deepcopy(runtime)
        self.enterContext(patch.object(get_config(), '_config', runtime))
        self.enterContext(patch('utils.config.managed_runtime.get_yaml_baseline', return_value=self.baseline))
        bootstrap_roles()
        self.admin = self.new_user('draft-directory-admin', 'system')
        self.client = self.login(self.admin)
        self.url = reverse('console_config_directory_check')
        self.adapter = MagicMock()
        self.adapter.__enter__.return_value = self.adapter
        self.adapter.ldap_type = 'openldap'
        self.adapter.login_user = 'uid=readonly,ou=services,dc=example,dc=invalid'
        self.adapter._dn_key.side_effect = LDAPAdapter._dn_key
        self.adapter.probe_base.return_value = True
        self.adapter.get_service_account_groups.return_value = (True, [])
        self.adapter.connection_info.return_value = {'role': 'primary'}
        self.factory = self.enterContext(patch(
            'apps.control.config_directory.LDAPFactory.create_adapter', return_value=self.adapter,
        ))
        self.draft = self.save()

    def new_user(self, username, role):
        user = get_user_model().objects.create_user(username, password=self.password)
        grant_role(user, role, None if role == 'system' else 'branch')
        return user

    def login(self, user):
        client = Client(enforce_csrf_checks=True)
        path = reverse('console_login')
        client.get(path)
        response = client.post(path, {'username': user.username, 'password': self.password},
                               HTTP_X_CSRFTOKEN=client.cookies[settings.CSRF_COOKIE_NAME].value)
        self.assertEqual(response.status_code, 302)
        return client

    def save(self, *, actor=None, token=None):
        return config_store.save_draft(
            actor or self.admin, {'realms.branch.ldap.login_password': self.candidate_password},
            expected_version=0, draft_token=token,
        )['draft']['token']

    def post(self, *, client=None, **overrides):
        client = client or self.client
        data = {'realm': 'branch', 'mode': 'draft', 'expected_version': '0', 'draft_token': self.draft}
        data.update(overrides)
        return client.post(self.url, data, HTTP_X_CSRFTOKEN=client.cookies[settings.CSRF_COOKIE_NAME].value)

    def test_uses_the_saved_credential_on_the_selected_primary_without_mutating_other_configs(self):
        def create(*, read_only, config):
            self.assertTrue(read_only)
            self.assertIsNot(config, get_config())
            self.assertEqual(current_realm(), 'branch')
            self.assertEqual(config.get('ldap.host'), 'primary-branch.example.invalid')
            self.assertEqual(config.get('ldap.login_password'), self.candidate_password)
            self.assertEqual(config.get('ldap.read_hosts'), [])
            self.assertEqual(config.get('realms.staff.ldap.login_password'), 'directory-fixture-secret')
            return self.adapter

        self.factory.side_effect = create
        response = self.post()
        self.assertNotContains(response, self.candidate_password)
        self.assertNotContains(response, self.draft)
        self.assertEqual(response.json(), {
            'success': True, 'endpoint': 'primary', 'mode': 'draft', 'realm': 'branch',
            'message': '草稿主目录的连接、员工查询基准和服务账号组检查通过。',
        })
        self.factory.assert_called_once()
        self.adapter.probe_base.assert_called_once()
        self.adapter.get_service_account_groups.assert_called_once()
        self.adapter.conn.modify.assert_not_called()
        self.adapter.__exit__.assert_called_once()
        for config in (get_config(), self.baseline):
            with use_realm('branch', config=config):
                self.assertEqual(config.get('ldap.login_password'), 'directory-fixture-secret')
                self.assertEqual(config.get('ldap.read_hosts'), ['branch-replica.example.invalid'])
        audit = AuditEvent.objects.get(realm='branch', data__operation='config_directory_check', data__status='success')
        self.assertNotIn(self.candidate_password, str(audit.data))
        self.assertNotIn(self.draft, str(audit.data))
        self.assertEqual(config_store.get_editor_state(self.admin)['draft']['token'], self.draft)
        self.assertEqual(config_store.get_published_version(), 0)

    def test_replica_cannot_make_the_draft_check_pass_and_bind_errors_do_not_leak(self):
        self.adapter.connection_info.return_value = {'role': 'replica'}
        response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('endpoint', response.json())
        self.adapter.probe_base.assert_not_called()
        self.adapter.get_service_account_groups.assert_not_called()
        sensitive = 'secret-returned-by-a-test-adapter'
        self.adapter.__enter__.side_effect = LDAPException(LDAPErrorCode.BIND_FAILED, sensitive)
        self.assertNotContains(self.post(), sensitive, status_code=503)
        self.assertEqual(self.factory.call_count, 2)

    def test_only_the_owner_current_token_and_latest_publication_can_be_checked(self):
        other = self.new_user('another-directory-admin', 'system')
        self.assertEqual(self.post(client=self.login(other)).status_code, 409)
        changed = self.save(token=self.draft)
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(self.post(draft_token=changed, expected_version='1').status_code, 409)
        other_token = self.save(actor=other)
        self.assertEqual(config_store.publish(other, expected_version=0, draft_token=other_token), 1)
        self.assertEqual(self.post(draft_token=changed, expected_version='1').status_code, 409)
        self.factory.assert_not_called()

    def test_deployment_destination_change_refuses_the_previous_draft_credential(self):
        self.baseline._config['realms']['branch']['ldap']['host'] = 'new-directory.example.invalid'
        response = self.post()
        self.assertNotContains(response, 'new-directory.example.invalid', status_code=409)
        self.assertNotContains(response, self.candidate_password, status_code=409)
        self.factory.assert_not_called()

    def test_rejects_direct_credentials_extra_fields_duplicate_values_and_unknown_realms(self):
        for invalid in (
            {'realm': 'undeployed'}, {'mode': 'runtime'}, {'host': 'forged.invalid'}, {'login_password': 'direct'},
            {'draft_token': [self.draft, self.draft]}, {'expected_version': ['0', '0']}, {'expected_version': '-1'},
            {'expected_version': '9' * 19}, {'draft_token': 'malformed'},
        ):
            with self.subTest(fields=list(invalid)):
                self.assertEqual(self.post(**invalid).status_code, 400)
        self.factory.assert_not_called()

    def test_system_recent_mfa_and_csrf_are_required_and_limit_is_shared_with_runtime_check(self):
        other = self.new_user('directory-auditor', 'auditor')
        self.assertEqual(self.post(client=self.login(other)).status_code, 403)
        self.assertEqual(self.client.post(self.url).status_code, 403)
        with patch('apps.control.mfa.recent_console_mfa', return_value=False):
            self.assertContains(self.post(), reverse('console_mfa_reauth'), status_code=403)
        self.factory.assert_not_called()
        for _ in range(5):
            self.assertEqual(self.post().status_code, 200)
        csrf = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        limited = self.client.post(self.url, {'realm': 'branch'}, HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(limited.status_code, 429)
        self.assertGreater(int(limited.headers['Retry-After']), 0)
        self.assertEqual(self.factory.call_count, 5)
