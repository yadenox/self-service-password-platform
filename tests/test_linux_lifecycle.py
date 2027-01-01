import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tarfile
import unittest
from contextlib import closing, redirect_stdout
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml


ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / 'deploy/linux/lib'
SPEC = spec_from_file_location('sspp_lifecycle_state', LIB / 'lifecycle_state.py')
STATE = module_from_spec(SPEC)
SPEC.loader.exec_module(STATE)


@unittest.skipUnless(os.name == 'posix', 'Linux installation tests')
class LifecycleArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(TemporaryDirectory())
        self.root = Path(self.temp) / 'installation'
        self.work = Path(self.temp) / 'work'
        self.work.mkdir()
        for directory in ('config', 'certs/https', 'certs/ldap', 'data'):
            (self.root / directory).mkdir(parents=True)
        (self.root / 'config/.env').write_text('DJANGO_SECRET_KEY=offline-secret\n', encoding='utf-8')
        (self.root / 'config/config.yaml').write_text('app: offline\n', encoding='utf-8')
        (self.root / 'certs/https/server.key').write_bytes(b'offline-certificate-key')

    def unpack(self, archive, name='unpacked'):
        destination = self.work / name
        with redirect_stdout(io.StringIO()):
            STATE.inspect(archive, destination)
        return destination

    def test_sqlite_backup_includes_committed_wal_and_restore_replaces_sidecars(self):
        database = self.root / 'data/control.sqlite3'
        with closing(sqlite3.connect(database)) as live:
            live.execute('PRAGMA journal_mode=wal')
            live.execute('PRAGMA wal_autocheckpoint=0')
            live.execute('CREATE TABLE example(label TEXT)')
            live.execute('INSERT INTO example VALUES (?)', ('committed',))
            live.commit()
            self.assertTrue(Path(f'{database}-wal').exists())
            STATE.capture(self.root, self.work, '1.1', 'sqlite:control.sqlite3', 'full')
        archive = self.work / 'snapshot.tar.gz'
        with tarfile.open(archive, 'r:gz') as backup:
            self.assertEqual(set(backup.getnames()), {
                'manifest.json', 'config/.env', 'config/config.yaml', 'certs/https/server.key', 'data/control.sqlite3',
            })
        extracted = self.unpack(archive)
        with closing(sqlite3.connect(extracted / 'data/control.sqlite3')) as snapshot:
            self.assertEqual(snapshot.execute('SELECT label FROM example').fetchall(), [('committed',)])
        (self.root / 'config/config.yaml').write_text('app: changed\n', encoding='utf-8')
        (self.root / 'certs/https/new.key').write_bytes(b'not-in-backup')
        Path(f'{database}-wal').write_bytes(b'stale')
        original_umask = os.umask(0o077)
        try:
            with patch.object(STATE.os, 'chown'):
                STATE.apply(self.root, extracted)
        finally:
            os.umask(original_umask)
        self.assertFalse(Path(f'{database}-wal').exists())
        self.assertFalse((self.root / 'certs/https/new.key').exists())
        self.assertEqual((self.root / 'config/config.yaml').read_text(), 'app: offline\n')
        self.assertEqual(stat.S_IMODE((self.root / 'config/.env').stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.root / 'certs/https').stat().st_mode), 0o750)
        self.assertEqual(stat.S_IMODE((self.root / 'certs/https/server.key').stat().st_mode), 0o640)

    def test_external_backup_is_config_only_and_never_includes_local_data(self):
        external = 'postgresql:' + '1' * 64
        (self.root / 'data/unrelated.sqlite3').write_bytes(b'local data')
        with self.assertRaises(STATE.StateError):
            STATE.capture(self.root, self.work, '1.1', external, 'full')
        STATE.capture(self.root, self.work, '1.1', external, 'config')
        extracted = self.unpack(self.work / 'snapshot.tar.gz')
        manifest = json.loads((extracted / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['database'], external)
        self.assertNotIn('data/unrelated.sqlite3', manifest['files'])

    def test_rejects_links_traversal_duplicate_entries_and_modified_bytes(self):
        STATE.capture(self.root, self.work, '1.1', 'none', 'full')
        with tarfile.open(self.work / 'snapshot.tar.gz', 'r:gz') as source:
            entries = [(info, source.extractfile(info).read()) for info in source]
        for name, entry_type, contents in (
            ('../outside', tarfile.REGTYPE, b'forged'),
            ('/etc/example', tarfile.REGTYPE, b'forged'),
            ('certs/https/link', tarfile.SYMTYPE, b''),
            ('certs/https/link', tarfile.LNKTYPE, b''),
            ('config/config.yaml', tarfile.REGTYPE, b'app: duplicate'),
        ):
            with self.subTest(name=name, type=entry_type):
                forged = self.work / 'forged.tar.gz'
                info = tarfile.TarInfo(name)
                info.type = entry_type
                info.size = len(contents)
                with tarfile.open(forged, 'w:gz') as output:
                    for member, data in entries:
                        output.addfile(member, io.BytesIO(data))
                    output.addfile(info, io.BytesIO(contents))
                with TemporaryDirectory(dir=self.work) as verify, self.assertRaises(STATE.StateError):
                    STATE.inspect(forged, Path(verify) / 'unpacked')
        with tarfile.open(self.work / 'tampered.tar.gz', 'w:gz') as output:
            for member, data in entries:
                if member.name == 'config/config.yaml':
                    data = b'app: changed\n'
                    member.size = len(data)
                output.addfile(member, io.BytesIO(data))
        with self.assertRaises(STATE.StateError):
            self.unpack(self.work / 'tampered.tar.gz')

    def test_backup_never_follows_source_links(self):
        (self.root / 'certs/https/read-outside').symlink_to(self.root / 'config')
        with self.assertRaises(STATE.StateError):
            STATE.capture(self.root, self.work, '1.1', 'none', 'full')


_CLI_FIXTURE = r'''
set -euo pipefail
source "$LIFECYCLE"
SSPP_PROJECT_NAME=offline-test
SSPP_ACTIVE_RELEASE=$SSPP_PREFIX/old
SSPP_RELEASE_VERSION=1.0
SSPP_RELEASES=$SSPP_PREFIX
SSPP_CONFIG_FILE=$SSPP_PREFIX/config.yaml
SSPP_BACKUP_DIR=$SSPP_PREFIX/backups
export SSPP_LC_TEST_TRACE=$SSPP_PREFIX/trace
mkdir -p "$SSPP_BACKUP_DIR"
printf 'before' > "$SSPP_PREFIX/database"
printf 'restored' > "$SSPP_PREFIX/backup.tar.gz"

sspp_require_release() { :; }
sspp_managed_file() { :; }
sspp_trusted_directory() { :; }
sspp_die() { printf '%s\n' "$*" >&2; exit 1; }
sspp_note() { printf '%s\n' "$*" >&2; }
docker() { [[ $1 == ps ]]; }
sspp_lc_database() {
    if [[ $1 == */old && $INVALID_CURRENT == yes && ${2:-validate} != restore-current ]]; then return 1; fi
    printf '%s\n' "$FIXTURE_DB"
}
sspp_lc_candidate_database() { printf '%s\n' "$CANDIDATE_DB"; }
sspp_lc_preflight() {
    printf 'preflight %s %s %s\n' "$1" "$2" "${3:-initial}" >> "$SSPP_LC_TEST_TRACE"
    if [[ $FAIL_PREFLIGHT == initial && $# == 2 ]]; then return 1; fi
    if [[ $FAIL_PREFLIGHT == recheck && $# == 3 ]]; then return 1; fi
    printf '7\n'
}
sspp_stage_release() { printf '%s/new\n' "$SSPP_PREFIX"; }
sspp_lc_target() { printf '%s/new\n' "$SSPP_PREFIX"; }
sspp_release_compose() {
    if [[ $2 == ps ]]; then
        if [[ " $RUNNING_SERVICES " == *" ${@: -1} "* ]]; then printf 'running\n'; fi
        return
    fi
    printf 'compose %s\n' "$*" >> "$SSPP_LC_TEST_TRACE"
}
sspp_activate_release() { printf 'active %s\n' "$1" >> "$SSPP_LC_TEST_TRACE"; }
sspp_restart_agent_sync() {
    if [[ $FIXTURE_FILE_AGENT == yes && ${SSPP_LC_AGENT_PAUSED:-no} == no ]]; then
        printf 'resume agent %s\n' "$1" >> "$SSPP_LC_TEST_TRACE"
    fi
}
if [[ $FIXTURE_FILE_AGENT != no ]]; then
    SSPP_CONFIG_DIR=$SSPP_PREFIX/config
    SSPP_RESTART_OVERLAY=$SSPP_PREFIX/overlay
    touch "$SSPP_RESTART_OVERLAY"
    if [[ $FIXTURE_FILE_AGENT == busy ]]; then
        mkdir -p -- "$SSPP_CONFIG_DIR/backups"
        printf '{"state": "applying"}\n' > "$SSPP_CONFIG_DIR/backups/.apply.json"
    fi
    sspp_restart_unit_name() { printf 'fixture-agent.service\n'; }
    sspp_restart_file_dropin_path() { printf '%s/dropin\n' "$SSPP_PREFIX"; }
    sspp_restart_file_dropin() { printf '[Service]\n'; }
    sspp_restart_file_dropin > "$SSPP_PREFIX/dropin"
    systemctl() {
        case $1 in
            is-active) return 0 ;;
            stop) printf 'pause agent %s\n' "$2" >> "$SSPP_LC_TEST_TRACE" ;;
            *) return 1 ;;
        esac
    }
fi
sspp_start_impl() {
    printf 'start %s\n' "$*" >> "$SSPP_LC_TEST_TRACE"
    if [[ $1 == */new && $FAIL_START == yes ]]; then
        printf changed > "$SSPP_PREFIX/database"
        return 1
    fi
}
sspp_lc_state() {
    case $5 in
        capture) printf 'snapshot %s\n' "$8" >> "$SSPP_LC_TEST_TRACE"
            cp "$SSPP_PREFIX/database" "$2/snapshot.tar.gz" ;;
        inspect) cp "$4" "$2/captured"
            if [[ $4 == "$SSPP_PREFIX/backup.tar.gz" ]]; then
                printf '0.9\n%s\nfull\n' "$ARCHIVE_DB"
            fi ;;
        apply) cp "$2/captured" "$SSPP_PREFIX/database"
            printf 'apply\n' >> "$SSPP_LC_TEST_TRACE" ;;
    esac
}
"$@"
'''


@unittest.skipUnless(os.name == 'posix', 'Linux installation tests')
class LifecycleCommandTests(unittest.TestCase):
    def invoke(self, *arguments, database='sqlite:control.sqlite3', fail='no', running='app proxy', preflight='yes',
               invalid_current=False, archive_db=None, candidate_db=None, file_agent='no'):
        prefix = Path(self.enterContext(TemporaryDirectory()))
        arguments = tuple(str(prefix / value) if value == 'backup.tar.gz' else value for value in arguments)
        env = {**os.environ, 'LIFECYCLE': str(LIB / 'lifecycle.sh'), 'SSPP_PREFIX': str(prefix),
               'FIXTURE_DB': database, 'FAIL_START': fail, 'RUNNING_SERVICES': running, 'FAIL_PREFLIGHT': preflight,
               'INVALID_CURRENT': 'yes' if invalid_current else 'no', 'ARCHIVE_DB': archive_db or database,
               'CANDIDATE_DB': candidate_db or database, 'FIXTURE_FILE_AGENT': file_agent}
        result = subprocess.run(['bash', '-c', _CLI_FIXTURE, 'lifecycle-test', *arguments],
                                env=env, text=True, capture_output=True, timeout=10)
        trace = prefix / 'trace'
        return prefix, result, trace.read_text() if trace.exists() else ''

    def test_backup_resumes_previous_services_without_migrations(self):
        prefix, result, trace = self.invoke('sspp_backup')
        self.assertEqual(result.returncode, 0, result.stderr)
        archive = Path(result.stdout.strip())
        self.assertEqual(archive.parent, prefix / 'backups')
        self.assertEqual(stat.S_IMODE(archive.stat().st_mode), 0o600)
        self.assertIn('stop proxy app\nsnapshot full\n', trace)
        self.assertIn('up -d --no-recreate --no-deps --no-build --pull never --wait --wait-timeout 120 app proxy\n', trace)
        self.assertNotIn('start ' + str(prefix), trace)

    def test_file_agent_is_paused_during_snapshot_and_resumed_on_success_or_failure(self):
        prefix, result, trace = self.invoke('sspp_backup', file_agent='yes')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(trace.splitlines()[0], 'pause agent fixture-agent.service')
        self.assertIn('snapshot full', trace)
        self.assertEqual(trace.splitlines()[-1], f'resume agent {prefix}/old')

        prefix, result, trace = self.invoke('sspp_upgrade', 'fixture', preflight='initial', file_agent='yes')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(trace.splitlines(), [
            'pause agent fixture-agent.service', f'preflight {prefix}/new upgrade initial',
            f'resume agent {prefix}/old',
        ])

    def test_lifecycle_waits_for_incomplete_file_configuration_apply(self):
        _, result, trace = self.invoke('sspp_backup', file_agent='busy')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('A file configuration apply or recovery is in progress', result.stderr)
        self.assertEqual(trace, '')

    def test_backup_restarts_only_services_running_before_capture(self):
        for running in ('proxy', ''):
            with self.subTest(running=running):
                _, result, trace = self.invoke('sspp_backup', running=running)
                self.assertEqual(result.returncode, 0, result.stderr)
                if running:
                    self.assertIn('--no-recreate --no-deps --no-build --pull never proxy\n', trace)
                else:
                    self.assertNotIn('up -d', trace)

    def test_upgrade_failure_restores_previous_state_and_starts_old_release(self):
        prefix, result, trace = self.invoke('sspp_upgrade', 'fixture', fail='yes')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((prefix / 'database').read_text(), 'before')
        self.assertIn(f'active {prefix}/new\nstart {prefix}/new --preflight-version 7 --force-recreate\n', trace)
        self.assertIn(f'apply\nactive {prefix}/old\ncompose {prefix}/old up -d --force-recreate --no-deps '
                      '--no-build --pull never --wait --wait-timeout 120 app proxy\n', trace)

    def test_upgrade_failure_recreates_only_services_running_before_switch(self):
        for running in ('app', 'proxy', ''):
            with self.subTest(running=running):
                prefix, result, trace = self.invoke('sspp_upgrade', 'fixture', running=running, fail='yes')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Returned to release 1.0.', result.stderr)
                old_up = [line for line in trace.splitlines() if line.startswith(f'compose {prefix}/old up ')]
                options = '--wait --wait-timeout 120 app' if running == 'app' else 'proxy'
                expected = [f'compose {prefix}/old up -d --force-recreate --no-deps --no-build '
                            f'--pull never {options}'] if running else []
                self.assertEqual(old_up, expected)

    def test_restore_checks_current_database_then_snapshots_and_validates_candidate(self):
        prefix, result, trace = self.invoke('sspp_restore', 'backup.tar.gz', invalid_current=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((prefix / 'database').read_text(), 'restored')
        self.assertIn(f'compose {prefix}/old stop proxy app\nsnapshot full\napply\n'
                      f'preflight {prefix}/new rollback initial\nactive {prefix}/new\n', trace)
        for mismatch in ({'archive_db': 'sqlite:other.sqlite3'}, {'candidate_db': 'sqlite:other.sqlite3'}):
            with self.subTest(mismatch=mismatch):
                prefix, result, trace = self.invoke('sspp_restore', 'backup.tar.gz', invalid_current=True, **mismatch)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('does not match the current installation', result.stderr)
                self.assertEqual(trace, '')
                self.assertEqual((prefix / 'database').read_text(), 'before')

    def test_restore_database_probe_ignores_unrelated_invalid_settings(self):
        prefix = Path(self.enterContext(TemporaryDirectory()))
        path = prefix / 'config.yaml'
        config = yaml.safe_load((ROOT / 'conf/config.yaml.example').read_text(encoding='utf-8'))
        config['ldap'].update(type='invalid_backend', host='directory.invalid', login_password='fixture-password')
        config['control'].update(enabled=True, audit_retention_days='invalid')
        config['control']['database'].update(engine='sqlite', name='/var/lib/sspp/control.sqlite3')
        env = {**os.environ, 'LIFECYCLE': str(LIB / 'lifecycle.sh'), 'APP_CONFIG_FILE': str(path),
               'SSPP_TEST_PYTHON': sys.executable}
        shell = r'''
set -euo pipefail
source "$LIFECYCLE"
sspp_release_compose() { shift 10; "$SSPP_TEST_PYTHON" -B "$@"; }
sspp_lc_database fixture "$1"
'''

        def probe(mode):
            path.write_text(yaml.safe_dump(config), encoding='utf-8')
            return subprocess.run(['bash', '-c', shell, 'database-probe', mode], env=env, cwd=ROOT,
                                  text=True, capture_output=True, timeout=10)

        strict = probe('validate')
        self.assertNotEqual(strict.returncode, 0)
        self.assertIn('ldap.type', strict.stderr)
        result = probe('restore-current')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'sqlite:control.sqlite3')
        config['control']['database']['name'] = '/outside.sqlite3'
        self.assertNotEqual(probe('restore-current').returncode, 0)
        config['control']['database'] = {
            'engine': 'postgresql', 'name': 'control', 'host': 'database.invalid', 'port': 5433,
            'user': 'fixture', 'sslmode': 'invalid',
        }
        result = probe('restore-current')
        self.assertEqual(result.returncode, 0, result.stderr)
        target = json.dumps(['database.invalid', '5433', 'control', 'fixture']).encode()
        self.assertEqual(result.stdout.strip(), f'postgresql:{sha256(target).hexdigest()}')

    def test_incompatible_publication_leaves_old_services_running(self):
        prefix, result, trace = self.invoke('sspp_upgrade', 'fixture', preflight='initial')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(trace, f'preflight {prefix}/new upgrade initial\n')
        self.assertEqual((prefix / 'database').read_text(), 'before')

    def test_publication_change_after_stop_restarts_old_services_without_switch(self):
        prefix, result, trace = self.invoke('sspp_upgrade', 'fixture', preflight='recheck')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f'preflight {prefix}/new upgrade initial\ncompose {prefix}/old stop proxy app\n', trace)
        self.assertIn(f'snapshot full\npreflight {prefix}/new upgrade 7\n', trace)
        self.assertIn('up -d --no-recreate --no-deps --no-build --pull never --wait --wait-timeout 120 app proxy\n', trace)
        self.assertNotIn('active ', trace)
        self.assertNotIn('apply', trace)

    def test_manual_rollback_preserves_database_and_skips_migrations(self):
        prefix, result, trace = self.invoke('sspp_rollback', 'older')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((prefix / 'database').read_text(), 'before')
        self.assertIn(f'preflight {prefix}/new rollback 7\nactive {prefix}/new\n', trace)
        self.assertIn(f'start {prefix}/new --skip-migrate --preflight-version 7 --force-recreate\n', trace)
        self.assertNotIn('apply', trace)

    def test_external_database_requires_explicit_flags_without_stopping_services(self):
        database = 'postgresql:' + 'a' * 64
        for command in (('sspp_backup',), ('sspp_upgrade', 'fixture'), ('sspp_rollback', 'older')):
            with self.subTest(command=command):
                _, result, trace = self.invoke(*command, database=database)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(trace, '')
        _, result, trace = self.invoke('sspp_backup', '--config-only', database=database)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(trace, 'snapshot config\n')
