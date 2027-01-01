import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pyotp
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils.translation import override

from apps.control import config_store, mfa
from apps.control.config_reference import ENGLISH_EXAMPLE, EXAMPLE
from apps.control.mfa_models import ConsoleMFA
from apps.control.permissions import bootstrap_roles, grant_role


@override_settings(CONTROL_ENABLED=True, CONSOLE_MFA_REQUIRED=True, SSPP_MANAGED_CONFIG=False)
class DeploymentYamlTests(TestCase):
    secret = 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'
    password = 'offline-yaml-admin-password'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.now = 1800000000
        self.enterContext(patch.object(mfa, '_now', side_effect=lambda: self.now))
        scratch = Path(self.enterContext(TemporaryDirectory()))
        self.source = scratch / 'active.yaml'
        self.source.write_text(
            'app:\n  title: Example service\n  secret_key: deployment-secret-fixture\n'
            'ldap:\n  use_ssl: true\n  login_password: ${DEPLOYMENT_SECRET_REFERENCE}\n'
            'custom-secret-key: deployment-unknown-fixture\n', encoding='utf-8',
        )
        self.enterContext(patch.dict(os.environ, {'APP_CONFIG_FILE': str(self.source),
                                                 'DEPLOYMENT_SECRET_REFERENCE': 'environment-secret-fixture'}))
        bootstrap_roles()
        self.url = reverse('console_deployment_yaml')
        self.admin = self._sign_in('deploy-admin', 'system')

    def _sign_in(self, username, role, realm=None):
        user = get_user_model().objects.create_user(username, password=self.password)
        if realm is None:
            grant_role(user, role)
        else:
            grant_role(user, role, realm)
        factor = ConsoleMFA(user=user)
        factor.encrypted_secret = mfa._cipher(factor).encrypt(self.secret.encode()).decode()
        factor.save()
        client = Client(enforce_csrf_checks=True)
        login = reverse('console_login')
        client.get(login)
        self.assertEqual(client.post(login, {
            'username': username, 'password': self.password, 'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        }).status_code, 302)
        self.assertEqual(client.post(reverse('console_mfa_challenge'), {
            'code': pyotp.TOTP(self.secret).at(self.now), 'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        }).status_code, 302)
        return client

    def _validate(self, text, *, document='full', csrf=True):
        options = {'HTTP_X_CSRFTOKEN': self.admin.cookies['csrftoken'].value} if csrf else {}
        return self.admin.post(f'{self.url}?document={document}', text,
                               content_type='application/octet-stream', **options)

    def assert_no_secrets(self, response):
        for value in ('deployment-secret-fixture', 'DEPLOYMENT_SECRET_REFERENCE', 'environment-secret-fixture',
                      'custom-secret-key', 'deployment-unknown-fixture'):
            self.assertNotIn(value.encode(), response.content)

    def test_editor_requires_system_and_current_mfa_without_managed_config(self):
        self.assertRedirects(Client().get(self.url), reverse('console_login'), fetch_redirect_response=False)
        self.assertEqual(self._sign_in('deploy-auditor', 'auditor', 'default').get(self.url).status_code, 403)
        page = self.admin.get(self.url)
        self.assertContains(page, '导入本地 YAML')
        self.assertContains(page, '载入当前部署')
        self.assertIn('no-store', page['Cache-Control'])
        self.assert_no_secrets(page)
        self.now += 301
        self.assertEqual(self.admin.get(self.url).status_code, 403)
        self.assertEqual(self._validate(b'app: {}').status_code, 403)
        with self.settings(CONSOLE_MFA_REQUIRED=False):
            self.assertContains(self.admin.get(self.url), '请先启用管理台多因素验证', status_code=403)

    def test_downloads_trusted_example_ignoring_requested_path(self):
        query = {'source': 'example', 'path': str(self.source)}
        with override(settings.LANGUAGE_CODE):
            for language, example in (('zh-hans', EXAMPLE), ('en', ENGLISH_EXAMPLE), ('zh-hans', EXAMPLE)):
                with self.subTest(language=language):
                    self.admin.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                    response = self.admin.get(self.url, query)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response['Content-Disposition'], f'attachment; filename="{example.name}"')
                    self.assertIn('no-store', response['Cache-Control'])
                    self.assertEqual(response.content, example.read_bytes())
                    self.assert_no_secrets(response)

    def test_english_example_download_requires_system_access_and_recent_mfa(self):
        with override(settings.LANGUAGE_CODE):
            query = {'source': 'example'}
            anonymous = Client()
            anonymous.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
            self.assertRedirects(anonymous.get(self.url, query), reverse('console_login'),
                                 fetch_redirect_response=False)
            auditor = self._sign_in('sample-auditor', 'auditor', 'default')
            auditor.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
            self.assertEqual(auditor.get(self.url, query).status_code, 403)
            self.admin.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
            self.now += 301
            self.assertEqual(self.admin.get(self.url, query).status_code, 403)

    def test_full_yaml_accepts_new_fields_and_never_expands_or_echoes_text(self):
        source = (b'# deployment-secret-fixture\napp:\n  title: deploy-fixture\n'
                  b'framework_future:\n  field: ${DEPLOYMENT_SECRET_REFERENCE}\n'
                  b'realms:\n  subsidiary-new:\n    ldap:\n      host: dev-directory.invalid\n')
        original = self.source.read_bytes()
        with patch('utils.config.config_manager._replace_env_vars', side_effect=AssertionError):
            response = self._validate(source)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        self.assertIn('no-store', response['Cache-Control'])
        self.assert_no_secrets(response)
        self.assertNotIn(b'dev-directory.invalid', response.content)
        self.assertEqual(self.source.read_bytes(), original)

    def test_validation_rejects_unsafe_or_large_documents_without_echoing(self):
        self.assertEqual(self._validate(b'app: {}', csrf=False).status_code, 403)
        for source in (
            b'app: [deployment-secret-fixture\n', b'app: deployment-secret-fixture\napp: duplicate\n',
            b'app: !!python/object deployment-secret-fixture', b'app: &ref [*ref]',
            b'- secret: deployment-secret-fixture', b'app: {}\n---\nkey: deployment-secret-fixture',
            b'\xff',
        ):
            with self.subTest(source=str(source[:8])):
                response = self._validate(source)
                self.assertEqual(response.status_code, 400)
                self.assertFalse(response.json()['ok'])
                self.assert_no_secrets(response)
        self.assertEqual(self._validate(b'#' * (512 * 1024 + 1)).status_code, 413)

    def test_current_source_only_exports_change_file_and_validation_never_writes(self):
        original = self.source.read_bytes()
        response = self.admin.get(self.url, {'source': 'current'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIn('filename="sspp-deployment-changes.yaml"', response['Content-Disposition'])
        self.assert_no_secrets(response)
        self.assertIn(b'source_fingerprint:', response.content)
        self.assertIn(b'Example service', response.content)
        self.assertIn(b'kind: sspp-deployment-changes-v2', response.content)
        self.assertEqual(self._validate(response.content).status_code, 400)
        self.assertEqual(self._validate(response.content, document='patch').status_code, 200)
        legacy = response.content.replace(b'sspp-deployment-changes-v2', b'sspp-deployment-changes-v1', 1)
        self.assertEqual(self._validate(legacy).status_code, 400)
        self.assertEqual(self._validate(legacy, document='patch').status_code, 200)
        self.assertEqual(self.source.read_bytes(), original)
        self.source.write_bytes(original + b'\n# Changed after export\n')
        stale = self._validate(response.content, document='patch')
        self.assertEqual(stale.status_code, 400)
        self.assert_no_secrets(stale)

    def test_current_source_with_anchors_redirects_to_local_file_workflow(self):
        source = b'key: &secret deployment-secret-fixture\nother: *secret\n'
        self.source.write_bytes(source)
        response = self.admin.get(self.url, {'source': 'current'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('本地', response.json()['message'])
        self.assert_no_secrets(response)
        self.assertEqual(self.source.read_bytes(), source)

    def test_patch_validation_lists_only_changed_published_override_paths(self):
        original = self.source.read_bytes()
        patch_bytes = self.admin.get(self.url, {'source': 'current'}).content
        changed = patch_bytes.replace(b'Example service', b'Deployment change')
        with self.settings(SSPP_MANAGED_CONFIG=True), patch.dict(os.environ, {'APP_ENV': 'dev'}):
            actor = get_user_model().objects.get(username='deploy-admin')
            draft = config_store.save_draft(actor, {'app.title': 'Managed draft title'}, expected_version=0)
            self.assertEqual(self._validate(changed, document='patch').json()['covered_changes'], [])
            config_store.publish(actor, expected_version=0, draft_token=draft['draft']['token'])

            self.assertEqual(self._validate(patch_bytes, document='patch').json()['covered_changes'], [])
            for kind in (b'v2', b'v1'):
                patch_document = changed.replace(b'sspp-deployment-changes-v2', b'sspp-deployment-changes-' + kind, 1)
                outcome = self._validate(patch_document, document='patch')
                self.assertEqual(outcome.status_code, 200)
                self.assertEqual(outcome.json()['covered_changes'], [{'path': 'app.title', 'source': '已发布托管覆盖'}])
                self.assert_no_secrets(outcome)
                self.assertNotIn(b'Managed draft title', outcome.content)
                self.assertNotIn(b'Deployment change', outcome.content)
            self.assertNotIn('covered_changes', self._validate(b'app:\n  title: independent').json())
        self.assertEqual(self.source.read_bytes(), original)
