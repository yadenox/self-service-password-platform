from unittest.mock import patch

import yaml
from django.test import SimpleTestCase

from apps.control.config_documents import document_tools, section_insertions
from apps.control.config_reference import EXAMPLE, _leading_note, example_notes, field_hint, validation_hint
from apps.control.config_yaml import ConfigYamlError
from apps.control.file_config import validate
from apps.password_manager.expiry_scheduler import schedule_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.managed import describe_managed_fields
from utils.config.managed_notifications import expiry_policy


class FieldReferenceTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sample = yaml.safe_load(EXAMPLE.read_text(encoding='utf-8'))
        cls.rows = describe_managed_fields(cls.sample)

    def test_shipped_fields_all_have_independent_help(self):
        def leaves(mapping, prefix=''):
            for key, value in mapping.items():
                path = prefix + key
                if isinstance(value, dict):
                    yield from leaves(value, path + '.')
                else:
                    yield path
        hints = example_notes()
        self.assertFalse(set(leaves(self.sample)) - hints.keys())
        self.assertIn('HH:MM', hints['notifications.expiry.schedule.time'])
        self.assertIn('IANA', hints['notifications.expiry.schedule.timezone'])
        self.assertIn('1～300', hints['ldap.connection_timeout'])
        self.assertNotIn('短信', hints['security.oauth_code.code_ttl'])
        self.assertNotIn('DJANGO_SECRET_KEY', str(hints))
        self.assertNotIn('1qaz@WSX', str(hints))

    def test_complex_fields_keep_their_own_multiline_format(self):
        source = EXAMPLE.read_text(encoding='utf-8')
        self.assertIn("  # LDAP 连接超时时间\n  # 单位：秒\n  # 默认值：10\n"
                      "  # 建议范围：1～300\n  connection_timeout: 10\n", source)
        hints = example_notes()
        for key, tokens in {
            'ldap.type': ['ad ', 'openldap '],
            'auth.providers': ['wework ', 'feishu ', 'ding ', 'oidc ', '示例：', '空列表：'],
            'sms.provider': ['mock ', 'aliyun ', 'tencent ', 'huawei '],
            'notifications.expiry.strategy': ['all ', 'priority '],
            'notifications.expiry.schedule.time': ['HH:MM', '默认值：', '示例：'],
            'notifications.expiry.schedule.timezone': ['IANA', '默认值：', '示例：'],
            'notifications.expiry.schedule.realms': ['单目录示例', '多目录示例'],
        }.items():
            with self.subTest(key=key):
                note = hints[key].splitlines()
                self.assertGreater(len(note), 1)
                indexes = {next(i for i, part in enumerate(note) if token in part) for token in tokens}
                self.assertEqual(len(indexes), len(tokens))

    def test_leading_comments_stop_at_sections_blanks_or_disabled_keys(self):
        for boundary in ['  # -------', '  # old: true', '', '# another section', '  old: false']:
            text = 'root:\n  # unrelated\n' + boundary + '\n  # first\n  #   second\n  key: 1'
            key = yaml.compose(text, Loader=yaml.SafeLoader).value[0][1].value[-1][0]
            self.assertEqual(_leading_note(text.splitlines(), key.start_mark), 'first\n  second')

    def test_partial_insert_keeps_comments_bound_to_the_new_keys(self):
        original = "ldap:\n  # keep this comment\n  response_timeout: 90\n"
        group = next(r['module_id'] for r in self.rows if r['path'] == 'ldap.connection_timeout')
        rows = [r for r in self.rows if r['module_id'] == group]
        tools = document_tools(rows, native=True)
        preview = tools['sections'][0]['text']
        lines = original.split('\n')
        for patch in section_insertions(original, rows, native=True)['patches']:
            lines.insert(patch['line'], patch['text'])
        inserted = '\n'.join(lines)
        for text in (inserted, preview):
            self.assertIn('  # 建议范围：1～300\n  connection_timeout: 10', text)
        self.assertNotIn('LDAP 操作响应超时时间', inserted)
        self.assertIn('  # keep this comment\n  response_timeout: 90', inserted)

    def test_realm_and_provider_hints_never_use_current_values(self):
        row = dict(path='realms.east.providers', choices=[('unit_plugin', 'Test')], value='private')
        note = field_hint(row)
        self.assertIn('unit_plugin', note)
        self.assertIn('wework', note)
        self.assertNotIn('private', note)
        self.assertNotIn('hints', document_tools(self.rows))
        self.assertIn('HH:MM', document_tools(self.rows, native=True)['hints']['notifications.expiry.schedule.time'])

    def test_all_section_insertions_are_repeatable_and_leave_existing_text_alone(self):
        original = "# keep\nnotifications:\n  expiry:\n    schedule:\n      time: '17:30'  # do not change\n"
        tools = document_tools(self.rows, native=True)
        self.assertTrue(tools['sections'])
        for section in tools['sections']:
            with self.subTest(section=section['id']):
                rows = [r for r in self.rows if r['module_id'] == section['id']]
                plan = section_insertions(original, rows, native=True)
                lines = original.split('\n')
                for change in plan['patches']:
                    lines.insert(change['line'], change['text'])
                merged = '\n'.join(lines)
                self.assertIn("time: '17:30'  # do not change", merged)
                self.assertIn('# keep', merged)
                self.assertFalse(section_insertions(merged, rows, native=True)['patches'])
                if 'HH:MM' in section['text']:
                    self.assertIn('IANA', merged)

    def test_actual_time_and_days_validation_uses_field_position_without_values(self):
        for key, text, expected in (
            ('time', "schedule:\n      time: '24:01'", 'HH:MM'),
            ('days', 'days: [366]', '0～365'),
        ):
            source = 'notifications:\n  expiry:\n    ' + text + '\nsecret: private-sentinel\n'
            def runtime(config, env):
                schedule_config(config)
                expiry_policy(config)
                return {'CONTROL_ENABLED': True}
            with patch.object(ConfigManager, 'validate'), patch('apps.control.file_config.build_runtime_settings', runtime):
                with self.assertRaises(ConfigYamlError) as caught:
                    validate(source, self.rows)
            message = str(caught.exception)
            self.assertIn(key, message)
            self.assertIn(expected, message)
            self.assertIn('第 4 行' if key == 'time' else '第 3 行', message)
            self.assertNotIn('private-sentinel', message)

    def test_missing_key_locates_parent_not_unrelated_values(self):
        problem = ConfigurationError('realms.east.ldap.host', 'private-sentinel')
        note = validation_hint("realms:\n  east:\n    ldap: {}\n", problem)
        self.assertIn('第 3 行', note)
        self.assertIn('realms.east.ldap.host', note)
        self.assertNotIn('private-sentinel', note)
