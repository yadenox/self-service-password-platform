from unittest.mock import patch

import yaml
from django.test import SimpleTestCase
from django.utils.translation import override

from apps.control.config_documents import document_tools, section_insertions
from apps.control.config_reference import (
    ENGLISH_EXAMPLE, EXAMPLE, _leading_note, display_example_notes, display_field_hint, example_notes,
    field_hint, validation_hint,
)
from apps.control.config_text import field_help
from apps.control.config_yaml import ConfigYamlError
from apps.control.file_config import validate
from apps.password_manager.expiry_scheduler import schedule_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.managed import describe_managed_fields, same_config_value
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

    def test_localized_sample_changes_only_comments_and_covers_the_same_fields(self):
        chinese = EXAMPLE.read_text(encoding='utf-8')
        english = ENGLISH_EXAMPLE.read_text(encoding='utf-8')
        self.assertTrue(same_config_value(self.sample, yaml.safe_load(english)))

        def tokens(text):
            return [(token.id, text[token.start_mark.index:token.end_mark.index])
                    for token in yaml.scan(text, Loader=yaml.SafeLoader)]

        self.assertEqual(tokens(english), tokens(chinese))
        # Only text outside YAML scalars can be an English comment.
        chunks = []
        start = 0
        for token in yaml.scan(english, Loader=yaml.SafeLoader):
            if isinstance(token, yaml.ScalarToken):
                chunks.append(english[start:token.start_mark.index])
                start = token.end_mark.index
        chunks.append(english[start:])
        self.assertNotRegex(''.join(chunks), r'[\u3400-\u9fff\U00020000-\U0002fa1f]')
        english_notes = example_notes('en')
        self.assertEqual(set(english_notes), set(example_notes()))
        self.assertFalse({path for path, note in english_notes.items() if not note})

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

    def test_english_leading_help_keeps_headings_with_colons(self):
        source = "root:\n  # unrelated: 1\n  # Retention period.\n  # Default: 30 days.\n  # Example: 14 days.\n  keep: 30"
        key = yaml.compose(source, Loader=yaml.SafeLoader).value[0][1].value[0][0]
        self.assertEqual(_leading_note(source.splitlines(), key.start_mark),
                         'Retention period.\nDefault: 30 days.\nExample: 14 days.')

    def test_display_help_and_insertions_follow_their_own_language_rules(self):
        path = 'ldap.login_password'
        field = next(row for row in self.rows if row['path'] == path)
        group = [row for row in self.rows if row['module_id'] == field['module_id']]
        original = "ldap:\n  # 原始用户注释\n  response_timeout: 90\n"
        with override('zh-hans'):
            chinese = display_example_notes()
            chinese_insertions = section_insertions(original, group, native=True)
            chinese_tools = document_tools(group, native=True)
        with override('en'):
            english = display_example_notes()
            self.assertEqual(english, example_notes('en'))
            self.assertNotEqual(english['mfa.radius.port'], chinese['mfa.radius.port'])
            english['mfa.radius.port'] = 'test display override'
            self.assertEqual(display_example_notes()['mfa.radius.port'], example_notes('en')['mfa.radius.port'])
            self.assertEqual(section_insertions(original, group, native=True), chinese_insertions)
            english_tools = document_tools(group, native=True)
            self.assertEqual(english_tools['sections'][0]['text'], chinese_tools['sections'][0]['text'])
            self.assertIn(example_notes('en')[path], english_tools['hints'][path])
            self.assertIn(field_help(field), english_tools['hints'][path])
            provider = next(row for row in self.rows if row['path'] == 'auth.providers')
            note = display_field_hint({**provider, 'choices': [('fixture_provider', 'Test')], 'value': 'private-value'})
            self.assertIn('fixture_provider', note)
            self.assertNotIn('private-value', note)
        with override('zh-hans'):
            self.assertEqual(display_example_notes(), chinese)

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

    def test_english_validation_help_reads_public_notes_without_echoing_yaml_values(self):
        path = 'mfa.radius.port'
        source = 'mfa:\n  radius:\n    port: invalid-value\n    secret: private-sentinel\n'
        problem = ConfigurationError(path, 'private-error-details')
        with override('en'):
            note = validation_hint(source, problem)
        self.assertIn(path, note)
        self.assertRegex(note, r'(?i)\bline 3\b')
        self.assertIn(example_notes('en')[path], note)
        for protected in ('invalid-value', 'private-sentinel', 'private-error-details'):
            self.assertNotIn(protected, note)
