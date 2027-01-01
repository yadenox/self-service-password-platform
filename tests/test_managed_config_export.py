import os
from copy import deepcopy
from io import StringIO
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

import yaml
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from apps.control import config_store
from apps.control.config_export import CONFIG_NAME, ENV_NAME, _candidate
from apps.control.config_models import ManagedConfigDraft, ManagedConfigVersion
from utils.config import get_config, managed_runtime
from utils.config.config_manager import ConfigManager
from utils.config.managed import validate_overrides


@skipUnless(os.name == 'posix', 'Candidate files require POSIX owner permissions.')
@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
class ManagedConfigExportTests(TestCase):
    def setUp(self):
        work = Path(self.enterContext(TemporaryDirectory()))
        self.source = work / 'config.yaml'
        self.output = work / 'candidate'
        self.output.mkdir(mode=0o700)
        self.environ = {
            'APP_ENV': 'dev', 'SSPP_MANAGED_CONFIG': '1', 'SSPP_FILE_CONFIG': '0',
            'EXISTING_BIND_SECRET': 'existing ldap fixture', 'EXISTING_TITLE': 'expanded title fixture',
            'SSPP_MIGRATION_VALUE_1': 'reserved by deployment',
        }
        self.enterContext(patch.dict(os.environ, self.environ, clear=True))
        data = deepcopy(get_config().to_dict())
        data['control'] = {'enabled': True, 'managed_config': True, 'database': {
            'engine': 'sqlite', 'name': str(work / 'fixture-only.sqlite3'),
        }}
        data['ldap']['login_password'] = '${EXISTING_BIND_SECRET}'
        data['app']['title'] = '${EXISTING_TITLE}'
        data['branding']['footer'] = {'copyright': '${SSPP_MIGRATION_VALUE_2:source fallback}'}
        content = '# Keep this deployment note.\n' + yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        self.original = b'\xef\xbb\xbf' + content.replace('\n', '\r\n').encode('utf-8')
        self.source.write_bytes(self.original)
        self.baseline = ConfigManager()
        self.baseline.load_config(self.source, self.environ)
        self.enterContext(patch.object(managed_runtime, '_yaml_config', self.baseline))
        self.enterContext(override_settings(CONFIG_FILE=str(self.source)))

    def _publish(self, overrides):
        row = ManagedConfigVersion(version=3, previous_version=0, actor_id='fixture')
        row.encrypted_overrides = config_store._encrypt(config_store._version_binding(row), overrides)
        row.save()
        return row

    def _run(self, **options):
        output = StringIO()
        call_command('managed_config_export', stdout=output, **options)
        return output.getvalue()

    def _export(self, **options):
        return self._run(expected_version=3, output_dir=str(self.output), **options)

    def test_dry_run_reads_only_and_reports_a_draft_without_opening_it(self):
        self._publish({'ldap.login_password': 'sensitive published value fixture'})
        user = get_user_model().objects.create_user('draft-owner')
        draft = ManagedConfigDraft.objects.create(user=user, base_version=3, encrypted_overrides='unreadable draft fixture')
        with CaptureQueriesContext(connection) as queries:
            output = self._run()
        self.assertTrue(queries)
        self.assertTrue(all(query['sql'].lstrip().upper().startswith('SELECT') for query in queries.captured_queries))
        self.assertIn('发布版本 3', output)
        self.assertIn('未发布草稿 1', output)
        self.assertNotIn('sensitive published value fixture', output)
        self.assertNotIn('unreadable draft fixture', output)
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertTrue(ManagedConfigDraft.objects.filter(pk=draft.pk).exists())

    def test_candidate_preserves_original_yaml_and_matches_effective_overrides(self):
        secret = '  updated bind fixture $ ${LITERAL} # \\ " \' = '
        overrides = {
            'ldap.login_password': secret,
            'app.title': 'Use ${EXISTING_TITLE} literally',
            'password_policy.min_length': 12,
        }
        row = self._publish(overrides)
        output = self._export()
        self.assertNotIn(secret, output)
        self.assertNotIn(overrides['app.title'], output)
        config_path, env_path = self.output / CONFIG_NAME, self.output / ENV_NAME
        for path in (config_path, env_path):
            self.assertEqual(S_IMODE(path.stat().st_mode), 0o600)
        raw = config_path.read_bytes()
        self.assertTrue(raw.startswith(b'\xef\xbb\xbf# Keep this deployment note.\r\n'))
        self.assertNotIn(b'updated bind fixture', raw)
        self.assertIn(b'${SSPP_MIGRATION_VALUE_2:source fallback}', raw)
        self.assertIn(b'min_length: 12\r\n', raw)
        self.assertNotIn(b'\n', raw.replace(b'\r\n', b''))
        env = dict(line.split('=', 1) for line in env_path.read_text(encoding='utf-8').splitlines())
        self.assertNotIn('SSPP_MIGRATION_VALUE_1', env)
        self.assertNotIn('SSPP_MIGRATION_VALUE_2', env)
        self.assertCountEqual(env.values(), [secret, overrides['app.title']])
        candidate = ConfigManager()
        candidate.load_config(config_path, self.environ | env)
        expected, _ = validate_overrides(self.baseline, overrides, self.environ)
        self.assertEqual(candidate.to_dict(), expected.to_dict())
        self.assertEqual(self.source.read_bytes(), self.original)
        row.refresh_from_db()
        self.assertEqual(row.version, 3)
        self.assertEqual(config_store.get_published_configuration().overrides, overrides)

    def test_unchanged_secret_remains_a_reference_and_does_not_need_an_env_file(self):
        self._publish({'ldap.login_password': self.environ['EXISTING_BIND_SECRET']})
        self._export()
        self.assertFalse((self.output / ENV_NAME).exists())
        self.assertEqual((self.output / CONFIG_NAME).read_bytes(), self.original)

    def test_multiline_notification_text_remains_in_yaml(self):
        value = 'Change complete.\nContact the help desk if needed.\n'
        key = 'notifications.templates.change.body'
        overrides = {key: value}
        text, env_text, count = _candidate(self.original.decode('utf-8'), self.baseline, overrides, self.environ)
        self.assertEqual((env_text, count), ('', 0))
        path = self.output / CONFIG_NAME
        path.write_bytes(text.encode('utf-8'))
        candidate = ConfigManager()
        candidate.load_config(path, self.environ)
        self.assertEqual(candidate.get(key), value)

    def test_no_published_version_exports_original_at_version_zero(self):
        output = self._run(expected_version=0, output_dir=str(self.output))
        self.assertIn('发布版本 0', output)
        self.assertEqual((self.output / CONFIG_NAME).read_bytes(), self.original)
        self.assertFalse((self.output / ENV_NAME).exists())
        self.assertFalse(ManagedConfigVersion.objects.exists())

    def test_output_requires_version_and_acknowledgement_of_drafts(self):
        self._publish({'app.title': 'Published title fixture'})
        user = get_user_model().objects.create_user('draft-owner')
        ManagedConfigDraft.objects.create(user=user, base_version=3, encrypted_overrides='unread draft')
        for options, error in (
            ({}, '--expected-version'), ({'expected_version': 2}, '当前发布版本与预期不一致'),
            ({'expected_version': 3}, '--allow-drafts'),
        ):
            with self.subTest(options=options), self.assertRaisesMessage(CommandError, error):
                self._run(output_dir=str(self.output), **options)
        self.assertEqual(list(self.output.iterdir()), [])
        self._export(allow_drafts=True)
        self.assertEqual(ManagedConfigDraft.objects.count(), 1)

    def test_refuses_insecure_directories_and_never_replaces_existing_output(self):
        self._publish({'app.title': 'Published title fixture'})
        self.output.chmod(0o750)
        with self.assertRaisesMessage(CommandError, '0700'):
            self._export()
        self.output.chmod(0o700)
        alias = self.output.parent / 'alias'
        alias.symlink_to(self.output, target_is_directory=True)
        with self.assertRaisesMessage(CommandError, '私有输出目录'):
            self._run(expected_version=3, output_dir=str(alias))
        candidate = self.output / CONFIG_NAME
        candidate.symlink_to(self.source)
        with self.assertRaisesMessage(CommandError, '已有候选文件'):
            self._export()
        self.assertTrue(candidate.is_symlink())
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_version_change_discards_staged_files(self):
        self._publish({'ldap.login_password': 'updated bind fixture'})
        with patch.object(config_store, 'get_published_version', return_value=4):
            with self.assertRaisesMessage(CommandError, '导出期间发布版本或草稿数量发生变化'):
                self._export()
        self.assertEqual(list(self.output.iterdir()), [])

    def test_database_error_does_not_disclose_connection_details(self):
        with patch.object(config_store, 'get_published_configuration', side_effect=DatabaseError('sensitive fixture')):
            with self.assertRaises(CommandError) as error:
                self._run()
        self.assertIn('无法读取当前发布配置', str(error.exception))
        self.assertNotIn('sensitive fixture', str(error.exception))
