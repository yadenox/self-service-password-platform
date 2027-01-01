import re
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.control import file_config
from apps.control.permissions import bootstrap_roles, grant_role
from apps.control.config_models import ManagedConfigDraft, ManagedConfigVersion


@override_settings(CONTROL_ENABLED=True, SSPP_FILE_CONFIG=True, SSPP_FILE_CONFIG_WRITE=True, SSPP_MANAGED_CONFIG=False,
                   CONSOLE_MFA_REQUIRED=False, PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class FileConsoleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        bootstrap_roles()
        user = get_user_model().objects.create_user('file-test', password='offline-test')
        grant_role(user, 'system')
        login = reverse('console_login')
        self.client.post(login, {'username': user.username, 'password': 'offline-test'})
        self.url = reverse('console_settings')
        self.text = "# header\r\ncontrol:\r\n  enabled: true\r\ncustom: 'fixture'\r\nsecret: ${NAME}\r\n"
        self.current = dict(text=self.text, revision='rev', job={'state': 'idle'}, backups=[{'name': 'v1'}])
        self.exchange = self.enterContext(patch.object(file_config, 'exchange', return_value=self.current))
        self.enterContext(patch('apps.control.mfa.console_mfa_session_valid', return_value=True))

    def post(self, action, **data):
        return self.client.post(self.url, {'revision': 'rev', 'action': action, **data})

    def test_startup_validator_rejects_incomplete_file(self):
        with self.assertRaises(file_config.ConfigYamlError):
            file_config.validate('control: {enabled: true}')

    def test_requires_mfa(self):
        self.assertEqual(self.client.get(self.url).status_code, 403)
        with override_settings(CONSOLE_MFA_REQUIRED=True):
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertEqual(self.client.get(self.url + '?csrf=1').status_code, 403)
        self.exchange.assert_not_called()

    def enable(self):
        self.enterContext(override_settings(CONSOLE_MFA_REQUIRED=True))
        self.enterContext(patch('apps.control.mfa.recent_console_mfa', return_value=True))
        self.enterContext(patch.object(file_config.ConfigManager, 'validate', return_value=True))
        self.enterContext(patch.object(file_config, 'build_runtime_settings', return_value={'CONTROL_ENABLED': True}))

    def test_editor_retry_token_requires_same_console_permissions(self):
        self.enable()
        response = self.client.get(self.url + '?csrf=1')
        self.assertTrue(response.json()['token'])
        self.assertEqual(response.json()['actor'], str(get_user_model().objects.get(username='file-test').pk))
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.exchange.assert_not_called()

    def test_editor_json_preview_and_apply(self):
        self.enable()
        headers = {'HTTP_ACCEPT': 'application/json'}
        source = self.text.replace('fixture', '<example>')
        data = dict(action='preview', yaml_text=source, revision='rev')
        response = self.client.post(self.url, data, **headers)
        self.assertIn('no-store', response.headers['Cache-Control'])
        preview = response.json()['preview']
        self.assertIn('&lt;example&gt;', preview)
        self.assertNotIn('<example>', preview)
        self.assertNotIn('text', response.json())
        proof = re.search(r'name="proof" value="([^"]+)"', preview).group(1)
        data.update(action='apply', proof=proof)
        self.exchange.side_effect = [self.current, {'id': 'new', 'state': 'applying'}]
        self.assertEqual(self.client.post(self.url, data, **headers).json()['job'], 'new')
        self.exchange.assert_called_with('apply', revision='rev', text=source, actor='file-test', note='')

    def test_editor_json_conflict_and_agent_failure(self):
        self.enable()
        data = dict(action='preview', yaml_text='draft: private', revision='old')
        for status in (409, 503):
            if status == 503:
                self.exchange.side_effect = file_config.FileError('unavailable')
            response = self.client.post(self.url, data, HTTP_ACCEPT='application/json')
            self.assertEqual(response.status_code, status)
            self.assertIn('error', response.json())
            self.assertNotIn('preview', response.json())
            self.assertNotIn(b'private', response.content)
            if status == 409:
                self.assertEqual(response.json()['revision'], 'rev')

    def test_multibyte_yaml_fits_gateway_limit(self):
        self.enable()
        self.assertContains(self.client.get(self.url), 'enctype="multipart/form-data"')
        source = '# ' + '中文' * 80000 + '\ncontrol: {enabled: true}\n'
        data = dict(action='check', yaml_text=source, revision='rev')
        self.assertGreater(len(urlencode(data)), 1024 * 1024)
        response = self.client.post(self.url, data, HTTP_ACCEPT='application/json')
        self.assertLess(int(response.wsgi_request.META['CONTENT_LENGTH']), 1024 * 1024)
        self.assertIn('notice', response.json())

    def test_roundtrip_and_signed_preview(self):
        self.enable()
        page = self.client.get(self.url)
        self.assertEqual(page.context['text'], self.text)
        self.assertIn('no-store', page.headers['Cache-Control'])
        self.assertNotContains(page, '更新凭据')
        self.assertNotContains(page, '保存草稿')
        self.assertEqual(self.client.get(reverse('console_deployment_yaml')).status_code, 404)
        source = self.text.replace('fixture', 'modified')
        preview = self.post('preview', yaml_text=source.replace('\r\n', '\n'))
        self.assertContains(preview, '保存并应用')
        proof = preview.context['proof']
        self.assertEqual(self.post('apply', yaml_text=self.text, proof=proof).status_code, 409)
        self.assertEqual(self.post('apply', yaml_text=source, proof=proof).status_code, 200)
        self.exchange.assert_called_with('apply', revision='rev', text=source, actor='file-test', note='')
        self.assertFalse(ManagedConfigDraft.objects.exists())
        self.assertFalse(ManagedConfigVersion.objects.exists())

    def test_rejects_stale_and_invalid_yaml(self):
        self.enable()
        self.assertEqual(self.post('preview', revision='old', yaml_text=self.text).status_code, 409)
        for source in ('a: [', 'a: 1\na: 2', ''):
            self.assertEqual(self.post('preview', yaml_text=source).status_code, 400)
        self.assertTrue(all(call.args == ('read',) for call in self.exchange.call_args_list))

    def test_conflict_keeps_edits_and_requires_preview_against_latest_file(self):
        self.enable()
        draft = self.text.replace('fixture', 'my-edit')
        proof = self.post('preview', yaml_text=draft).context['proof']
        self.current.update(revision='rev2', text=self.text.replace('fixture', 'other-edit'))
        for action in ('check', 'preview', 'apply'):
            with self.subTest(action=action):
                response = self.post(action, yaml_text=draft, proof=proof)
                self.assertContains(response, 'my-edit', status_code=409)
                self.assertEqual(response.context['text'], draft)
                self.assertEqual(response.context['revision'], 'rev2')
                self.assertContains(response, '请重新预览差异', status_code=409)
                self.assertContains(response, 'data-unsaved', status_code=409)
                self.assertNotContains(response, 'name="proof"', status_code=409)
                self.assertNotContains(response, 'value="apply"', status_code=409)
                self.assertIn('no-store', response.headers['Cache-Control'])
        retry = dict(revision=response.context['revision'], yaml_text=response.context['text'])
        self.assertEqual(self.post('apply', proof=proof, **retry).status_code, 409)
        self.assertTrue(all(call.args == ('read',) for call in self.exchange.call_args_list))
        preview = self.post('preview', **retry)
        self.assertIn('other-edit', preview.context['comparison'])
        self.assertIn('my-edit', preview.context['comparison'])
        self.post('apply', proof=preview.context['proof'], **retry)
        self.exchange.assert_called_with('apply', revision='rev2', text=draft, actor='file-test', note='')

    def test_concurrent_restart_does_not_refresh_away_editor(self):
        self.enable()
        for state, revision in [('applying', 'old'), ('recovering', 'rev')]:
            with self.subTest(state=state):
                self.current['job'] = {'state': state, 'id': 'another-job'}
                self.assertContains(self.client.get(self.url), 'id="file-job"')
                response = self.post('preview', revision=revision, yaml_text='a: unfinished [')
                self.assertContains(response, 'unfinished', status_code=409)
                self.assertNotContains(response, 'id="file-job"', status_code=409)
                self.assertNotContains(response, 'name="proof"', status_code=409)

    def test_write_time_conflict_preserves_draft(self):
        self.enable()
        draft = self.text.replace('fixture', 'my-edit')
        proof = self.post('preview', yaml_text=draft).context['proof']
        self.exchange.side_effect = [self.current, file_config.FileError('conflict')]
        response = self.post('apply', yaml_text=draft, proof=proof)
        self.assertContains(response, 'my-edit', status_code=409)
        self.assertContains(response, 'data-unsaved', status_code=409)
        self.assertNotContains(response, 'name="proof"', status_code=409)
        self.assertEqual([call.args[0] for call in self.exchange.call_args_list].count('apply'), 1)

    def test_restore_uses_backup_bytes(self):
        self.enable()
        self.exchange.side_effect = lambda action, **kw: {'text':'a: restored\n'} if action == 'history' else self.current
        preview = self.post('history', backup='v1')
        self.assertContains(preview, '确认回档')
        self.post('apply', backup='v1', proof=preview.context['proof'])
        self.exchange.assert_called_with('apply', revision='rev', text='a: restored\n', actor='file-test', note='')
