import os
import re
from unittest.mock import patch
from uuid import uuid4

import pyotp
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from redis.exceptions import RedisError

from apps.control import mfa
from apps.control.config_forms import ManagedSettingsForm
from apps.control.config_models import ManagedConfigDraft, ManagedConfigVersion
from apps.control.config_store import get_editor_state, publish, save_draft
from apps.control.directory_role_models import DirectoryRoleGrant
from apps.control.directory_roles import resolve_principal
from apps.control.mfa_models import ConsoleMFA
from apps.control.permissions import bootstrap_roles, grant_role
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.extensions import ConfigExtension
from utils.config.managed import ManagedField, describe_managed_fields
from utils.config.managed_runtime import get_yaml_baseline


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
class ConfigConsoleTests(TestCase):
    password = 'console-config-offline-password'

    def setUp(self):
        cache.clear()
        self.enterContext(patch.dict(os.environ, {'APP_ENV': 'dev'}))
        self.enterContext(patch('utils.config.managed_runtime._yaml_config', None))
        self.enterContext(patch('utils.config.managed_runtime._running_version', None))
        bootstrap_roles()
        users = get_user_model().objects
        self.admin = users.create_user('config-admin', password=self.password)
        self.second = users.create_user('config-admin-second', password=self.password)
        self.auditor = users.create_user('config-auditor', password=self.password, is_superuser=True)
        grant_role(self.admin, 'system')
        grant_role(self.second, 'system')
        grant_role(self.auditor, 'auditor', 'default')
        self.url = reverse('console_settings')

    def sign_in(self, user, client=None):
        client = self.client if client is None else client
        login = reverse('console_login')
        client.get(login)
        response = client.post(login, {
            'username': user.username, 'password': self.password,
            'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        })
        self.assertRedirects(response, reverse('console_home'))

    def post_action(self, action, *, client=None, group='站点与品牌', csrf=False, **payload):
        client = self.client if client is None else client
        data = {'action': action, 'group': group, 'expected_version': 0, 'draft_revision': '', **payload}
        if csrf:
            data['csrfmiddlewaretoken'] = client.cookies['csrftoken'].value
        return client.post(self.url, data)

    def group_for(self, path):
        rows = describe_managed_fields(get_yaml_baseline())
        return next(item['group'] for item in rows if item['path'] == path)

    def test_sms_diagnostics_are_visible_only_in_settings(self):
        from utils.sms.factory import SMSFactory

        self.sign_in(self.admin)
        with patch.dict(SMSFactory.rejected, {'bad_sms_fixture': '模块标识与系统配置项重名'}):
            page = self.client.get(self.url)
            self.assertContains(page, 'bad_sms_fixture')
            self.assertContains(page, '模块标识与系统配置项重名')
            self.assertNotContains(self.client.get('/login'), 'bad_sms_fixture')

    def test_invalid_login_extension_is_reported_to_settings_admin(self):
        from utils.oauth import OAuthFactory

        self.sign_in(self.admin)
        with patch.dict(OAuthFactory.rejected, {'bad_fixture': '登录优先级或图标无效'}):
            page = self.client.get(self.url)
            self.assertContains(page, 'bad_fixture')
            self.assertContains(page, '登录优先级或图标无效')
            self.assertNotContains(self.client.get('/login'), 'bad_fixture')

    def test_requires_enabled_system_role_without_superuser_bypass(self):
        self.sign_in(self.auditor)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post_action('save', **{'config-branding.name': 'Unavailable'}).status_code, 403)
        self.client.post(reverse('console_logout'))
        self.sign_in(self.admin)
        with override_settings(SSPP_MANAGED_CONFIG=False):
            self.assertEqual(self.client.get(self.url).status_code, 404)
            self.assertEqual(self.post_action('save', **{'config-branding.name': 'Unavailable'}).status_code, 404)
            self.assertNotContains(self.client.get(reverse('console_home')), self.url)
        self.assertContains(self.client.get(reverse('console_home')), self.url)
        self.assertFalse(ManagedConfigDraft.objects.exists())

    def test_csrf_password_version_comparison_and_yaml_rollback(self):
        client = Client(enforce_csrf_checks=True)
        self.sign_in(self.admin, client)
        page = client.get(self.url)
        self.assertIn('no-store', page['Cache-Control'])
        self.assertEqual(page.context['expected_version'], 0)
        self.assertIsNone(page.context['running_version'])
        changed = {'config-branding.name': '管理台试验名称'}
        self.assertEqual(self.post_action('save', client=client, **changed).status_code, 403)
        preview = self.post_action('preview', client=client, csrf=True, **changed)
        self.assertContains(preview, '管理台试验名称')
        self.assertTrue(preview.context['diff_is_preview'])
        self.assertFalse(preview.context['can_publish'])
        self.assertFalse(ManagedConfigDraft.objects.exists())

        self.assertEqual(self.post_action('save', client=client, csrf=True, **changed).status_code, 302)
        page = client.get(self.url)
        self.assertContains(page, 'name="password"')
        self.assertNotContains(page, 'name="totp"')
        draft = get_editor_state(self.admin)['draft']
        self.assertEqual(self.post_action('publish', client=client, csrf=True, draft_revision=draft['token'],
                                          password='incorrect').status_code, 401)
        self.assertEqual(self.post_action('publish', client=client, csrf=True, draft_revision=draft['token'],
                                          password=self.password).status_code, 302)
        response = client.get(self.url, {'version': '0'})
        self.assertEqual(response.context['published_version'], 1)
        self.assertTrue(response.context['restart_pending'])
        self.assertTrue(response.context['has_selected_version'])
        self.assertEqual(response.context['diff'][0]['before'], '管理台试验名称')
        current_name = next(item for item in response.context['field_overview'] if item['path'] == 'branding.name')
        self.assertNotEqual(current_name['running'], current_name['published'])
        self.assertEqual(current_name['published'], '管理台试验名称')

        self.assertEqual(self.post_action('yaml', client=client, csrf=True, expected_version=1,
                                          password=self.password).status_code, 302)
        self.assertEqual(ManagedConfigVersion.objects.get(version=2).restored_from, 0)
        self.assertEqual(get_editor_state(self.admin)['active_source'], 'yaml')
        with patch('utils.config.managed_runtime._running_version', 2):
            self.assertFalse(client.get(self.url).context['restart_pending'])
        self.assertEqual(self.post_action('rollback', client=client, csrf=True, expected_version=2, version=1,
                                          password=self.password).status_code, 302)
        self.assertEqual(ManagedConfigVersion.objects.get(version=3).restored_from, 1)

    def test_stable_group_id_and_legacy_links_accept_long_and_renamed_labels(self):
        self.sign_in(self.admin)
        path = 'extensions.longgroup.mode'
        fields = (ManagedField('mode', '操作模式'),)
        title = '可编辑的扩展分组名称' * 12
        with patch('utils.config.extensions.module_extensions',
                   return_value=(('longgroup', ConfigExtension(title, fields=fields)),)):
            legacy_group = self.group_for(path)
            self.assertGreater(len(legacy_group), 100)
            page = self.client.get(self.url, {'group': legacy_group})
            self.assertContains(page, title)
            group_id = page.context['group']
            self.assertLessEqual(len(group_id), 100)
            self.assertContains(page, f'?group={group_id}&amp;mode=yaml')
            self.assertTrue(next(g['yaml_first'] for g in page.context['groups'] if g['id'] == group_id))
            self.assertContains(page, f'name="group" value="{group_id}"')
            for _ in range(2):
                preview = self.post_action('preview', group=legacy_group, **{f'config-{path}': 'enabled'})
                self.assertEqual(preview.status_code, 200)
                self.assertTrue(preview.context['diff_is_preview'])
                self.assertFalse(ManagedConfigDraft.objects.filter(user=self.admin).exists())
            self.assertEqual(self.post_action('save', group=legacy_group, **{f'config-{path}': 'enabled'}).status_code,
                             302)

        with patch('utils.config.extensions.module_extensions',
                   return_value=(('longgroup', ConfigExtension('更新后的名称', fields=fields)),)):
            for selector in (group_id, legacy_group):
                page = self.client.get(self.url, {'group': selector})
                self.assertContains(page, '更新后的名称')
                self.assertEqual(page.context['group'], group_id)
                self.assertEqual(next(item for item in page.context['field_overview'] if item['path'] == path), {
                    'path': path, 'label': '操作模式', 'source': '托管覆盖',
                    'running': None, 'published': None, 'editing': 'enabled',
                })

    def test_retirement_preview_reports_references_without_changing_release_or_draft(self):
        self.sign_in(self.admin)
        path = 'extensions.retiretest.mode'
        extension = ConfigExtension('移除预演扩展', fields=(ManagedField('mode', '操作模式'),))
        with patch('utils.config.extensions.module_extensions', return_value=(('retiretest', extension),)):
            group = self.group_for(path)
            self.assertEqual(self.post_action('save', group=group, **{f'config-{path}': 'enabled'}).status_code, 302)
            revision = get_editor_state(self.admin)['draft']['token']
            published = self.post_action('publish', group=group, draft_revision=revision, password=self.password)
            self.assertEqual(published.status_code, 302)
            saved = self.post_action('save', group=group, expected_version=1, **{f'config-{path}': 'updated'})
            self.assertEqual(saved.status_code, 302)
            draft_before = ManagedConfigDraft.objects.values().get(user=self.admin)

            selection = {'retire': 'retiretest', 'retire_version': '1'}
            result = self.client.get(self.url, selection)
            self.assertContains(result, '移除预演 · retiretest')
            self.assertContains(result, path)
            retirement = result.context['retirement']
            self.assertEqual(retirement['affected_paths'], [path])
            self.assertEqual(retirement['affected_drafts'], 1)
            self.assertEqual(retirement['affected_versions'], [1])
            self.assertFalse(retirement['ready_to_remove'])
            self.assertEqual(ManagedConfigVersion.objects.count(), 1)
            self.assertEqual(ManagedConfigDraft.objects.values().get(user=self.admin), draft_before)
            stale = self.client.get(self.url, {**selection, 'retire_version': '0'})
            self.assertEqual(stale.status_code, 409)

            other = Client()
            self.sign_in(self.auditor, client=other)
            self.assertEqual(other.get(self.url, selection).status_code, 403)

    def test_upgrade_isolates_incompatible_extension_drafts_and_allows_discard(self):
        client = Client(enforce_csrf_checks=True)
        other = Client()
        self.sign_in(self.admin, client)
        self.sign_in(self.second, other)
        published = save_draft(self.second, {'branding.name': 'Published brand'}, expected_version=0)['draft']
        publish(self.second, expected_version=0, draft_token=published['token'])
        other_draft = save_draft(self.second, {'branding.name': 'Other operator draft'}, expected_version=1)['draft']

        module = 'draft_upgrade'
        prefix = f'extensions.{module}'
        endpoint = ManagedField('endpoint', 'Endpoint')
        backup = ManagedField('backup', 'Backup endpoint', default='backup.invalid')
        token = ManagedField('token', 'Token', secret=True)
        caption = ManagedField('caption', 'Caption')
        fields = (endpoint, backup, token, caption)
        original = ConfigExtension('Draft upgrade', fields=fields, credential_targets=('endpoint',))
        cases = (
            ('removed', fields[:-1], ('endpoint',), 'caption'),
            ('renamed', (*fields[:-1], ManagedField('summary', 'Summary')), ('endpoint',), 'caption'),
            ('type changed', (*fields[:-1], ManagedField('caption', 'Caption', kind='integer')), ('endpoint',), 'caption'),
            ('credential destination changed', fields, ('backup',), 'token'),
            ('module removed', (), (), 'caption'),
        )
        for label, updated, targets, conflict in cases:
            with self.subTest(label=label):
                with patch('utils.config.extensions.module_extensions', return_value=((module, original),)):
                    group = self.group_for(f'{prefix}.caption')
                    draft = save_draft(self.admin, {
                        f'{prefix}.caption': 'Private draft caption', f'{prefix}.endpoint': 'draft-endpoint.invalid',
                        f'{prefix}.token': 'hidden-fixture-token',
                    }, expected_version=1)['draft']
                installed = ()
                if updated:
                    installed = ((module, ConfigExtension('Draft upgrade', fields=updated, credential_targets=targets)),)
                with patch('utils.config.extensions.module_extensions', return_value=installed):
                    page = client.get(self.url, {'group': group})
                    self.assertContains(page, '草稿与当前部署配置不兼容', status_code=409)
                    self.assertContains(page, f'<code>{prefix}.{conflict}</code>', status_code=409, html=True)
                    self.assertContains(page, 'href="#config-draft-discard"', status_code=409)
                    self.assertNotContains(page, 'value="save"', status_code=409)
                    self.assertNotContains(page, 'value="preview"', status_code=409)
                    for value in ('Private draft caption', 'draft-endpoint.invalid', 'hidden-fixture-token'):
                        self.assertNotContains(page, value, status_code=409)
                    self.assertFalse(page.context['can_publish'])
                    self.assertEqual(page.context['published_version'], 1)
                    self.assertContains(client.get(self.url), 'Published brand', status_code=409)
                    self.assertContains(other.get(self.url), 'Other operator draft')

                    history = client.get(self.url, {'group': group, 'mode': 'yaml-all', 'version': 0})
                    self.assertContains(history, '历史版本对比', status_code=409)
                    self.assertContains(history, 'href="#config-draft-discard"', status_code=409)
                    self.assertNotContains(history, 'name="yaml_text"', status_code=409)
                    form = history.content.decode().split('id="config-draft-discard"', 1)[1].split('</form>', 1)[0]
                    data = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', form))
                    self.assertEqual(data['draft_revision'], draft['token'])
                    self.assertEqual(data['action'], 'discard')
                    self.assertEqual(client.post(self.url, {**data, 'draft_revision': other_draft['token']}).status_code, 409)
                    self.assertEqual(client.post(self.url, {**data, 'group': group}).status_code, 302)
                    self.assertFalse(ManagedConfigDraft.objects.filter(user=self.admin).exists())
                    self.assertEqual(get_editor_state(self.second)['draft']['token'], other_draft['token'])
                    self.assertEqual(ManagedConfigVersion.objects.count(), 1)

    def test_scoped_group_posts_with_a_maximum_length_directory_id(self):
        self.sign_in(self.admin)
        realm = 'a' * 63
        baseline = get_yaml_baseline()
        baseline._config['realms'] = {realm: {
            'label': '区域目录', 'ldap': baseline.get_dict('ldap'), 'providers': [], 'directory_login': True,
        }}
        extension = ConfigExtension('单独作用域扩展', realm_fields=(ManagedField('mode', '操作模式'),))
        name = 'scopedgroup_with_long_extension_identifier'
        path = f'realms.{realm}.extensions.{name}.mode'
        with (
            patch.dict(get_config()._config, {'realms': baseline.get_dict('realms')}),
            patch('utils.config.managed_runtime.get_yaml_baseline', return_value=baseline),
            patch('utils.config.extensions.module_extensions', return_value=((name, extension),)),
        ):
            row = next(item for item in describe_managed_fields(baseline) if item['path'] == path)
            self.assertGreater(len(row['group']), 100)
            page = self.client.get(self.url, {'group': row['group']})
            self.assertEqual(page.context['yaml_text'], '')
            self.assertIn(path.split('.')[-1] + ':', page.context['yaml_example'])
            self.assertNotContains(page, f'name="config-{path}"')
            group = page.context['group']
            self.assertLessEqual(len(group), 100)
            saved = self.post_action('save', group=group, **{f'config-{path}': 'enabled'})
            self.assertEqual(saved.status_code, 302, saved.context and saved.context['error'])

    def test_personal_draft_conflict_discard_and_directory_yaml(self):
        self.sign_in(self.admin)
        other = Client()
        self.sign_in(self.second, other)
        for client, label in ((self.client, '个人草稿一'), (other, '个人草稿二')):
            response = self.post_action('save', client=client, **{'config-branding.name': label})
            self.assertEqual(response.status_code, 302)
        self.assertNotContains(other.get(self.url), '个人草稿一')
        self.assertNotContains(self.client.get(self.url), '个人草稿二')
        first = get_editor_state(self.admin)['draft']['token']
        second = get_editor_state(self.second)['draft']['token']
        self.assertEqual(self.post_action('discard', draft_revision=second).status_code, 409)
        self.assertEqual(self.post_action('publish', draft_revision=first, password=self.password).status_code, 302)
        response = other.get(self.url)
        self.assertTrue(response.context['draft_stale'])
        self.assertFalse(response.context['can_publish'])
        self.assertEqual(self.post_action('publish', client=other, expected_version=1, draft_revision=second,
                                          password=self.password).status_code, 409)
        self.assertEqual(self.post_action('discard', client=other, draft_revision=second).status_code, 302)
        path = 'ldap.host'
        group = self.group_for(path)
        page = other.get(self.url, {'group': group})
        self.assertNotIn(path, {row['path'] for row in page.context['read_only_fields']})
        self.assertIn('  host: ', page.context['yaml_text'])
        self.assertNotIn(path, page.context['form'].fields)
        self.assertEqual(page.context['directory_check_realm'], 'default')
        self.assertContains(page, reverse('console_config_directory_check'))
        self.assertEqual(self.post_action('save', client=other, group=group, expected_version=1,
                                          **{f'config-{path}': 'changed.invalid'}).status_code, 400)

    def test_secret_redaction_and_restore_individual_yaml_value(self):
        self.sign_in(self.admin)
        path = 'ldap.login_password'
        group = self.group_for(path)
        secret = 'replace-offline-directory-password-only'
        change = {f'config-{path}': secret}
        page = self.client.get(self.url, {'group': group})
        self.assertNotContains(page, 'offline-service-password')
        self.assertIsNone(page.context['form'].initial[path])
        preview = self.post_action('preview', group=group, **change)
        self.assertNotContains(preview, secret)
        self.assertEqual(preview.context['diff'][0]['after'], '已配置')
        self.assertEqual(self.post_action('save', group=group, **change).status_code, 302)
        draft = get_editor_state(self.admin)['draft']
        self.assertNotIn(secret, ManagedConfigDraft.objects.get(user=self.admin).encrypted_overrides)
        page = self.client.get(self.url, {'group': group})
        self.assertNotContains(page, secret)
        overview = next(item for item in page.context['field_overview'] if item['path'] == path)
        self.assertEqual([overview[key] for key in ('running', 'published', 'editing')], ['已配置'] * 3)
        restore = {f'restore-{path}': 'on'}
        preview = self.post_action('preview', group=group, draft_revision=draft['token'], **restore)
        row = next(item for item in preview.context['edit_fields'] if item['field'].name == path)
        self.assertTrue(row['restore_checked'])
        self.assertEqual(self.post_action('save', group=group, draft_revision=draft['token'], **restore).status_code, 302)
        self.assertNotIn(path, get_editor_state(self.admin)['draft']['overrides'])

    def test_configuration_validation_retains_non_secret_edits_and_points_to_safe_label(self):
        self.sign_in(self.admin)
        response = self.post_action('save', group='密码策略', **{
            'config-password_policy.min_length': '25', 'config-password_policy.max_length': '20',
        })
        self.assertContains(response, '最长密码长度', status_code=400)
        self.assertEqual(response.context['form'].initial['password_policy.min_length'], 25)
        self.assertEqual(response.context['form'].initial['password_policy.max_length'], 20)
        self.assertTrue(response.context['unsaved_changes'])
        self.assertFalse(response.context['can_publish'])
        self.assertFalse(ManagedConfigDraft.objects.exists())

    def test_boolean_list_and_recovery_form_distinguish_empty_from_missing(self):
        fields = describe_managed_fields(get_yaml_baseline())
        post_data = {
            'config-password_policy.require_uppercase': 'False', 'config-approvals.operations': '',
            'config-recovery.reset': 'email + totp\npasskey',
        }
        form = ManagedSettingsForm(fields, post_data)
        self.assertTrue(form.is_valid())
        self.assertEqual(form.changes(), {
            'password_policy.require_uppercase': False, 'approvals.operations': [],
            'recovery.reset': [['email', 'totp'], ['passkey']],
        })

    def test_publish_confirmation_rate_limit_and_backend_outage_fail_closed(self):
        self.sign_in(self.admin)
        self.assertEqual(self.post_action('save', **{'config-branding.name': '待发布'}).status_code, 302)
        token = get_editor_state(self.admin)['draft']['token']
        with patch('apps.control.config_views._credential_attempt_allowed', side_effect=RedisError):
            self.assertEqual(self.post_action('publish', draft_revision=token, password=self.password).status_code, 503)
        for _ in range(5):
            self.assertEqual(self.post_action('publish', draft_revision=token, password='incorrect').status_code, 401)
        response = self.post_action('publish', draft_revision=token, password=self.password)
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response['Retry-After']), 0)
        self.assertFalse(ManagedConfigVersion.objects.exists())


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True, CONSOLE_MFA_REQUIRED=True)
class DirectoryConfigConfirmationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = get_config()
        auth = {**config.get_dict('auth'), 'directory_login': True}
        self.enterContext(patch.dict(config._config, {'auth': auth}))
        self.enterContext(patch.dict(os.environ, {'APP_ENV': 'dev'}))
        self.enterContext(patch('utils.config.managed_runtime._yaml_config', None))
        self.enterContext(patch('utils.ldap.directory_admin.check_membership', return_value=set()))
        self.now = 1_800_000_000
        self.enterContext(patch.object(mfa, '_now', side_effect=lambda: self.now))
        self.enterContext(patch.object(mfa.pyotp, 'random_base32', return_value='JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'))
        username, stable_id = 'directory-config-admin', str(uuid4())
        self.grant = DirectoryRoleGrant.objects.create(
            realm='default', subject_type='user', stable_id=stable_id, role='system', name=username,
        )
        self.shadow = resolve_principal('default', username, stable_id, create=True)
        self.assertFalse(self.shadow.has_usable_password())
        self.client = Client(enforce_csrf_checks=True)
        request = RequestFactory().post('/login')
        request.session = SessionStore()
        SessionManager.bind_directory_identity(request, username, stable_id)
        request.session.save()
        self.client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
        self.client.get(reverse('console_login'))
        activation = mfa.issue_console_activation(self.shadow)
        self.assertRedirects(self.post('console_employee'), reverse('console_mfa_activate'), fetch_redirect_response=False)
        started = self.post('console_mfa_activate', action='start', activation_code=activation)
        self.assertEqual(started.status_code, 200)
        self.totp = pyotp.TOTP(started.context['provisioning']['secret'])
        activated = self.post('console_mfa_activate', action='confirm', code=self.totp.at(self.now))
        self.assertEqual(activated.status_code, 200)
        self.recovery_code = activated.context['recovery_codes'][0]
        self.assertEqual(self.action('save', **{'config-branding.name': '目录管理发布验证'}).status_code, 302)
        self.draft = get_editor_state(self.shadow)['draft']['token']

    def post(self, route, **values):
        token = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        return self.client.post(reverse(route), {**values, 'csrfmiddlewaretoken': token})

    def action(self, action, *, expected_version=0, **values):
        return self.post('console_settings', action=action, group='站点与品牌', expected_version=expected_version, **values)

    def next_code(self):
        self.now += 30
        return self.totp.at(self.now)

    def test_directory_publication_and_both_rollbacks_each_consume_a_new_code(self):
        page = self.client.get(reverse('console_settings'))
        self.assertContains(page, 'name="totp"')
        self.assertNotContains(page, 'name="password"')
        with patch('apps.control.config_views.check_password') as check_password:
            denied = self.action('publish', draft_revision=self.draft, password='synthetic-directory-password')
            self.assertEqual(denied.status_code, 400)
            used_at_login = self.totp.at(self.now)
            denied = self.action('publish', draft_revision=self.draft, totp=used_at_login)
            self.assertNotContains(denied, f'value="{used_at_login}"', status_code=401)
            self.assertFalse(ManagedConfigVersion.objects.exists())

            code = self.next_code()
            self.assertEqual(self.action('publish', draft_revision=self.draft, totp=code).status_code, 302)
            self.assertEqual(self.action('yaml', expected_version=1, totp=code).status_code, 401)
            self.assertEqual(self.action('yaml', expected_version=1, totp=self.next_code()).status_code, 302)
            self.assertEqual(ManagedConfigVersion.objects.get(pk=2).restored_from, 0)
            self.assertEqual(self.action('rollback', expected_version=2, version=1, totp=self.next_code()).status_code, 302)
            self.assertEqual(ManagedConfigVersion.objects.get(pk=3).restored_from, 1)
        check_password.assert_not_called()

    def test_missing_recent_mfa_and_revoked_directory_role_block_publication(self):
        self.now += 301
        code = self.totp.at(self.now)
        denied = self.action('publish', draft_revision=self.draft, totp=code)
        self.assertContains(denied, reverse('console_mfa_reauth'), status_code=403)
        self.assertLess(ConsoleMFA.objects.get(user=self.shadow).last_time_step, self.now // 30)
        self.grant.delete()
        self.assertEqual(self.action('publish', draft_revision=self.draft, totp=code).status_code, 403)
        self.assertFalse(ManagedConfigVersion.objects.exists())

    def test_recovery_codes_cannot_confirm_and_totp_attempts_are_limited(self):
        remaining_codes = ConsoleMFA.objects.get(user=self.shadow).recovery_digests
        self.assertEqual(self.action('publish', draft_revision=self.draft, totp=self.recovery_code).status_code, 400)
        self.assertEqual(ConsoleMFA.objects.get(user=self.shadow).recovery_digests, remaining_codes)
        with patch('apps.control.config_views._credential_attempt_allowed', side_effect=RedisError):
            self.assertEqual(self.action('publish', draft_revision=self.draft, totp=self.next_code()).status_code, 503)
        for _ in range(5):
            self.assertEqual(self.action('publish', draft_revision=self.draft, totp='abcdef').status_code, 401)
        denied = self.action('yaml', totp=self.next_code())
        self.assertEqual(denied.status_code, 429)
        self.assertGreater(int(denied['Retry-After']), 0)
        self.assertFalse(ManagedConfigVersion.objects.exists())
