import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import TestCase, skipUnless


ROOT = Path(__file__).resolve().parents[1]


@skipUnless(shutil.which("bash") and shutil.which("sha256sum"), "Linux shell tools required")
class LinuxDeliveryTests(TestCase):
    def shell(self, script, *args):
        return subprocess.run(
            ["bash", "-eu", "-o", "pipefail", "-c", "source deploy/linux/lib/core.sh\n" + script, "test", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_environment_keeps_dollar_values_and_skips_shell_expansion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.env"
            marker = root / "shell-executed"
            source.write_bytes(f"PASSWORD=$(touch {marker})$value\r\n".encode())
            run = self.shell(
                'declare -A settings; sspp_read_env "$1" settings; printf "%s" "${settings[PASSWORD]}"',
                str(source),
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stdout, f"$(touch {marker})$value")
            self.assertFalse(marker.exists())

    def test_environment_rejects_duplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.env"
            source.write_text("DJANGO_SECRET_KEY=first\nDJANGO_SECRET_KEY=second\n")
            run = self.shell('declare -A settings; sspp_read_env "$1" settings', str(source))
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("Duplicate environment key", run.stderr)
        self.assertNotIn("first", run.stderr)

    def test_bundle_rejects_checksum_paths_escaping_the_root(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "SHA256SUMS"
            source.write_text(f"{'0' * 64}  ../outside\n")
            run = self.shell('sspp_verify_bundle "$1"', directory)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("unsafe", run.stderr)

    def test_bundle_without_scheduler_files_retains_legacy_installer_compatibility(self):
        legacy = (
            "VERSION", "release.env", "install.sh", ".env.example", "conf/config.yaml.example",
            "deploy/linux/sspp", "deploy/linux/compose.yaml", "deploy/linux/compose.setup.yaml",
            "deploy/linux/lib/core.sh", "deploy/linux/lib/dependencies.sh", "deploy/linux/lib/lifecycle.sh",
            "deploy/linux/lib/lifecycle_state.py", "deploy/linux/fetch-docker.sh",
            "deploy/linux/docker-dependencies.tsv", "deploy/linux/docker-license-sources.tsv",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = []
            for member in legacy:
                fixture = root / member
                fixture.parent.mkdir(parents=True, exist_ok=True)
                content = f"legacy fixture for {member}\n".encode()
                fixture.write_bytes(content)
                manifest.append(f"{hashlib.sha256(content).hexdigest()}  {member}\n")
            (root / "SHA256SUMS").write_text("".join(manifest), encoding="utf-8")
            result = self.shell('sspp_verify_bundle "$1"', directory)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_start_migrates_only_a_configured_database(self):
        script = """
            SSPP_CONFIG_FILE=fixture.yaml
            sspp_managed_file() { :; }
            sspp_validate_config() { :; }
            sspp_lc_database() { printf '%s\\n' "$fixture_database"; }
            sspp_release_compose() { printf '%s\\n' "$*"; }
            fixture_database=$1
            sspp_start_impl fixture-release
        """
        for database in ("none", "sqlite:control.sqlite3", "postgresql:target"):
            with self.subTest(database=database):
                run = self.shell(script, database)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual("manage.py migrate" in run.stdout, database != "none")
                self.assertIn("up -d --no-build --pull never --wait", run.stdout)

    def test_upgrade_rechecks_publication_after_migration_and_before_start(self):
        script = """
            SSPP_CONFIG_FILE=fixture.yaml
            sspp_managed_file() { :; }
            sspp_validate_config() { :; }
            sspp_lc_database() { printf '%s\\n' sqlite:control.sqlite3; }
            sspp_release_compose() { printf '%s\\n' "$*"; }
            sspp_lc_preflight() { printf '%s\\n' "$*" >&2; return "$fixture_result"; }
            fixture_result=$1
            sspp_start_impl fixture-release --preflight-version 7
        """
        failed = self.shell(script, "1")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("manage.py migrate", failed.stdout)
        self.assertIn("fixture-release verify 7", failed.stderr)
        self.assertNotIn("up -d", failed.stdout)
        succeeded = self.shell(script, "0")
        self.assertEqual(succeeded.returncode, 0, succeeded.stderr)
        self.assertIn("up -d --no-build --pull never --wait", succeeded.stdout)

    def test_reminder_tick_uses_only_running_application_and_explicit_sender(self):
        definitions = (ROOT / "deploy/linux/sspp").read_text(encoding="utf-8").split("sspp_expiry_unit() {", 1)[1]
        definitions = "sspp_expiry_unit() {" + definitions.split("\nargs=()", 1)[0]
        script = definitions + """
            sspp_lock() { :; }
            sspp_compose() {
                if [[ $1 == ps ]]; then
                    printf '%s\\n' "$fixture_running"
                else
                    printf '%s\\n' "$*"
                fi
            }
            fixture_running=$1
            shift
            sspp_reminders "$@"
        """
        run = self.shell(script, "", "tick")
        self.assertEqual((run.returncode, run.stdout), (0, ""), run.stderr)
        run = self.shell(script, "fixture-app", "tick")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("exec -T app python manage.py schedule_expiry --once --source systemd", run.stdout)
        run = self.shell(script, "fixture-app", "run", "--realm", "staff")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("app python manage.py remind_expiry --realm staff", run.stdout)
        self.assertNotIn("--send", run.stdout)

    @skipUnless(getattr(os, "geteuid", lambda: -1)() == 0, "Root-only restart wrapper")
    def test_restart_operations_are_scoped_to_the_installed_app(self):
        source = (ROOT / "deploy/linux/sspp").read_text(encoding="utf-8")
        definitions = source[source.index("sspp_restart_unit() {"):source.index("\nargs=()")]
        script = definitions + r'''
            fixture_health=$1
            fixture_services=$2
            printf -v fixture_worker '%064d' 0
            shift 2
            SSPP_RESTART_OVERLAY=fixture.yaml
            sspp_managed_file() { :; }
            sspp_lock() { printf 'lock\n'; }
            sspp_compose() {
                case "$*" in
                    'ps --services --status running') printf '%s\n' "$fixture_services" ;;
                    'ps --all --no-trunc --format {{.Service}} {{.State}} {{.ExitCode}} {{.ID}}')
                        while IFS= read -r service; do printf '%s running 0 %s\n' "$service" "$fixture_worker"; done <<< "$fixture_services" ;;
                    'ps --all -q app') printf '0123456789ab\n' ;;
                    *) printf '%s\n' "$*" ;;
                esac
            }
            docker() {
                [[ ${1:-} == inspect && ${4:-} == -- ]] || return 1
                case ${5:-} in
                    0123456789ab) printf '%s\n' "$fixture_health" ;;
                    "$fixture_worker") printf '2026-12-28T00:00:42.123456789Z\n' ;;
                    *) return 1 ;;
                esac
            }
            sspp_restart_operation "$@"
        '''
        request = "0123456789abcdef0123456789abcdef"
        command = "exec -T app python manage.py console_restart"
        cases = (
            (("preflight", "1"), [f"{command} preflight 1"]),
            (("restart", "2"), ["lock", f"{command} preflight 2", "restart --no-deps app expiry-scheduler"]),
            (("finish", "3", request, "succeeded"), [f"{command} finish 3 {request} succeeded"]),
            (("health", "4"), [f"{command} confirm_scheduler 4 compose --started-after 2026-12-28T00:00:42.123456789Z"]),
            (("restart", "9223372036854775807"), [
                "lock", f"{command} preflight 9223372036854775807", "restart --no-deps app expiry-scheduler",
            ]),
        )
        for args, output in cases:
            with self.subTest(args=args):
                run = self.shell(script, "running healthy", "app\nexpiry-scheduler\nproxy\ncache", *args)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(run.stdout.splitlines(), output)

        run = self.shell(script, "", "app\nproxy", "restart", "1")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(run.stdout.endswith("restart --no-deps app\n"))

        for args in (("restart", "1", "proxy"), ("restart", "9223372036854775808"),
                     ("finish", "1", request, "unknown"), ("preflight", "--help"), ("health", "1")):
            with self.subTest(rejected=args):
                run = self.shell(script, "running unhealthy", "app", *args)
                self.assertNotEqual(run.returncode, 0)
                self.assertEqual(run.stdout, "")

    @skipUnless(getattr(os, "geteuid", lambda: -1)() == 0, "Root-owned socket directory")
    def test_restart_overlay_is_only_for_supported_opted_in_releases(self):
        script = r'''
            SSPP_PREFIX=$1
            SSPP_PROJECT_NAME=fixture
            sspp_layout
            sspp_runtime() { :; }
            sspp_release_meta() { :; }
            sspp_pin_offline_images() { :; }
            sspp_check_project_owner() { :; }
            sspp_restart_unit_name() { printf 'fixture-agent.service\n'; }
            docker() { printf '%s\n' "$@"; }
            systemctl() { printf '%s\n' "$@"; }
            sspp_release_compose "$1/new" config
            sspp_release_compose "$1/old" config
            sspp_setup_compose "$1/new" config
            sspp_restart_agent_sync "$1/new"
            sspp_restart_agent_sync "$1/old"
        '''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agent = root / "new/deploy/restart/agent.py"
            agent.parent.mkdir(parents=True)
            agent.touch()
            socket_dir = root / "run/restart"
            socket_dir.mkdir(parents=True, mode=0o750)
            overlay = root / "run/restart-compose.yaml"
            overlay.touch(mode=0o600)
            run = self.shell(script, directory)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stdout.splitlines().count(str(overlay)), 1)
            self.assertEqual(run.stdout.splitlines()[-4::2], ["restart", "stop"])

    def test_empty_ca_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "empty.pem"
            path.touch()
            run = self.shell('sspp_valid_ca "$1"', str(path))
        self.assertNotEqual(run.returncode, 0)

    def test_compose_project_rejects_containers_from_another_prefix(self):
        run = self.shell("""
            SSPP_PREFIX=/opt/sspp
            docker() { printf 'f001 /another/prefix\\n'; }
            sspp_check_project_owner sspp
        """)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("already uses Compose project", run.stderr)

    @skipUnless(getattr(os, "geteuid", lambda: -1)() == 0, "Root-owned installation layout")
    def test_certificate_bind_mounts_allow_the_container_group_to_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "sspp"
            run = self.shell(
                'SSPP_PREFIX=$1; SSPP_PROJECT_NAME=test; sspp_layout; sspp_lock; sspp_create_layout',
                str(root),
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            for path in (root / "certs/ldap", root / "certs/https"):
                details = path.stat()
                self.assertEqual(details.st_uid, 0)
                self.assertEqual(details.st_gid, 10001)
                self.assertEqual(details.st_mode & 0o777, 0o750)

    def test_offline_images_replace_stale_tags_and_require_the_bundled_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            image_directory = Path(directory) / "images"
            image_directory.mkdir()
            archive = image_directory / "sspp-images.tar"
            archive.touch()
            (image_directory / "identities.env").write_text(
                f"APP_CONFIG_ID=sha256:{'a' * 64}\nAPP_MANIFEST_ID=sha256:{'c' * 64}\n"
                f"PROXY_CONFIG_ID=sha256:{'b' * 64}\nPROXY_MANIFEST_ID=sha256:{'d' * 64}\n"
            )
            script = r'''
                SSPP_APP_IMAGE=sspp-offline/app:v1-amd64-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
                SSPP_PROXY_IMAGE=sspp-offline/proxy:v1-amd64-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
                declare -A fixture_ids
                sspp_offline_identities "$(dirname "$1")/identities.env" fixture_ids
                if [[ $2 == INVALID ]]; then
                    app_id=sha256:unexpected
                    proxy_id=${fixture_ids[PROXY_CONFIG_ID]}
                else
                    app_id=${fixture_ids[APP_${2}_ID]}
                    proxy_id=${fixture_ids[PROXY_${2}_ID]}
                fi
                uname() { printf 'x86_64\n'; }
                sspp_image_platform() { printf 'linux/amd64\n'; }
                sspp_image_id() {
                    if [[ ! -f $marker ]]; then
                        printf 'sha256:stale\n'
                    elif [[ $1 == "$SSPP_APP_IMAGE" || $1 == "$app_id" ]]; then
                        printf '%s\n' "$app_id"
                    elif [[ $1 == "$SSPP_PROXY_IMAGE" || $1 == "$proxy_id" ]]; then
                        printf '%s\n' "$proxy_id"
                    else
                        return 1
                    fi
                }
                marker=$1.$2.loaded
                docker() {
                    [[ $1 == load ]] || return 1
                    touch "$marker"
                }
                sspp_prepare_images "$1"
                [[ -f $marker ]]
                sspp_pin_offline_images "$3"
                printf '%s\n' "$SSPP_APP_IMAGE" "$SSPP_PROXY_IMAGE"
                '''
            for backend, result in (("CONFIG", r"sha256:a{64}\nsha256:b{64}\n"),
                                    ("MANIFEST", r"sha256:c{64}\nsha256:d{64}\n")):
                with self.subTest(backend=backend):
                    run = self.shell(script, str(archive), backend, directory)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertIsNotNone(re.fullmatch(result, run.stdout))
            run = self.shell(script, str(archive), "INVALID", directory)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("do not match the release identities", run.stderr)
