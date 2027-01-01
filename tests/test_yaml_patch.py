import re
from pathlib import Path
from unittest import TestCase

from apps.control.config_yaml import ConfigYamlError, load_yaml_mapping
from apps.control.yaml_patch import patch_yaml


class YamlPatchTests(TestCase):
    def test_full_bilingual_examples_preserve_bytes_and_change_only_the_smtp_port(self):
        config_dir = Path(__file__).resolve().parents[1] / 'conf'
        for filename in ('config.yaml.example', 'config.en.yaml.example'):
            with self.subTest(filename=filename):
                source = (config_dir / filename).read_bytes().decode('utf-8')
                self.assertEqual(patch_yaml(source, {}), source)
                self.assertEqual(patch_yaml(source, {'notifications.email.port': 25}), source)
                expected, count = re.subn(r'(?m)^    port: 25(?=\r?$)', '    port: 2525', source)
                self.assertEqual(count, 1)
                self.assertEqual(patch_yaml(source, {'notifications.email.port': 2525}), expected)

    def test_scalar_change_keeps_trailing_spaces_inline_comment_and_mixed_endings(self):
        source = "# service\r\nemail:\r\n  port:    0025  # default  \r\n  ssl: false\n  url: '${URL}'"
        changed = patch_yaml(source, {'email.port': 587})
        self.assertEqual(changed, source.replace('0025', '587'))

    def test_unchanged_quoted_string_and_native_types(self):
        source = "settings:\n  label: 'yes' # words\n  count: true\n  decimal: 1\n  clear: 'text'\n  implicit: # note\n"
        changed = patch_yaml(source, {
            'settings.label': 'yes', 'settings.count': 1, 'settings.decimal': 1.0, 'settings.clear': None,
            'settings.implicit': 'ready',
        })
        self.assertEqual(changed, (
            "settings:\n  label: 'yes' # words\n  count: 1\n  decimal: 1.0\n  clear: null\n  implicit: ready # note\n"
        ))
        loaded = load_yaml_mapping(changed)['settings']
        self.assertIs(type(loaded['count']), int)
        self.assertIs(type(loaded['decimal']), float)
        self.assertIsNone(loaded['clear'])

    def test_nested_lists_reuse_configuration_layout(self):
        source = (
            'recovery:\n  reset: [[email, totp], [passkey]] # MFA\n'
            '  unlock:\n    - [totp] # first option\n    - [passkey] # second option\n'
        )
        changed = patch_yaml(source, {
            'recovery.reset': [['email', 'sms'], ['passkey']],
            'recovery.unlock': [['totp'], ['passkey'], ['email', 'totp']],
        })
        self.assertEqual(changed, (
            'recovery:\n  reset: [[email, sms], [passkey]] # MFA\n'
            '  unlock:\n    - [totp] # first option\n    - [passkey] # second option\n'
            '    - - email\n      - totp\n'
        ))

    def test_shortening_flow_list_keeps_comments_and_existing_scalar_quotes(self):
        source = "recovery: [['email'],\n  # Keep this note\n  ['sms'], ['passkey']] # MFA\n"
        changed = patch_yaml(source, {'recovery': [['email'], ['sms']]})
        self.assertEqual(load_yaml_mapping(changed), {'recovery': [['email'], ['sms']]})
        self.assertIn("[['email'],\n  # Keep this note\n  ['sms'],", changed)
        self.assertTrue(changed.endswith('] # MFA\n'))

    def test_remove_inline_first_key_in_sequence_mapping(self):
        source = (
            'groups:\n'
            '  - obsolete: true  # Retain this note\n'
            "    mode: 'sms'\n"
            "  - mode: 'email'\n"
        )
        changed = patch_yaml(source, {'groups': [{'mode': 'sms'}, {'mode': 'email'}]})
        self.assertEqual(load_yaml_mapping(changed), {'groups': [{'mode': 'sms'}, {'mode': 'email'}]})
        self.assertIn('# Retain this note\n', changed)
        self.assertIn("    mode: 'sms'\n  - mode: 'email'\n", changed)

    def test_mapping_update_keeps_untouched_children_order_and_representation(self):
        source = "settings:\n  first: 'true'\n  nested: {host: 'old', port: 80}  # map\n  last: 'keep' \n"
        changed = patch_yaml(source, {'settings.nested': {'host': 'new', 'port': 80, 'enabled': False}})
        self.assertEqual(changed, (
            "settings:\n  first: 'true'\n  nested: {host: 'new', port: 80, enabled: false}  # map\n  last: 'keep' \n"
        ))

    def test_missing_realms_and_nested_sections_are_added_in_place(self):
        source = (
            '# site\r\nrealms:\r\n    east:\r\n        label: East # existing\r\n'
            '\r\n# operational controls\r\ncontrol: {enabled: true}\r\n'
        )
        changed = patch_yaml(source, {
            'realms.east.notifications.email.port': 465,
            'realms.west.label': 'West', 'realms.west.notifications.email.port': 587,
        })
        self.assertEqual(changed, (
            '# site\r\nrealms:\r\n    east:\r\n        label: East # existing\r\n'
            '        notifications:\r\n          email:\r\n            port: 465\r\n'
            '    west:\r\n      label: West\r\n      notifications:\r\n        email:\r\n          port: 587\r\n'
            '\r\n# operational controls\r\ncontrol: {enabled: true}\r\n'
        ))

    def test_delete_retain_notes_and_unrelated_lines(self):
        source = (
            'ldap:\n  # connection options\n  host: "example.test"\n'
            '  old: # outdated\n    # keep reference\n    host: remove\n\n  port: 636  # LDAPS\n'
            'auth: {old: true, enabled: false}\n'
        )
        changed = patch_yaml(source, {'ldap.port': 1636}, remove=('ldap.old', 'auth.old', 'missing.path'))
        self.assertEqual(changed, (
            'ldap:\n  # connection options\n  host: "example.test"\n'
            '  # outdated\n    # keep reference\n\n  port: 1636  # LDAPS\n'
            'auth: { enabled: false}\n'
        ))

    def test_removing_the_last_field_keeps_its_mapping(self):
        source = 'legacy:\n  item: true  # deprecated\n\n# footer\n'
        changed = patch_yaml(source, {}, remove=('legacy.item',))
        self.assertEqual(load_yaml_mapping(changed), {'legacy': {}})
        self.assertIn('# deprecated\n\n# footer\n', changed)
        self.assertEqual(patch_yaml(changed, {}, remove=('legacy.missing',)), changed)

    def test_insert_with_blank_source_flow_empty_mapping_and_document_marker(self):
        cases = (
            ('# header', '# header\nsite:\n  port: 80'),
            ('{}\n', '{site: {port: 80}}\n'),
            ('---\r\nold: true\r\n...\r\n', '---\r\nold: true\r\nsite:\r\n  port: 80\r\n...\r\n'),
        )
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(patch_yaml(source, {'site.port': 80}), expected)

    def test_replacing_multiline_literal_keeps_its_header_note_and_blank_line(self):
        source = 'value: |+   # notes\n  old body\n  # literal content\n\nother: keep\n'
        self.assertEqual(patch_yaml(source, {'value': 'new\n# literal'}), (
            'value: "new\\n# literal"   # notes\n\nother: keep\n'
        ))

    def test_non_native_or_unsafe_changes_fail_without_exposing_submitted_values(self):
        secret = 'sensitive-marker'
        cases = (
            ('x: &a [old]\ny: *a\n', {}, ()),
            ('x: first\nx: second\n', {}, ()),
            ('x: 1\n---\ny: 1\n', {}, ()),
            ('x: !!timestamp 2026-12-01\n', {}, ()),
            ('x: ' + secret + 'x' * (512 * 1024), {}, ()),
            ('x: 1\n', {'part': secret + 'x' * (512 * 1024)}, ()),
            ('x: 1\n', {'x': float('nan')}, ()),
            ('x: 1\n', {'x': ('not', 'native')}, ()),
            ('x: 1\n', {'x': {2: secret}}, ()),
            ('x: 1\n', {'x.y': secret}, ()),
            ('x:\n  y: 1\n', {'x': {}, 'x.y': secret}, ()),
            ('x: 1\n', {'x': secret}, ('x',)),
            ('x: 1\n', {'x..y': secret}, ()),
            ('x: 1\n', {'x[@]': secret}, ()),
            ('"x.y": old\nx:\n  y: 1\n', {'x.y': secret}, ()),
        )
        for index, (source, changes, remove) in enumerate(cases):
            with self.subTest(index=index), self.assertRaises(ConfigYamlError) as failure:
                patch_yaml(source, changes, remove)
            self.assertNotIn(secret, str(failure.exception))

    def test_unrelated_dotted_mapping_key_and_environment_reference_survive(self):
        source = "parameters:\n  'service.name': 'original'\n  credential: '${SSPP_VALUE}'\n  flag: True\n"
        changed = patch_yaml(source, {'parameters.flag': False})
        self.assertEqual(changed, source.replace('flag: True', 'flag: false'))
