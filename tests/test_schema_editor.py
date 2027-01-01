import json
import os
import time
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.control import file_config
from apps.control.file_config import validate as validate_native_file
from apps.control.audit_models import AuditEvent
from apps.control.config_models import ManagedConfigDraft, ManagedConfigVersion
from apps.control.permissions import bootstrap_roles, grant_role
from utils.audit_logger import AuditPersistenceError
from utils.config import get_config


_OLD_SECRET = 'fixture-original-ldap-secret'
_NEW_SECRET = 'fixture-replacement-ldap-secret'
_HIDDEN = 'fixture-private-module-token'
_BACKUP = 'config-20261230-071833-120034005600.yaml'
_JOB_ID = '0123456789abcdef' * 2


@override_settings(CONTROL_ENABLED=True, SSPP_FILE_CONFIG=True, SSPP_FILE_CONFIG_WRITE=True,
                   SSPP_MANAGED_CONFIG=False, CONSOLE_MFA_REQUIRED=True,
                   PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class SchemaEditorTests(TestCase):
    password = 'synthetic-console-password'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        bootstrap_roles()
        self.user = get_user_model().objects.create_user('schema-editor', password=self.password)
        grant_role(self.user, 'system')
        self.enterContext(patch('apps.control.mfa.console_mfa_session_valid', return_value=True))
        self.recent = self.enterContext(patch('apps.control.mfa.recent_console_mfa', return_value=True))
        self.enterContext(patch.dict(os.environ, {'SSPP_RESTART_SOCKET': '/unopened/fixture-agent.sock'}))
        self.validate = self.enterContext(patch.object(file_config, 'validate'))
        self.client = Client(enforce_csrf_checks=True)
        self.sign_in(self.client, self.user)
        self.url = reverse('console_settings') + '?mode=form'
        self.source = (
            "# original note\ncontrol:\n  enabled: true\nbranding:\n  name: Original\n"
            f"ldap:\n  host: directory.example.invalid\n  base_dn: dc=example,dc=invalid\n"
            f"  login_user: fixture-service\n  login_password: '{_OLD_SECRET}'\n"
            f"private_vendor:\n  api_token: '{_HIDDEN}'\n"
        )
        self.current = {
            'text': self.source, 'revision': 'revision-before',
            'job': {'state': 'idle', 'before': _OLD_SECRET},
            'backups': [{'name': _BACKUP, 'note': _HIDDEN, 'actor': _OLD_SECRET}],
        }
        self.backup_text = self.source.replace('Original', 'Historical').replace(
            _HIDDEN, '${PREVIOUS_PRIVATE_ENV:-previous-private-value}',
        )
        self.exchange = self.enterContext(patch.object(file_config, 'exchange', side_effect=self.agent))

    def sign_in(self, client, user):
        url = reverse('console_login')
        client.get(url)
        with override_settings(CONSOLE_MFA_REQUIRED=False):
            result = client.post(url, {'username': user.username, 'password': self.password,
                                       'csrfmiddlewaretoken': client.cookies['csrftoken'].value})
        self.assertEqual(result.status_code, 302)

    def agent(self, action, **kwargs):
        if action == 'history':
            return {'text': self.backup_text}
        if action == 'apply':
            return {'id': _JOB_ID, 'state': 'applying', 'before': _OLD_SECRET}
        if action == 'status':
            return {'id': _JOB_ID, 'state': 'applying', 'before': _OLD_SECRET}
        return self.current

    def document(self, client=None):
        response = (client or self.client).get(self.url + '&document=1')
        self.assertEqual(response.status_code, 200)
        return response

    def post(self, data, client=None, *, media_type='application/json'):
        client = client or self.client
        return client.post(self.url, data, content_type=media_type,
                           HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value)

    def test_safe_document_and_markup_disclose_no_native_yaml_or_backups_metadata(self):
        response = self.document()
        data = response.json()
        self.assertEqual(data['data']['branding.name'], 'Original')
        self.assertTrue(data['uiSchema']['fields']['ldap.login_password']['secret'])
        self.assertNotIn('ldap.login_password', data['data'])
        self.assertTrue(data['sources']['ldap.login_password']['configured'])
        self.assertEqual(data['backups'], [{'name': _BACKUP, 'time': '2026-12-30 07:18:33'}])
        self.assertNotEqual(data['revision'], self.current['revision'])
        page = self.client.get(self.url)
        self.assertTemplateUsed(page, 'control/schema_form.html')
        for result in (response, page, self.client.get(self.url + '&status=1')):
            self.assertEqual(result.status_code, 200)
            self.assertIn('no-store', result.headers['Cache-Control'])
            for value in (_HIDDEN, _OLD_SECRET, 'original note', 'private_vendor'):
                self.assertNotContains(result, value)
        self.assertNotContains(page, 'name="yaml_text"')

    def test_native_console_entry_points_open_the_form_and_preserve_yaml_access(self):
        home = self.client.get(reverse('console_home'))
        self.assertContains(home, f'href="{self.url}"', count=2)
        self.assertNotContains(home, f'href="{reverse("console_settings")}"')
        notices = self.client.get(reverse('console_notices'), {'realm': 'default'})
        self.assertContains(notices, f'<a href="{self.url}">在配置中心编辑通知设置</a>', html=True)
        self.assertNotContains(notices, f'href="{reverse("console_settings")}"')
        branding = self.client.get(reverse('console_branding'), follow=True)
        self.assertEqual(branding.redirect_chain, [(reverse('console_settings') + '?group=appearance&mode=form', 302)])
        self.assertTemplateUsed(branding, 'control/schema_form.html')
        self.assertNotContains(branding, _OLD_SECRET)
        self.assertTemplateUsed(self.client.get(reverse('console_settings') + '?mode=yaml'), 'control/file_config.html')

    def test_preview_apply_replaces_only_submitted_paths_and_masks_values(self):
        revision = self.document().json()['revision']
        changes = {'branding.name': 'Updated', 'ldap.login_password': _NEW_SECRET}
        preview = self.post(dict(action='preview', revision=revision, changes=changes, remove=[]))
        self.assertEqual(preview.status_code, 200, preview.content)
        data = preview.json()
        by_path = {item['path']: item for item in data['diff']}
        self.assertEqual(by_path['branding.name']['before'], 'Original')
        self.assertEqual(by_path['branding.name']['after'], 'Updated')
        secret = by_path['ldap.login_password']
        self.assertEqual((secret['before'], secret['after'], secret['secret']), (True, True, True))
        self.assertFalse(data['hidden_changes'])
        for value in (_OLD_SECRET, _NEW_SECRET, _HIDDEN, 'original note'):
            self.assertNotContains(preview, value)
        submitted = dict(action='apply', revision=revision, changes=changes, remove=[], proof=data['proof'])
        self.assertEqual(self.post({**submitted, 'changes': changes | {'branding.name': 'Changed again'}}).status_code, 409)
        self.assertEqual(self.post(submitted).json()['job'], _JOB_ID)
        self.exchange.assert_called_with('apply', revision=self.current['revision'], text=self.source.replace(
            'Original', 'Updated',
        ).replace(_OLD_SECRET, _NEW_SECRET), actor=self.user.username, note='')
        self.validate.assert_called()
        self.assertFalse(ManagedConfigVersion.objects.exists())
        self.assertFalse(ManagedConfigDraft.objects.exists())

    def test_restore_previews_public_fields_and_warns_of_private_differences(self):
        revision = self.document().json()['revision']
        preview = self.post(dict(action='history', backup=_BACKUP, revision=revision))
        data = preview.json()
        self.assertTrue(data['hidden_changes'])
        self.assertEqual([row['path'] for row in data['diff']], ['branding.name'])
        for value in (_HIDDEN, _OLD_SECRET, 'previous-private-value', 'private_vendor'):
            self.assertNotContains(preview, value)
        restored = self.post(dict(action='apply', backup=_BACKUP, revision=revision, proof=data['proof']))
        self.assertEqual(restored.json()['job'], _JOB_ID)
        self.exchange.assert_called_with('apply', revision=self.current['revision'], text=self.backup_text,
                                         actor=self.user.username, note='')

    def test_secret_preview_hints_are_separate_from_the_edit_and_status(self):
        path = 'oauth_providers.oidc.client_secret'
        previous = 'old1-secret-material-tail'
        replacement = 'new1-secret-material-last'
        for before, hint in ((previous, 'old1****tail'), ('${OIDC_CLIENT_SECRET}', None)):
            with self.subTest(before=before), patch.dict(os.environ, OIDC_CLIENT_SECRET='fixture-env-client-secret'):
                self.current['text'] = self.source + f"oauth_providers:\n  oidc:\n    client_secret: '{before}'\n"
                document = self.document().json()
                self.assertNotIn(path, document['data'])
                self.assertEqual(document['sources'][path].get('credential_hint'), hint)
                changes = dict(revision=document['revision'], changes={path: replacement}, remove=[])
                preview = self.post(dict(action='preview', **changes))
                self.assertEqual(preview.status_code, 200, preview.content)
                result = preview.json()
                row, = result['diff']
                self.assertEqual(row['path'], path)
                self.assertEqual((row['secret'], row['before'], row['after']), (True, True, True))
                self.assertEqual(row.get('before_credential_hint'), hint)
                self.assertEqual(row.get('before_reference'), before if hint is None else None)
                self.assertEqual(row['after_credential_hint'], 'new1****last')
                for value in (previous, replacement, 'fixture-env-client-secret'):
                    self.assertNotContains(preview, value)
                self.assertEqual(self.post(dict(action='apply', proof=result['proof'], **changes)).json()['job'], _JOB_ID)
                submitted = yaml.safe_load(self.exchange.call_args.kwargs['text'])
                self.assertEqual(submitted['oauth_providers']['oidc']['client_secret'], replacement)

    def test_form_and_backup_previews_show_reference_names_and_preserve_original_yaml(self):
        path = 'oauth_providers.feishu.app_secret'
        reference = '${DEPLOYMENT_FEISHU_SECRET:original-fallback-value}'
        self.current['text'] = self.source + f"oauth_providers:\n  feishu:\n    app_secret: '{reference}'\n"
        self.backup_text = self.current['text'].replace(reference, '${PREVIOUS_SECRET:backup-fallback-value}')
        with patch.dict(os.environ, DEPLOYMENT_FEISHU_SECRET='resolved-current-credential',
                        PREVIOUS_SECRET='resolved-backup-credential'):
            revision = self.document().json()['revision']
            response = self.post(dict(action='history', revision=revision, backup=_BACKUP))
            self.assertEqual(response.status_code, 200, response.content)
            row, = response.json()['diff']
            self.assertEqual(row['path'], path)
            self.assertEqual((row['before_reference'], row['after_reference']),
                             ('${DEPLOYMENT_FEISHU_SECRET}', '${PREVIOUS_SECRET}'))
            self.assertNotIn('before_credential_hint', row)
            self.assertNotIn('after_credential_hint', row)
            for prohibited in ('original-fallback-value', 'backup-fallback-value', 'resolved-current-credential',
                               'resolved-backup-credential'):
                self.assertNotContains(response, prohibited)
            changes = dict(revision=revision, changes={'branding.name': 'Updated'}, remove=[])
            preview = self.post(dict(action='preview', **changes))
            self.assertEqual(preview.status_code, 200, preview.content)
            applied = self.post(dict(action='apply', proof=preview.json()['proof'], **changes))
            self.assertEqual(applied.status_code, 200, applied.content)
            submitted = yaml.safe_load(self.exchange.call_args.kwargs['text'])
            self.assertEqual(submitted['oauth_providers']['feishu']['app_secret'], reference)

    def test_diff_masks_a_value_that_becomes_private_in_the_candidate(self):
        self.current['text'] = self.source.replace('Original', _NEW_SECRET)
        revision = self.document().json()['revision']
        preview = self.post({'action': 'preview', 'revision': revision,
                             'changes': {'branding.name': 'Updated', 'ldap.login_password': _NEW_SECRET},
                             'remove': []})
        self.assertNotContains(preview, _NEW_SECRET)
        self.assertTrue(next(row for row in preview.json()['diff'] if row['path'] == 'branding.name')['secret'])

    def twilio_source(self, **values):
        data = deepcopy(get_config().to_dict())
        data['control'].update(enabled=True, database={'engine': 'sqlite', 'name': 'fixture-control.sqlite3'})
        data['notifications']['expiry']['sms']['mobile_attribute'] = 'mobile'
        data['sms'].update(enabled=False, provider='mock', twilio={
            'account_sid': 'AC' + 'a' * 32, 'api_key_sid': 'SK' + 'b' * 32,
            'messaging_service_sid': 'MG' + 'c' * 32, **values,
        })
        self.current['text'] = yaml.safe_dump(data)
        self.validate.side_effect = validate_native_file

    def test_sms_preview_names_a_missing_credential_only_when_sms_is_enabled(self):
        baseline = deepcopy(get_config().to_dict())
        self.twilio_source()
        revision = self.document().json()['revision']
        base = {'action': 'preview', 'revision': revision, 'remove': []}
        with patch.dict(os.environ, {'APP_ENV': 'dev'}):
            staged = self.post({**base, 'changes': {'sms.provider': 'twilio'}})
            self.assertEqual(staged.status_code, 200, staged.content)
            for enabled in (
                {'sms.enabled': True},
                {'recovery.reset': [['sms']], 'recovery.directory.sms_attribute': 'mobile'},
                {'notifications.expiry.sms.enabled': True},
            ):
                with self.subTest(enabled=enabled):
                    rejected = self.post({**base, 'changes': {'sms.provider': 'twilio', **enabled}})
                    self.assertEqual(rejected.status_code, 400, rejected.content)
                    self.assertEqual(rejected.json()['errors'], [{'path': 'sms.twilio.api_key_secret', 'code': 'required'}])
                    self.assertNotIn('proof', rejected.json())
                    self.assertNotContains(rejected, 'AC' + 'a' * 32, status_code=400)
        self.assertTrue(all(call.args == ('read',) for call in self.exchange.call_args_list))
        self.assertEqual(get_config().to_dict(), baseline)

    def test_sms_preview_preserves_write_only_environment_reference(self):
        variable = 'SSPP_SMS_TWILIO_API_KEY_SECRET'
        self.twilio_source(api_key_secret='${' + variable + '}')
        base = {'action': 'preview', 'revision': self.document().json()['revision'], 'remove': [], 'changes': {
            'sms.provider': 'twilio', 'sms.enabled': True, 'sms.twilio.api_key_secret': ' ',
        }}
        with patch.dict(os.environ, {'APP_ENV': 'dev', variable: ''}):
            missing_environment = self.post(base)
        self.assertEqual(missing_environment.status_code, 400, missing_environment.content)
        self.assertEqual(missing_environment.json()['errors'], [{'path': 'sms.twilio.api_key_secret', 'code': 'invalid'}])
        self.assertNotContains(missing_environment, variable, status_code=400)

        with patch.dict(os.environ, {'APP_ENV': 'dev', variable: _NEW_SECRET}):
            valid = self.post(base)
        self.assertEqual(valid.status_code, 200, valid.content)
        self.assertNotContains(valid, _NEW_SECRET)
        self.assertNotContains(valid, variable)
        self.assertNotIn('sms.twilio.api_key_secret', {row['path'] for row in valid.json()['diff']})
        self.assertTrue(all(call.args == ('read',) for call in self.exchange.call_args_list))

    def test_preview_masks_runtime_errors_for_unprojected_sms_paths(self):
        path = 'sms.fixture.unprojected_secret'
        self.validate.side_effect = file_config.FileValidationError(_NEW_SECRET, field=path, missing=True)
        rejected = self.post({'action': 'preview', 'revision': self.document().json()['revision'],
                              'changes': {'branding.name': 'Other'}, 'remove': []})
        self.assertEqual(rejected.status_code, 400)
        self.assertNotIn('errors', rejected.json())
        self.assertNotContains(rejected, path, status_code=400)
        self.assertNotContains(rejected, _NEW_SECRET, status_code=400)

    def test_backup_uses_the_agent_and_apply_requires_audit(self):
        revision = self.document().json()['revision']
        backup = self.post({'action': 'backup', 'revision': revision, 'note': 'Routine backup'})
        self.assertEqual(backup.status_code, 200)
        self.assertNotContains(backup, _HIDDEN)
        self.assertNotContains(backup, 'Routine backup')
        self.exchange.assert_any_call('backup', revision=self.current['revision'], actor=self.user.username,
                                      note='Routine backup')
        self.assertTrue(AuditEvent.objects.filter(data__operation='config_file_backup', data__status='requested').exists())
        mutation = {'revision': revision, 'changes': {'branding.name': 'New name'}, 'remove': []}
        proof = self.post({'action': 'preview', **mutation}).json()['proof']
        with patch('apps.control.schema_editor._audit', side_effect=AuditPersistenceError):
            denied = self.post({'action': 'apply', 'proof': proof, **mutation})
        self.assertEqual((denied.status_code, denied.json()['code']), (503, 'unavailable'))
        self.assertNotIn('apply', [call.args[0] for call in self.exchange.call_args_list])

    def test_read_only_mode_uses_mounted_source_and_rejects_all_writes(self):
        with TemporaryDirectory() as directory:
            file = Path(directory) / 'config.yaml'
            file.write_text(self.source, encoding='utf-8')
            with override_settings(CONFIG_FILE=file, SSPP_FILE_CONFIG_WRITE=False):
                self.assertRedirects(self.client.get(reverse('console_settings') + '?mode=yaml'),
                                     self.url, fetch_redirect_response=False)
                data = self.document().json()
                self.assertTrue(data['read_only'])
                self.assertEqual(data['data']['branding.name'], 'Original')
                self.assertNotIn('ldap.login_password', data['data'])
                self.assertEqual(data['backups'], [])
                for operation in ('preview', 'apply', 'backup', 'history'):
                    response = self.post({'action': operation})
                    self.assertEqual((response.status_code, response.json()['code']), (403, 'read_only'))
                self.exchange.assert_not_called()

    def test_unavailable_agent_falls_back_to_mounted_source_and_cannot_commit(self):
        with TemporaryDirectory() as directory:
            file = Path(directory) / 'config.yaml'
            file.write_text(self.source, encoding='utf-8')
            self.exchange.side_effect = file_config.FileError('unavailable')
            with override_settings(CONFIG_FILE=file):
                data = self.document().json()
                self.assertTrue(data['read_only'])
                response = self.post({'action': 'backup', 'revision': data['revision']})
                self.assertEqual(response.status_code, 503)
                self.assertTrue(all(call.args == ('read',) for call in self.exchange.call_args_list))

    def test_forged_paths_stale_revisions_and_expired_preview_fail_without_echo(self):
        revision = self.document().json()['revision']
        preview_request = {'action': 'preview', 'revision': revision, 'changes': {'branding.name': 'Other'}, 'remove': []}
        forged = preview_request | {'changes': {'private_vendor.api_token': _NEW_SECRET}}
        result = self.post(forged)
        self.assertNotContains(result, _NEW_SECRET, status_code=400)
        duplicate = json.dumps(preview_request)[:-1] + ', "action": "apply"}'
        self.assertEqual(self.post(duplicate).status_code, 400)
        proof = self.post(preview_request).json()['proof']
        mutation = preview_request | {'action': 'apply', 'proof': proof}
        future = time.time() + 601
        with patch('django.core.signing.time.time', return_value=future):
            rejected = self.post(mutation)
        self.assertEqual((rejected.status_code, rejected.json()['code']), (409, 'preview_invalid'))
        self.current['revision'] = 'moved-by-other-admin'
        stale = self.post(mutation)
        self.assertEqual((stale.status_code, stale.json()['code']), (409, 'conflict'))
        self.assertNotIn('revision', stale.json())
        self.assertTrue(all(call.args == ('read',) for call in self.exchange.call_args_list))

    def test_explicit_remove_and_preview_proof_are_scoped_to_one_administrator(self):
        other = get_user_model().objects.create_user('other-schema-editor', password=self.password)
        grant_role(other, 'system')
        client = Client(enforce_csrf_checks=True)
        self.sign_in(client, other)
        revision = self.document().json()['revision']
        values = {'action': 'preview', 'revision': revision, 'changes': {}, 'remove': ['branding.name']}
        preview = self.post(values).json()
        branding = next(row for row in preview['diff'] if row['path'] == 'branding.name')
        self.assertIs(branding['before_present'], True)
        self.assertIs(branding['after_present'], False)
        submitted = dict(values, action='apply', proof=preview['proof'])
        other_revision = self.document(client).json()['revision']
        self.assertNotEqual(revision, other_revision)
        rejected = self.post(dict(submitted, revision=other_revision), client)
        self.assertEqual((rejected.status_code, rejected.json()['code']), (409, 'preview_invalid'))
        self.assertEqual(self.post(submitted).json()['job'], _JOB_ID)
        written = self.exchange.call_args.kwargs['text']
        self.assertIn('# original note', written)
        self.assertIn(_HIDDEN, written)
        self.assertNotIn('name: Original', written)

    def test_recent_mfa_and_csrf_apply_before_loading_the_file(self):
        self.recent.return_value = False
        for endpoint in ('document', 'csrf', 'status'):
            response = self.client.get(f'{self.url}&{endpoint}=1')
            self.assertEqual((response.status_code, response.json()['code']), (403, 'reauth_required'))
            self.assertNotContains(response, _OLD_SECRET, status_code=403)
        self.assertEqual(self.post({'action': 'preview'}).json()['code'], 'reauth_required')
        self.recent.return_value = True
        denied = self.client.post(self.url, {'action': 'preview'}, content_type='application/json')
        self.assertEqual(denied.status_code, 403)
        self.exchange.assert_not_called()
