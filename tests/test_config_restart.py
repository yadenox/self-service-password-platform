import os
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch
from uuid import uuid4

import pyotp
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from apps.control import config_store, mfa, restart
from apps.control.config_models import ManagedConfigDraft, ManagedConfigVersion
from apps.control.directory_role_models import DirectoryRoleGrant
from apps.control.directory_roles import resolve_principal
from apps.control.mfa_models import ConsoleMFA
from apps.control.permissions import bootstrap_roles, grant_role
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config


JOB_ID = '1' * 32
PASSWORD = 'offline-restart-console-test-password'


def agent_state(state, *, job_id='', version=0, mode='compose', reason=''):
    return {'state': state, 'id': job_id, 'version': version, 'mode': mode, 'reason': reason}


@override_settings(CONTROL_ENABLED=True, CONSOLE_MFA_REQUIRED=True, SSPP_MANAGED_CONFIG=True,
                   PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ConfigRestartTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch.dict(os.environ, {'APP_ENV': 'dev'}))
        self.enterContext(patch('utils.config.managed_runtime._yaml_config', None))
        self.enterContext(patch('utils.config.managed_runtime._running_version', None))
        self.status = self.enterContext(patch.object(restart, 'status', return_value=agent_state('idle')))
        self.submit = self.enterContext(patch.object(restart, 'request_restart', return_value=agent_state(
            'accepted', job_id=JOB_ID, version=1,
        )))
        self.now = 1_820_000_000
        self.enterContext(patch.object(mfa, '_now', side_effect=lambda: self.now))
        bootstrap_roles()
        self.admin = self.create_user('offline-restart-admin', 'system')
        self.client = Client(enforce_csrf_checks=True)
        self.url = reverse('console_settings')
        self.status_url = reverse('console_restart_status')

    @staticmethod
    def create_user(name, role):
        user = get_user_model().objects.create_user(name, password=PASSWORD)
        grant_role(user, role, None if role == 'system' else 'default')
        return user

    def enroll_totp(self, user):
        factor, _ = ConsoleMFA.objects.get_or_create(user=user)
        totp = pyotp.TOTP('JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP')
        factor.encrypted_secret = mfa._cipher(factor).encrypt(totp.secret.encode()).decode()
        factor.save(update_fields=['encrypted_secret'])
        return totp

    def sign_in(self, user=None):
        user = user or self.admin
        totp = self.enroll_totp(user)
        self.client.get(reverse('console_login'))
        pending = self.post('console_login', username=user.username, password=PASSWORD)
        self.assertRedirects(pending, reverse('console_mfa_challenge'), fetch_redirect_response=False)
        verified = self.post('console_mfa_challenge', code=totp.at(self.now))
        self.assertRedirects(verified, reverse('console_home'), fetch_redirect_response=False)

    def post(self, route, **fields):
        return self.client.post(reverse(route), {**fields,
            'csrfmiddlewaretoken': self.client.cookies[settings.CSRF_COOKIE_NAME].value,
        })

    def action(self, action, *, expected=0, **fields):
        return self.post('console_settings', action=action, group='站点与品牌', expected_version=expected, **fields)

    def draft(self, user=None, *, version=0, name='新的站点品牌'):
        draft = config_store.save_draft(user or self.admin, {'branding.name': name}, expected_version=version)
        return draft['draft']['token']

    def publish(self):
        return config_store.publish(self.admin, expected_version=0, draft_token=self.draft())

    def test_json_status_is_system_only_managed_and_no_store(self):
        self.assertRedirects(self.client.get(self.status_url), reverse('console_login'), fetch_redirect_response=False)
        self.sign_in(self.create_user('offline-restart-auditor', 'auditor'))
        self.assertEqual(self.client.get(self.status_url).status_code, 403)
        self.status.assert_not_called()
        self.post('console_logout')
        self.sign_in()
        self.assertEqual(self.post('console_restart_status').status_code, 405)
        with override_settings(SSPP_MANAGED_CONFIG=False):
            self.assertEqual(self.client.get(self.status_url).status_code, 404)
        response = self.client.get(self.status_url)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(response.json(), {**agent_state('idle'), 'running_version': 0, 'published_version': 0})

    def test_status_waits_for_the_serving_worker_to_load_the_target(self):
        self.sign_in()
        self.assertEqual(self.publish(), 1)
        self.status.return_value = agent_state('ready', job_id=JOB_ID, version=1)
        response = self.client.get(self.status_url)
        self.assertEqual(response.json(), {**agent_state('checking', job_id=JOB_ID, version=1),
                                          'running_version': 0, 'published_version': 1})
        with patch('utils.config.managed_runtime._running_version', 1):
            self.assertEqual(self.client.get(self.status_url).json()['state'], 'ready')
        self.status.return_value['reason'] = 'private agent trace'
        response = self.client.get(self.status_url)
        self.assertEqual(response.json()['reason'], 'invalid_response')
        self.assertNotContains(response, 'private agent trace')

    def test_publish_and_restart_consumes_draft_and_submits_only_the_new_revision(self):
        self.sign_in()
        draft = self.draft()

        def accepted(request, target):
            self.assertEqual(request.user.pk, self.admin.pk)
            self.assertEqual(config_store.get_published_version(), target)
            self.assertFalse(ManagedConfigDraft.objects.exists())
            return agent_state('accepted', job_id=JOB_ID, version=target)

        self.submit.side_effect = accepted
        response = self.action('publish_restart', draft_revision=draft, password=PASSWORD)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(response['Location']).query), {
            'group': ['appearance'], 'restart': [JOB_ID], 'restart_target': ['1'],
        })
        page = self.client.get(response['Location'])
        self.assertEqual(page.context['restart_job_id'], JOB_ID)
        self.assertEqual(page.context['restart_target'], 1)
        self.assertFalse(page.context['has_selected_version'])
        self.assertTrue(page.context['show_published_diff'])
        self.assertEqual(page.context['published_diff'][0]['after'], '新的站点品牌')
        self.assertEqual(self.action('publish_restart', draft_revision=draft, password=PASSWORD).status_code, 409)
        self.submit.assert_called_once()
        self.assertEqual(ManagedConfigVersion.objects.count(), 1)

    def test_preflight_unavailable_leaves_draft_for_independent_publication(self):
        self.sign_in()
        draft = self.draft()
        self.status.return_value = agent_state('unavailable', reason='socket_unavailable', mode='')
        with patch.dict(os.environ, {'SSPP_DEPLOYMENT_KIND': 'linux'}):
            response = self.action('publish_restart', draft_revision=draft, password=PASSWORD)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.context['restart_manual_command'], 'sspp restart')
        self.assertFalse(ManagedConfigVersion.objects.exists())
        self.assertTrue(ManagedConfigDraft.objects.exists())
        self.assertEqual(self.action('publish', draft_revision=draft, password=PASSWORD).status_code, 302)
        self.submit.assert_not_called()

    def test_manual_restart_uses_only_the_identified_deployment_type(self):
        self.sign_in()
        self.publish()
        self.status.return_value = agent_state('unavailable', reason='socket_unavailable', mode='')
        cases = (
            ('compose', 'docker compose restart password-self-service'),
            ('linux', 'sspp restart'),
            ('systemd', 'systemctl restart sspp-app.service'),
            ('unrecognized', ''),
        )
        for kind, command in cases:
            with self.subTest(kind=kind), patch.dict(os.environ, {
                'SSPP_DEPLOYMENT_KIND': kind,
            }):
                page = self.client.get(self.url)
                self.assertFalse(page.context['restart_available'])
                self.assertEqual(page.context['restart_manual_command'], command)

    def test_active_restart_blocks_new_restart_and_publication(self):
        self.sign_in()
        self.publish()
        draft = self.draft(version=1, name='待发布的版本')
        self.status.return_value = agent_state('restarting', job_id=JOB_ID, version=1)
        for action, arguments in (('publish', {'draft_revision': draft}), ('yaml', {}), ('restart', {})):
            with self.subTest(action=action):
                response = self.action(action, expected=1, password=PASSWORD, **arguments)
                self.assertEqual(response.status_code, 409)
                self.assertFalse(response.context['can_publish'])
        self.submit.assert_not_called()
        self.assertEqual(config_store.get_published_version(), 1)

    def test_failed_restart_preserves_published_version_and_timeout_tracks_the_request(self):
        self.sign_in()
        draft = self.draft()
        self.submit.return_value = agent_state('failed', job_id=JOB_ID, version=1, reason='audit_failed')
        response = self.action('publish_restart', draft_revision=draft, password=PASSWORD)
        self.assertContains(response, '配置版本 1 已发布。重启申请未受理。', status_code=503)
        self.assertEqual(response.context['published_version'], 1)
        self.assertFalse(ManagedConfigDraft.objects.exists())
        self.submit.return_value = agent_state('unavailable', job_id=JOB_ID, version=1, mode='', reason='timeout')
        response = self.action('restart', expected=1, password=PASSWORD)
        self.assertContains(response, '暂时无法确认重启请求是否受理', status_code=503)
        self.assertEqual(response.context['restart_job_id'], JOB_ID)
        self.assertEqual(self.submit.call_count, 2)
        self.assertEqual(ManagedConfigVersion.objects.count(), 1)

    def test_notes_only_publish_rejects_direct_restart(self):
        self.sign_in()
        self.publish()
        with patch('utils.config.managed_runtime._running_version', 1):
            draft = config_store.save_draft(self.admin, {}, expected_version=1,
                                            documents={'branding': '# note\n'})
            config_store.publish(self.admin, expected_version=1, draft_token=draft['draft']['token'])
            self.assertFalse(self.client.get(self.url).context['restart_pending'])
            self.assertEqual(self.action('restart', expected=2, password=PASSWORD).status_code, 409)
            self.submit.assert_not_called()

    def test_restoring_the_running_version_removes_pending_status(self):
        self.sign_in()
        self.publish()
        with patch('utils.config.managed_runtime._running_version', 1):
            config_store.publish(self.admin, expected_version=1,
                                 draft_token=self.draft(version=1, name='发布后还没有重启'))
            self.assertTrue(self.client.get(self.url).context['restart_pending'])
            draft = config_store.save_draft(self.admin, {}, expected_version=2,
                                            documents={'branding': '# note\n'})
            self.assertContains(self.client.get(self.url), '此前发布的配置仍待重启')
            config_store.discard_draft(self.admin, draft_token=draft['draft']['token'])
            config_store.rollback(self.admin, 1, expected_version=2)
            self.assertFalse(self.client.get(self.url).context['restart_pending'])

    def test_restart_requires_current_password_csrf_fresh_mfa_and_pending_version(self):
        self.sign_in()
        self.publish()
        fields = {'action': 'restart', 'group': '站点与品牌', 'expected_version': 1, 'password': PASSWORD}
        self.assertEqual(self.client.post(self.url, fields).status_code, 403)
        self.assertEqual(self.action('restart', expected=1, password='bad password').status_code, 401)
        self.assertEqual(self.action('restart', expected=0, password=PASSWORD).status_code, 409)
        with patch('utils.config.managed_runtime._running_version', 1):
            self.assertEqual(self.action('restart', expected=1, password=PASSWORD).status_code, 409)
        self.now += 301
        self.assertEqual(self.action('restart', expected=1, password=PASSWORD).status_code, 403)
        self.submit.assert_not_called()

    def test_directory_administrator_must_confirm_with_a_fresh_totp(self):
        config = get_config()
        self.enterContext(patch.dict(config._config, {'auth': {**config.get_dict('auth'), 'directory_login': True}}))
        self.enterContext(patch('utils.ldap.directory_admin.check_membership', return_value=set()))
        username, stable_id = 'offline-restart-directory-admin', str(uuid4())
        DirectoryRoleGrant.objects.create(realm='default', subject_type='user', role='system',
                                          name=username, stable_id=stable_id)
        user = resolve_principal('default', username, stable_id, create=True)
        totp = self.enroll_totp(user)
        request = RequestFactory().post('/login')
        request.session = SessionStore()
        SessionManager.bind_directory_identity(request, username, stable_id)
        request.session.save()
        self.client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
        self.client.get(reverse('console_login'))
        self.assertRedirects(self.post('console_employee'), reverse('console_mfa_challenge'), fetch_redirect_response=False)
        login_code = totp.at(self.now)
        self.assertRedirects(self.post('console_mfa_challenge', code=login_code), reverse('console_home'),
                             fetch_redirect_response=False)
        draft = self.draft(user)
        self.assertEqual(self.action('publish_restart', draft_revision=draft, password=PASSWORD).status_code, 400)
        self.assertEqual(self.action('publish_restart', draft_revision=draft, totp=login_code).status_code, 401)
        self.now += 30
        self.assertEqual(self.action('publish_restart', draft_revision=draft, totp=totp.at(self.now)).status_code, 302)
        self.submit.assert_called_once()

    def test_history_diff_and_rollback_explain_changed_application_destination(self):
        self.sign_in()
        config = get_config()
        provider = {'app_id': 'cli_prior_reference', 'app_secret': 'offline-prior-yaml-value'}
        providers = {**config.get_dict('oauth_providers'), 'feishu': provider}
        self.enterContext(patch.dict(config._config, {'oauth_providers': providers}))
        private_value = 'offline-secret-bound-to-prior-application'
        draft = config_store.save_draft(self.admin, {'oauth_providers.feishu.app_secret': private_value}, expected_version=0)
        self.assertEqual(config_store.publish(self.admin, expected_version=0, draft_token=draft['draft']['token']), 1)
        self.assertEqual(config_store.rollback(self.admin, 0, expected_version=1), 2)

        with patch.dict(provider, {'app_id': 'cli_replacement_reference'}):
            listing = self.client.get(self.url)
            self.assertContains(listing, '不可回滚')
            self.assertContains(listing, '凭据的使用目标与发布时不一致')
            self.assertNotContains(listing, 'version=1#config-diff')
            self.assertNotContains(listing, 'rollback-confirmation-1')
            history = self.client.get(self.url, {'version': 1})
            rollback = self.action('rollback', expected=2, version=1, password=PASSWORD)
            for response in (history, rollback):
                self.assertContains(response, '凭据的使用目标与发布时不一致', status_code=409)
                self.assertNotContains(response, private_value, status_code=409)
                self.assertNotContains(response, provider['app_secret'], status_code=409)
                self.assertEqual(response.context['published_version'], 2)
                self.assertFalse(response.context['diff'])
            self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(config_store.get_published_version(), 2)
        self.submit.assert_not_called()
