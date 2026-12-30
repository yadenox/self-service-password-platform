import re

from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse


@override_settings(CONTROL_ENABLED=True)
class ConfigurationEditorTemplateTests(SimpleTestCase):
    def test_console_header_stays_above_content_and_mobile_navigation(self):
        from pathlib import Path
        from django.conf import settings

        css = (Path(settings.BASE_DIR) / 'static/css/console.css').read_text(encoding='utf-8')
        self.assertRegex(css, r'\.topbar\s*\{[^}]*position:\s*sticky;[^}]*top:\s*0;')
        self.assertIn('scroll-padding-top:', css)
        self.assertRegex(css, r'\.console-sidebar\[data-menu="open"\]\s*\{[^}]*position: fixed;[^}]*overflow-y: auto;')

    def editor(self, **overrides):
        request = RequestFactory().get('/console/settings/')
        request.user = AnonymousUser()
        request.console_is_system = True
        request.console_mfa_required = True
        directory = {'id': 'default.ldap', 'label': '默认目录 · 连接设置', 'search_text': 'ldap.host'}
        notifications = {'id': 'notification-channels', 'label': '全局通知渠道', 'search_text': 'sms.provider'}
        return render_to_string('control/config_settings.html', {
            'groups': [directory, notifications],
            'group_sections': [{'label': '目录与认证', 'realm': '默认目录', 'groups': [directory]},
                               {'label': '通知', 'groups': [notifications]}],
            'group': directory['id'],
            'group_label': directory['label'],
            'settings_mode': 'yaml',
            'editor_mode': 'yaml',
            'yaml_scope': 'group',
            'yaml_available': True,
            'yaml_all_available': True,
            'yaml_text': 'ldap:\n  connection_timeout: 5\n',
            'editable_fields': True,
            'draft_exists': True,
            'draft_revision': 'fixture-draft-revision',
            'expected_version': 4,
            'show_directory_check': True,
            'directory_check_realm': 'default',
            'read_only_fields': [{'label': '目录服务器', 'path': 'ldap.host', 'display': 'directory.example.invalid'}],
            **overrides,
        }, request=request)

    def test_restricted_yaml_and_full_deployment_have_distinct_entries(self):
        page = self.editor(yaml_text='app:\n  title: "Help & Operations"\n', yaml_secret_fields=[{
            'name': 'config-ldap.login_password', 'label': '服务账号密码', 'group': '默认目录 · 连接设置',
            'configured': True, 'max_length': 256,
        }], unmanaged_providers={'oauth': ['fixture-provider']})
        self.assertNotIn('普通表单', page)
        self.assertNotIn('本组 YAML', page)
        self.assertIn('mode=yaml-all">全部配置', page)
        self.assertIn(reverse('console_deployment_yaml'), page)
        self.assertNotIn('本组部署设置', page)
        yaml_form = re.search(r'<form class="config-editor config-yaml-editor\b.*?</form>', page, re.DOTALL)[0]
        self.assertIn('name="mode" value="yaml"', yaml_form)
        self.assertIn('name="yaml_text"', yaml_form)
        self.assertIn('Help &amp; Operations', yaml_form)
        self.assertNotIn('name="config-ldap.connection_timeout"', yaml_form)
        self.assertNotIn('name="restore-', yaml_form)
        credential = re.search(r'<input type="password"[^>]*>', yaml_form)[0]
        self.assertIn('name="config-ldap.login_password"', credential)
        self.assertNotIn('value=', credential)
        self.assertIn('更新凭据', yaml_form)
        self.assertIn('默认目录 · 连接设置 · 已配置', yaml_form)
        self.assertIn('fixture-provider', page)
        self.assertIn('未声明可托管字段', page)
        self.assertIn('value="save">保存草稿', yaml_form)
        self.assertIn('value="preview">预览差异', yaml_form)

    def test_main_document_replaces_module_pages_and_keeps_draft_actions(self):
        page = self.editor(settings_mode='yaml-all', yaml_scope='all', yaml_available=False, can_publish=True)
        self.assertNotIn('data-config-module-sidebar', page)
        self.assertIn('name="full_document" value="1"', page)
        self.assertIn('主配置', page)
        self.assertIn('name="group" value="default.ldap"', page)
        publication = re.search(r'<form class="config-confirm-form\b.*?</form>', page, re.DOTALL)[0]
        self.assertIn('name="mode" value="yaml-all"', publication)
        self.assertIn('name="expected_version" value="4"', publication)
        self.assertIn('name="draft_revision" value="fixture-draft-revision"', publication)

    def test_saved_draft_probe_does_not_share_the_current_probe_payload(self):
        page = self.editor()
        probes = re.findall(r'<form class="config-directory-check"[^>]*>.*?</form>', page, re.DOTALL)
        self.assertEqual(len(probes), 2)
        self.assertIn('检查当前连接', probes[0])
        self.assertIn('name="realm" value="default"', probes[0])
        self.assertNotIn('name="draft_token"', probes[0])
        self.assertIn('验证草稿连接', probes[1])
        self.assertIn('name="mode" value="draft"', probes[1])
        self.assertIn('name="draft_token" value="fixture-draft-revision"', probes[1])
        for flags in ({'draft_stale': True}, {'diff_is_preview': True}, {'unsaved_changes': True}):
            self.assertNotIn('data-config-check-draft', self.editor(**flags))

    def test_deployment_only_fields_have_no_write_button(self):
        page = self.editor(yaml_available=False, editable_fields=False, yaml_text='# host: directory.example.invalid')
        self.assertIn('# host: directory.example.invalid', page)
        self.assertNotIn('name="yaml_text"', page)
        self.assertNotIn('value="save"', page)
