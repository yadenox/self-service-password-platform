import os
from copy import deepcopy
from unittest.mock import patch

import yaml

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.control import config_store, restart
from apps.control.config_forms import ManagedSettingsForm
from apps.control.config_yaml import ConfigYamlError, load_yaml_mapping
from apps.control.permissions import bootstrap_roles, grant_role
from utils.config import get_config
from utils.config.managed import describe_managed_fields, merge_overrides


class SafeConfigYamlTests(SimpleTestCase):
    def test_annotated_multiline_and_missing_fields_are_lossless(self):
        from apps.control.config_yaml import dump_managed_yaml, parse_managed_yaml

        text = "line one\n# line two: no\nline three"
        fields = [
            dict(path="demo.body", label="正文", kind="textarea", value=text, secret=False, read_only=False),
            dict(path="demo.token", label="密钥", kind="text", value="private-marker", secret=True, read_only=False),
            dict(path="demo.optional", label="备注", kind="text", value=None, secret=False, read_only=False),
        ]
        source = dump_managed_yaml(fields)
        self.assertNotIn("private-marker", source)
        self.assertNotIn("optional:", source)
        self.assertEqual(load_yaml_mapping(source), {"demo": {"body": text}})
        self.assertEqual(parse_managed_yaml(source, fields), {})

    def test_source_projection_and_unspecified_defaults(self):
        from apps.control.config_documents import editor_text
        from utils.config.config_manager import ConfigManager
        baseline = ConfigManager()
        baseline._yaml_source = """ldap:
  # 目录主机
  host: 'old.example'  # 主库

  port: 636
  login_password: private-marker
cache:
  redis: other-private-value
"""
        rows = [dict(path='ldap.' + name, value=value, label=name, kind='text', source=source,
                     read_only=False, secret=False, module_id='default.ldap')
                for name, value, source in [('host', 'new.example', 'managed'), ('port', 636, 'deployment'),
                                             ('read_hosts', [], 'default')]]
        text = editor_text(rows, baseline, {}, 'default.ldap')
        self.assertEqual(load_yaml_mapping(text), {'ldap': {'host': 'new.example', 'port': 636}})
        self.assertIn("host: 'new.example'", text)
        self.assertIn('# 目录主机', text)
        self.assertIn('# 主库', text)
        self.assertNotIn('private', text)
        self.assertNotIn('默认值', text)
        self.assertNotIn('部署值', text)
        raw = "# 自定义\nldap:\n    port: 636\n\n    host: \"new.example\"\n"
        self.assertEqual(editor_text(rows, baseline, {'default.ldap': raw}, 'default.ldap'), raw)
        self.assertIn('自定义', editor_text(rows, baseline, {'default.ldap': raw}, '*'))
        self.assertNotIn('new.example', editor_text(rows[1:], baseline, {'default.ldap': raw}, 'default.ldap'))

    def test_native_mapping_keeps_placeholder_and_types(self):
        self.assertEqual(load_yaml_mapping('source: ${URL}\nlimit: 30\nflags: [false, true]\n'), {
            'source': '${URL}', 'limit': 30, 'flags': [False, True],
        })
        self.assertEqual(load_yaml_mapping('# no changes\n'), {})
        self.assertEqual(load_yaml_mapping('{}'), {})

    def test_invalid_document_never_reports_input_contents(self):
        cases = [
            'duplicate: 1\nduplicate: private-marker', 'base: &key private-marker\nuse: *key',
            'base: &key private-marker', 'a: private-marker\n---\nb: 2', 'a: !unsupported private-marker',
            '[private-marker]', 'null', '1: private-marker', 'a: .inf\nb: private-marker',
            'a: [private-marker\n', '%YAML 1.1\n---\na: private-marker',
        ]
        for source in cases:
            with self.subTest(source=source), self.assertRaises(ConfigYamlError) as error:
                load_yaml_mapping(source)
            self.assertNotIn('private-marker', str(error.exception))
        with self.assertRaisesRegex(ConfigYamlError, '第 [0-9]+ 行第 [0-9]+ 列'):
            load_yaml_mapping('a: [private-marker\n')

    def test_yaml_size_depth_and_node_count_are_bounded(self):
        for text, limits in (
            ('a: 中文', {'max_bytes': 6}),
            ('a: {b: {c: {d: 1}}}', {'max_depth': 3}),
            ('a: [1, 2, 3, 4]', {'max_nodes': 5}),
        ):
            with self.subTest(limits=limits), self.assertRaises(ConfigYamlError):
                load_yaml_mapping(text, **limits)


class ManagedFormRoundTripTests(SimpleTestCase):
    def form_patch(self, baseline, field, submitted):
        description = [item for item in describe_managed_fields(baseline) if item['path'] == field]
        form = ManagedSettingsForm(description, {f'config-{field}': submitted})
        self.assertTrue(form.is_valid(), form.errors)
        return form, form.changes()

    def test_missing_choice_and_list_keep_the_deployed_value(self):
        baseline = deepcopy(get_config().to_dict())
        baseline['sms']['provider'] = 'mock'
        baseline['password_policy']['forbidden_patterns'] = None
        sms, choices = self.form_patch(baseline, 'sms.provider', '')
        self.assertEqual(sms.fields['sms.provider'].choices[0][0], '')
        self.assertEqual(choices, {})
        self.assertEqual(self.form_patch(baseline, 'password_policy.forbidden_patterns', '')[1], {})

    def test_literal_rules_and_protected_entries_keep_existing_whitespace(self):
        baseline = deepcopy(get_config().to_dict())
        baseline['password_policy']['forbidden_patterns'] = [' literal word ']
        self.assertEqual(self.form_patch(baseline, 'password_policy.forbidden_patterns', ' literal word ')[1], {})
        self.assertEqual(self.form_patch(baseline, 'password_policy.forbidden_patterns', '')[1], {
            'password_policy.forbidden_patterns': [],
        })
        protected = 'ldap.security.protected_users'
        baseline['ldap']['security']['protected_users'] = [' deployment-user ']
        _, changes = self.form_patch(baseline, protected, ' deployment-user \r\nadditional-user')
        self.assertEqual(merge_overrides(baseline, changes).get(protected), [' deployment-user ', 'additional-user'])


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True, CONSOLE_MFA_REQUIRED=False,
                   PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ManagedYamlConsoleTests(TestCase):
    password = 'offline-yaml-console-password'
    brand = '站点与品牌'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.baseline = deepcopy(get_config().to_dict())
        self.enterContext(patch.object(get_config(), '_config', self.baseline))
        self.enterContext(patch('utils.config.managed_runtime._yaml_config', None))
        self.enterContext(patch('utils.config.managed_runtime._running_version', None))
        self.enterContext(patch.dict(os.environ, {'APP_ENV': 'dev'}))
        self.enterContext(patch.object(restart, 'status', return_value={
            'state': 'unavailable', 'id': '', 'version': 0, 'mode': '', 'reason': 'socket_unavailable',
        }))
        bootstrap_roles()
        self.user = get_user_model().objects.create_user('managed-yaml-admin', password=self.password)
        grant_role(self.user, 'system')
        self.url = reverse('console_settings')
        self.client = Client(enforce_csrf_checks=True)

    def login(self, user=None):
        url = reverse('console_login')
        self.client.get(url)
        accepted = self.client.post(url, {'username': (user or self.user).username, 'password': self.password,
                                          'csrfmiddlewaretoken': self.client.cookies['csrftoken'].value})
        self.assertRedirects(accepted, reverse('console_home'), fetch_redirect_response=False)

    def submit(self, action='save', *, mode='yaml', group=None, **fields):
        return self.client.post(self.url, {'action': action, 'mode': mode, 'group': group or self.brand,
            'expected_version': 0, 'draft_revision': '', 'csrfmiddlewaretoken': self.client.cookies['csrftoken'].value,
            **fields,
        })

    def draft(self):
        return config_store.get_editor_state(self.user)['draft']

    def test_edit_notes_publish_no_restart_and_restore_history(self):
        self.login()
        def page():
            return self.client.get(self.url, {'group': self.brand, 'mode': 'yaml'})

        original = page().context['yaml_text']
        first = '# 第一行说明\n\n' + original
        second = '# 新的说明\n' + original
        for version, source in enumerate((first, second)):
            preview = self.submit('preview', yaml_text=source, expected_version=version)
            self.assertEqual(preview.context['yaml_text'], source)
            self.assertTrue(preview.context['text_only'])
            self.assertEqual(self.submit(yaml_text=source, expected_version=version).status_code, 302)
            draft = self.draft()
            self.assertEqual(draft['overrides'], {})
            self.assertEqual(page().context['yaml_text'], source)
            self.assertEqual(self.submit('publish', expected_version=version, password=self.password,
                                         draft_revision=draft['token']).status_code, 302)
            self.assertFalse(page().context['restart_pending'])
            self.assertEqual(page().context['yaml_text'], source)
        config_store.rollback(self.user, 1, expected_version=2)
        self.assertEqual(page().context['yaml_text'], first)
        self.assertFalse(page().context['restart_pending'])
        self.assertNotIn('第一行说明', config_store.ManagedConfigVersion.objects.get(pk=1).encrypted_overrides)

    def test_business_change_and_secret_comment_boundaries(self):
        self.login()
        for comment in ('# password: value-private', '# 口令 value-private', '# app_secret: value-private'):
            error = self.submit(yaml_text='branding:\n  name: Demo  ' + comment)
            self.assertNotContains(error, 'value-private', status_code=400)
            self.assertIsNone(self.draft())
        source = "branding:\n  # 管理员的说明\n  name: 'Name A'  # 页面标题\n"
        self.assertEqual(self.submit(yaml_text=source).status_code, 302)
        page = self.client.get(self.url, {'group': self.brand, 'mode': 'yaml'})
        self.assertIn("name: 'Name A'", page.context['yaml_text'])
        self.assertIn('# 管理员的说明', page.context['yaml_text'])
        self.assertFalse(page.context['text_only'])
        config_store.publish(self.user, expected_version=0, draft_token=self.draft()['token'])
        self.assertTrue(self.client.get(self.url).context['restart_pending'])

    def test_mode_and_csrf_follow_existing_system_boundary(self):
        self.assertRedirects(self.client.get(self.url, {'mode': 'yaml-all'}), reverse('console_login'),
                             fetch_redirect_response=False)
        auditor = get_user_model().objects.create_user('managed-yaml-auditor', password=self.password)
        grant_role(auditor, 'auditor', 'default')
        self.login(auditor)
        self.assertEqual(self.client.get(self.url, {'mode': 'yaml-all'}).status_code, 403)
        self.client = Client(enforce_csrf_checks=True)
        self.login()
        self.assertEqual(self.client.post(self.url, {
            'action': 'save', 'mode': 'yaml', 'group': self.brand, 'yaml_text': 'branding: {name: Test}',
        }).status_code, 403)
        self.assertIsNone(self.draft())

    def test_yaml_render_and_no_op_roundtrip_preserve_defaults_without_new_draft(self):
        self.login()
        for mode in ('yaml', 'yaml-all'):
            with self.subTest(mode=mode):
                page = self.client.get(self.url, {'mode': mode, 'group': self.brand})
                self.assertEqual(page.status_code, 200)
                document = page.context['yaml_text']
                self.assertIn('branding', load_yaml_mapping(document))
                self.assertNotIn('offline-service-password', document)
                self.assertNotIn('login_password:', document)
                if mode == 'yaml-all':
                    self.assertIn('base_dn', load_yaml_mapping(document)['ldap'])
                    self.assertNotIn('# base_dn:', document)
                self.assertEqual(self.submit(mode=mode, yaml_text=document).status_code, 302)
                self.assertIsNone(self.draft())

    def test_main_document_and_non_destructive_insertions(self):
        self.login()
        page = self.client.get(self.url)
        self.assertEqual(page.context['settings_mode'], 'yaml-all')
        for text in ('配置目录', '添加配置段', 'credential-search', 'config-document.js', '目录连接检查'):
            self.assertContains(page, text)
        self.assertNotContains(page, 'data-config-module-sidebar')
        self.assertNotContains(page, '查看配置示例')
        samples = {s['id']: s['text'] for s in page.context['document_tools']['sections']}
        for label in ('短信验证码配置', 'OAuth用户标识字段映射配置', '应用基础配置'):
            self.assertNotIn(label, samples['session-rate-limiting'])
        self.assertIn('短信签名', samples['sms.aliyun'])
        self.assertNotIn('access_key_secret', samples['sms.aliyun'])
        group = 'default.oauth_providers.wework'
        self.assertIn('应用 AgentId', samples[group])
        source = "# note\noauth_providers:\n    wework:\n        agent_id: '001'  # keep\n"

        def insert(text):
            return self.client.post(self.url, {
                'action': 'insert-section', 'group': group, 'yaml_text': text,
                'csrfmiddlewaretoken': self.client.cookies['csrftoken'].value,
            })

        result = insert(source)
        self.assertNotContains(result, '001')
        lines = source.split('\n')
        for patch in result.json()['patches']:
            lines.insert(patch['line'], patch['text'])
        new = '\n'.join(lines)
        self.assertIn("# note\noauth_providers:", new)
        self.assertIn("agent_id: '001'  # keep", new)
        self.assertIn('corp_id', load_yaml_mapping(new)['oauth_providers']['wework'])
        self.assertIn('wework', load_yaml_mapping(new)['oauth']['user_identifier_mapping'])
        self.assertFalse(insert(new).json()['patches'])
        for invalid in ('oauth_providers: {}', 'x: bad\nx: duplicate', 'x: ['):
            self.assertEqual(insert(invalid).status_code, 400)
        self.assertIsNone(self.draft())

    def test_full_document_deletes_only_overrides_and_preserves_other_text(self):
        self.baseline.setdefault('branding', {})['name'] = 'Original'
        self.login()
        submit = {'mode': 'yaml-all', 'full_document': '1'}
        page = self.client.get(self.url)
        source = page.context['yaml_text']
        self.assertEqual(self.submit(**submit, yaml_text=source).status_code, 302)
        self.assertIsNone(self.draft())
        self.assertEqual(self.submit(**submit, yaml_text='{}').status_code, 400)
        changed = 'branding: {name: Keep}'
        self.assertContains(self.submit(**submit, yaml_text=changed), '来自启动 YAML', status_code=400)
        self.assertIsNone(self.draft())
        draft = config_store.save_draft(self.user, {'branding.name': 'Changed'}, expected_version=0)['draft']
        config_store.publish(self.user, expected_version=0, draft_token=draft['token'])
        source = self.client.get(self.url).context['yaml_text']
        data = load_yaml_mapping(source)
        del data['branding']['name']
        submit.update(yaml_text=yaml.safe_dump(data, allow_unicode=True), expected_version=1)
        preview = self.submit('preview', **submit)
        self.assertEqual(preview.context['yaml_removed'], ['branding.name'])
        self.assertContains(preview, '撤销覆盖')
        self.assertIsNone(self.draft())
        self.assertEqual(self.submit(**submit).status_code, 302)
        self.assertNotIn('branding.name', self.draft()['overrides'])
        self.assertEqual(load_yaml_mapping(self.client.get(self.url).context['yaml_text'])['branding']['name'],
                         self.baseline['branding']['name'])

    def test_partner_credential_updates_are_independent_and_write_only(self):
        from utils.config.extensions import ConfigExtension
        from utils.config.managed import ManagedField
        from utils.oauth.factory import OAuthFactory
        from utils.oauth.providers.feishu_provider import FeishuProvider

        class Partner(FeishuProvider):
            config_extension = ConfigExtension(
                'Partner',
                realm_fields=(ManagedField('app_id', '应用 ID'),
                              ManagedField('secret', '应用密钥', secret=True),
                              ManagedField('token', '访问令牌', secret=True)),
                credential_targets=('app_id',),
            )

        self.enterContext(patch.dict(OAuthFactory._providers))
        OAuthFactory.register_provider('partner', Partner)
        self.baseline['oauth_providers']['partner'] = {
            'app_id': 'partner-test', 'secret': 'old-hidden-value', 'token': 'old-hidden-token',
        }
        self.login()
        group = 'default.oauth_providers.partner'
        prefix = 'oauth_providers.partner.'
        main = self.client.get(self.url)
        self.assertNotContains(main, 'old-hidden')
        sample = next(item for item in main.context['document_tools']['sections'] if item['id'] == group)
        self.assertIn('app_id:', sample['text'])
        self.assertNotIn('secret:', sample['text'])
        self.assertContains(main, 'name="config-oauth_providers.partner.token"')
        page = self.client.get(self.url, {'group': group})
        doc = page.context['yaml_text']
        self.assertIn('partner-test', doc)
        self.assertNotIn('secret:', doc)
        self.assertNotIn('token:', doc)
        self.assertNotContains(page, 'old-hidden')
        self.assertEqual([item['path'] for item in page.context['yaml_secret_fields']],
                         [prefix + 'secret', prefix + 'token'])
        values = {'config-' + prefix + 'secret': 'new-hidden-value', 'config-' + prefix + 'token': ''}
        changed = doc.replace('partner-test', 'other-app')
        denied = self.submit(group=group, yaml_text=changed, **values)
        self.assertEqual(denied.status_code, 400)
        self.assertNotContains(denied, 'new-hidden-value', status_code=400)
        self.assertIsNone(self.draft())
        both = {**values, 'config-' + prefix + 'token': 'new-hidden-token'}
        preview = self.submit('preview', group=group, yaml_text=changed, **both)
        self.assertNotContains(preview, 'new-hidden')
        self.assertEqual({row['path'] for row in preview.context['diff']},
                         {prefix + key for key in ('app_id', 'secret', 'token')})
        preview = self.submit('preview', group=group, yaml_text=doc, **values)
        self.assertNotContains(preview, 'new-hidden-value')
        self.assertEqual(self.submit(group=group, yaml_text=doc, **values).status_code, 302)
        draft = self.draft()
        self.assertEqual(draft['overrides'], {prefix + 'secret': config_store.SECRET_MASK})
        self.assertNotContains(self.client.get(self.url, {'group': group}), 'new-hidden-value')
        config_store.publish(self.user, expected_version=0, draft_token=draft['token'])
        published = config_store.get_published_configuration()
        effective = merge_overrides(get_config(), published.overrides)
        self.assertEqual(effective.get(prefix + 'secret'), 'new-hidden-value')
        self.assertEqual(effective.get(prefix + 'token'), 'old-hidden-token')

    def test_default_editor_shows_public_apps_and_sms_without_credentials(self):
        self.login()
        self.baseline['oauth_providers'] = {
            'wework': {'corp_id': 'corp-test', 'agent_id': 12001, 'agent_secret': 'private-example-value'},
            'feishu': {'app_id': 'cli_example', 'app_secret': 'private-example-value'},
        }
        self.baseline['sms']['aliyun'] = {'sign_name': 'Example', 'template_code': 'SMS_123',
                                          'access_key_secret': 'private-example-value'}
        for group, fragment in [('default.oauth_providers.wework', 'agent_id: 12001'),
                                ('default.oauth_providers.feishu', 'app_id: cli_example'),
                                ('sms.aliyun', 'template_code: SMS_123')]:
            with self.subTest(group=group):
                page = self.client.get(self.url, {'group': group})
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, '普通表单')
                self.assertNotContains(page, 'private-example-value')
                self.assertNotContains(page, 'sspp:preserve:')
                self.assertContains(page, '更新凭据')
                doc = page.context['yaml_text']
                self.assertIn(fragment, doc)
                self.assertNotIn(' · ', doc)
                self.assertContains(page, '查看配置示例')
                self.assertEqual(self.submit(group=group, yaml_text=doc).status_code, 302)
                self.assertIsNone(self.draft())

    def test_unset_module_and_bad_validator_do_not_break_other_groups(self):
        from utils.config.extensions import ConfigExtension
        from utils.config.managed import ManagedField

        self.login()

        def region(item):
            if item.get('region') == 'invalid':
                raise RuntimeError('sensitive-fixture-marker')
            return bool(item.get('region'))

        extension = ConfigExtension('示例渠道', fields=(
            ManagedField('delivery', '投递设置', kind='json', validator=region),
        ))
        with patch('utils.config.extensions.module_extensions', return_value=(('demo', extension),)):
            page = self.client.get(self.url, {'group': 'extensions.demo', 'mode': 'yaml'})
            self.assertContains(page, '投递设置')
            for value in ('{region: invalid}', 'string', 'null'):
                result = self.submit(group='extensions.demo', yaml_text='extensions: {demo: {delivery: ' + value + '}}')
                self.assertContains(result, '投递设置', status_code=400)
                self.assertNotContains(result, 'sensitive-fixture-marker', status_code=400)
                self.assertIsNone(self.draft())
            self.assertEqual(self.submit(group='extensions.demo',
                                         yaml_text='extensions: {demo: {delivery: {region: west}}}').status_code, 302)
            self.assertEqual(self.draft()['overrides']['extensions.demo.delivery'], {'region': 'west'})
            self.assertEqual(self.client.get(self.url, {'group': self.brand}).status_code, 200)

    def test_yaml_restore_has_explicit_scope_and_round_trips_through_preview(self):
        self.login()
        self.assertEqual(self.submit(yaml_text='branding: {name: Saved, organization: Team}').status_code, 302)
        initial = self.draft()
        fields = {'draft_revision': initial['token'], 'restore-branding.name': 'on'}
        for extra in ({'restore-ldap.login_password': 'on'}, {'restore-ldap.host': 'on'},
                      {'yaml_text': 'branding: {name: Another}'}):
            self.assertEqual(self.submit(**fields, **extra).status_code, 400)
        preview = self.submit('preview', yaml_text='branding: {name: Saved}', **fields)
        self.assertContains(preview, 'name="restore-branding.name" value="on" checked')
        self.assertEqual(self.draft(), initial)
        source = preview.context['yaml_text']
        self.assertNotIn('name', load_yaml_mapping(source)['branding'])
        self.assertEqual(self.submit(yaml_text=source, **fields).status_code, 302)
        self.assertEqual(self.draft()['overrides'], {'branding.organization': 'Team'})

    def test_preview_and_save_share_draft_without_removing_omitted_keys(self):
        self.login()
        first = self.submit(yaml_text='branding: {name: Saved, organization: Team}')
        self.assertEqual(first.status_code, 302)
        self.assertIn('mode=yaml', first['Location'])
        initial = self.draft()
        response = self.submit('preview', draft_revision=initial['token'], yaml_text='branding: {name: Preview}')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['settings_mode'], 'yaml')
        self.assertFalse(response.context['can_publish'])
        self.assertIn('Preview', response.context['yaml_text'])
        self.assertIn('Team', response.context['yaml_text'])
        self.assertEqual(self.draft(), initial)
        self.assertEqual(self.submit(draft_revision=initial['token'],
                                     yaml_text=response.context['yaml_text']).status_code, 302)
        saved = self.draft()
        self.assertEqual(saved['overrides'], {'branding.name': 'Preview', 'branding.organization': 'Team'})
        self.assertEqual(self.submit(draft_revision=saved['token'], yaml_text='{}').status_code, 302)
        self.assertEqual(self.draft(), saved)
        self.assertEqual(self.submit('publish', draft_revision=saved['token'], password='wrong').status_code, 401)
        self.assertEqual(self.submit('publish', draft_revision=saved['token'], password=self.password).status_code, 302)
        self.assertEqual(config_store.get_published_configuration().overrides, saved['overrides'])

    def test_unsafe_yaml_paths_or_types_are_rejected_without_echo(self):
        self.login()
        for mode, yaml_text in (
            ('yaml', 'password_policy: {min_length: 12}'),
            ('yaml-all', 'ldap: {login_password: never-echo-this}'),
            ('yaml-all', 'ldap: {managed_targets: never-echo-this}'),
            ('yaml-all', 'branding: {not_registered: never-echo-this}'),
            ('yaml-all', 'password_policy: {min_length: true}'),
            ('yaml-all', 'branding: {name: [never-echo-this}'),
        ):
            with self.subTest(mode=mode, yaml_text=yaml_text):
                result = self.submit(mode=mode, yaml_text=yaml_text)
                self.assertEqual(result.status_code, 400)
                self.assertNotContains(result, 'never-echo-this', status_code=400)
                self.assertIsNone(self.draft())

    def test_yaml_keeps_valid_field_edits_after_candidate_validation_fails(self):
        self.login()
        for invalid_password_policy in ('{min_length: 28, max_length: 20}', '{min_length: [never-echo-this]}'):
            with self.subTest(policy=invalid_password_policy):
                source = f'branding: {{name: Retained Brand}}\npassword_policy: {invalid_password_policy}\n'
                result = self.submit(mode='yaml-all', yaml_text=source)
                self.assertContains(result, '编辑区保留了通过字段校验的配置', status_code=400)
                self.assertNotContains(result, 'never-echo-this', status_code=400)
                returned = load_yaml_mapping(result.context['yaml_text'])
                self.assertEqual(returned['branding']['name'], 'Retained Brand')
                self.assertIsInstance(returned['password_policy']['min_length'], int)
                self.assertIsNone(self.draft())

        denied = self.submit(mode='yaml-all', yaml_text='branding: {name: Lost Brand, not_registered: 1}')
        self.assertNotContains(denied, 'Lost Brand', status_code=400)
        self.assertFalse(denied.context['yaml_retained_edits'])

    def test_managed_password_fields_reject_the_reserved_mask(self):
        self.login()
        credential = {'config-notifications.email.host_password': config_store.SECRET_MASK}
        for mode in ('form', 'yaml', 'yaml-all'):
            with self.subTest(mode=mode):
                submitted = {} if mode == 'form' else {'yaml_text': '{}'}
                result = self.submit(mode=mode, group='邮件与 SMTP', **submitted, **credential)
                self.assertContains(result, '掩码为保留值', status_code=400)
                self.assertNotContains(result, config_store.SECRET_MASK, status_code=400)
                self.assertIsNone(self.draft())

    def test_connection_yaml_saves_without_deployment_registration(self):
        self.login()
        group = 'default.ldap'
        page = self.client.get(self.url, {'group': group})
        doc = page.context['yaml_text']
        data = load_yaml_mapping(doc)['ldap']
        self.assertNotIn('部署只读', doc)
        self.assertNotIn('login_password', doc)
        self.assertNotIn('openldap', data)
        for key in ('type', 'host', 'port', 'read_hosts', 'base_dn', 'login_user', 'use_ssl',
                    'search_filter', 'user_dn_template', 'domain', 'ad'):
            self.assertIn(key, data)
        self.assertIn('validate_hostname', data['ad']['tls'])
        self.assertEqual(self.submit(group=group, yaml_text=doc).status_code, 302)
        self.assertIsNone(self.draft())
        body = 'ldap: {host: new.example.invalid, port: 1636, login_user: service-new}'
        self.assertEqual(self.submit(group=group, yaml_text=body).status_code, 400)
        result = self.submit(group=group, yaml_text=body, **{'config-ldap.login_password': 'new-fixture-password'})
        self.assertEqual(result.status_code, 302)
        draft = self.draft()
        self.assertEqual(draft['overrides']['ldap.login_password'], config_store.SECRET_MASK)
        config_store.publish(self.user, expected_version=0, draft_token=draft['token'])
        published = config_store.get_published_configuration()
        self.assertEqual(published.overrides['ldap.port'], 1636)
        self.assertNotContains(self.client.get(self.url, {'group': group}), 'new-fixture-password')

    def test_approved_directory_targets_display_baseline_and_ordered_replicas(self):
        self.login()
        ldap = self.baseline['ldap']
        ldap['managed_targets'] = [
            {'host': 'alternate-directory.invalid', 'port': 1636,
             'read_hosts': ['second-replica.invalid', 'first-replica.invalid']},
            {'host': 'another-directory.invalid'},
        ]
        group = next(row['group'] for row in describe_managed_fields(self.baseline)
                     if row['path'] == 'ldap.managed_targets')
        result = self.client.get(self.url, {'group': group})
        self.assertIn('host: directory.invalid', result.context['yaml_text'])
        self.assertContains(result, '可用目录连接组合')
        self.assertContains(result, '部署基线 · directory.invalid:636 · 无只读副本')
        self.assertContains(result, 'alternate-directory.invalid:1636 · 只读副本 second-replica.invalid、first-replica.invalid')
        self.assertContains(result, 'another-directory.invalid:636 · 无只读副本')

    def test_yaml_and_separate_password_commit_in_one_candidate(self):
        self.login()
        source = 'notifications:\n  email:\n    host_user: offline-smtp-admin\n'
        credential = 'offline-case-only-secret-value'
        same_scope = {'config-notifications.email.host_password': credential}
        denied = self.submit(group='邮件与 SMTP', yaml_text=source)
        self.assertEqual(denied.status_code, 400)
        denied = self.submit(group='邮件与 SMTP', yaml_text=source, **{'config-ldap.login_password': credential})
        self.assertEqual(denied.status_code, 400)
        denied = self.submit(group='邮件与 SMTP', yaml_text=source, **{'config-notifications.email.host_user': 'shadow'})
        self.assertEqual(denied.status_code, 400)
        preview = self.submit('preview', group='邮件与 SMTP', yaml_text=source, **same_scope)
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, '保存时请重新填写')
        self.assertNotContains(preview, credential)
        self.assertNotIn(credential, preview.context['yaml_text'])
        self.assertIn('config-notifications.email.host_password',
                      {entry['name'] for entry in preview.context['yaml_secret_fields']})
        self.assertIsNone(self.draft())
        source = preview.context['yaml_text']
        self.assertIn('offline-smtp-admin', source)
        self.assertEqual(self.submit(group='邮件与 SMTP', yaml_text=source).status_code, 400)
        self.assertIsNone(self.draft())
        saved = self.submit(group='邮件与 SMTP', yaml_text=source, **same_scope)
        self.assertEqual(saved.status_code, 302)
        draft = self.draft()
        self.assertEqual(draft['overrides']['notifications.email.host_password'], config_store.SECRET_MASK)
        self.assertEqual(self.submit(group='邮件与 SMTP', draft_revision=draft['token'], yaml_text='{}',
                                     **{'config-notifications.email.host_password': ''}).status_code, 302)
        self.assertEqual(self.draft(), draft)

    def test_old_draft_remains_recoverable_after_a_deployment_change(self):
        self.login()
        security = self.baseline['ldap']['security']
        security['protected_users'] = ['old-guard']
        draft = config_store.save_draft(self.user, {'ldap.security.protected_users': ['old-guard', 'additional-guard']},
                                        expected_version=0)['draft']
        security['protected_users'] = ['new-guard']
        result = self.client.get(self.url, {'mode': 'yaml-all'})
        self.assertContains(result, '草稿与当前部署配置不兼容', status_code=409)
        self.assertTrue(result.context['draft_stale'])
        self.assertEqual(result.context['draft_revision'], draft['token'])
        self.assertEqual(self.submit('discard', mode='yaml-all', draft_revision=draft['token']).status_code, 302)
        self.assertIsNone(self.draft())

    def test_draft_that_no_longer_passes_startup_validation_offers_discard(self):
        self.login()
        self.baseline['password_policy']['max_length'] = 40
        candidate = config_store.save_draft(self.user, {'password_policy.min_length': 30}, expected_version=0)['draft']
        self.baseline['password_policy']['max_length'] = 24

        page = self.client.get(self.url, {'mode': 'yaml-all'})
        self.assertContains(page, '草稿与当前部署配置不兼容', status_code=409)
        self.assertTrue(page.context['draft_stale'])
        self.assertFalse(page.context['can_publish'])
        policy = load_yaml_mapping(page.context['yaml_text'])['password_policy']
        self.assertEqual(policy['max_length'], 24)
        self.assertNotEqual(policy['min_length'], 30)
        self.assertEqual(self.submit('discard', mode='yaml-all', draft_revision=candidate['token']).status_code, 302)
        self.assertIsNone(self.draft())
