import hashlib
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase, skipUnless


ROOT = Path(__file__).resolve().parents[1]

FAKE_DOCKER = r"""
SSPP_ARCH=amd64
unset DOCKER_HOST DOCKER_CONTEXT
timeout() { shift; "$@"; }
docker() {
    case "$1 $2" in
        'context show') printf 'local\n' ;;
        'context inspect') printf '%s\n' "${fake_endpoint:-unix:///run/docker.sock}" ;;
        'info --format')
            [[ -z ${called-} ]] || touch "$called"
            [[ ${running:-yes} == yes ]] || return 1
            printf 'linux|%s|/var/lib/test-docker\n' "${architecture:-x86_64}"
            ;;
        'compose version') printf '%s\n' "${fake_version:-2.30.0}" ;;
        *) return 91 ;;
    esac
}
"""


@skipUnless(sys.platform == "linux" and shutil.which("bash"), "Linux shell tools required")
class LinuxDependencyTests(TestCase):
    def shell(self, script, *args):
        prelude = 'source deploy/linux/lib/dependencies.sh\nsspp_die() { printf "%s\\n" "$*" >&2; return 1; }\n'
        return subprocess.run(
            ["bash", "-eu", "-o", "pipefail", "-c", prelude + script, "test", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_supported_distro_and_architecture_matrix(self):
        releases = {
            "ubuntu": ("22.04", "24.04"),
            "debian": ("12", "13"),
            "rocky": ("9.7", "10.1"),
            "almalinux": ("9.7", "10.1"),
            "rhel": ("9.7", "10.1"),
        }
        arches = {"x86_64": "amd64", "aarch64": "arm64"}
        with tempfile.TemporaryDirectory() as directory:
            release = Path(directory) / "os-release"
            for distro, versions in releases.items():
                for version in versions:
                    release.write_text(f'ID={distro}\nVERSION_ID="{version}"\n')
                    for kernel, normalized in arches.items():
                        with self.subTest(distro=distro, version=version, arch=kernel):
                            run = self.shell(
                                r'''
                                fake_machine=$2
                                uname() { if [[ $1 == -s ]]; then printf 'Linux\n'; else printf '%s\n' "$fake_machine"; fi; }
                                detect_platform "$1"
                                printf '%s\n' "$SSPP_OS_ID $SSPP_OS_VERSION $SSPP_ARCH $SSPP_DOCKER_ARCH"
                                ''',
                                str(release),
                                kernel,
                            )
                            self.assertEqual(run.returncode, 0, run.stderr)
                            self.assertEqual(run.stdout.strip(), f"{distro} {version} {normalized} {kernel}")

    def test_unsupported_release_is_not_executed(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "executed"
            release = Path(directory) / "os-release"
            release.write_text(f'ID="$(touch {marker})"\nVERSION_ID=20.04\n')
            run = self.shell('detect_platform "$1"', str(release))
            self.assertNotEqual(run.returncode, 0)
            self.assertFalse(marker.exists())

    def test_unsupported_architecture_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            release = Path(directory) / "os-release"
            release.write_text("ID=debian\nVERSION_ID=13\n")
            run = self.shell(
                r'''
                uname() { if [[ $1 == -s ]]; then printf 'Linux\n'; else printf 's390x\n'; fi; }
                detect_platform "$1"
                ''',
                str(release),
            )
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("amd64", run.stderr)

    def test_reuses_local_engine_and_required_compose_version(self):
        run = self.shell(
            FAKE_DOCKER
            + r'''
            _sspp_install_dependencies() { printf 'unexpected dependency installation\n' >&2; return 91; }
            check_docker
            [[ $SSPP_DOCKER_ROOT == /var/lib/test-docker ]]
            ensure_docker /no/install/necessary
            '''
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        for version in ("2.29.7", "1.30.0", "unrecognized"):
            with self.subTest(version=version):
                run = self.shell(FAKE_DOCKER + 'fake_version=$1; check_docker', version)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("2.30.0", run.stderr)

    def test_install_never_touches_remote_docker(self):
        with tempfile.TemporaryDirectory() as directory:
            called = Path(directory) / "docker-info-called"
            for environment in ('DOCKER_HOST=tcp://engine.example.test:2376', 'fake_endpoint=ssh://engine.example.test'):
                with self.subTest(environment=environment):
                    run = self.shell(
                        FAKE_DOCKER + '\n' + environment + '\ncalled=$1\nensure_docker /no/install/necessary',
                        str(called),
                    )
                    self.assertNotEqual(run.returncode, 0)
                    self.assertFalse(called.exists())

    def test_existing_unusable_engine_and_old_plugin_are_preserved(self):
        for assignment, diagnostic in (
            ("running=no", "无法访问引擎"),
            ("architecture=aarch64", "架构"),
            ("fake_version=2.29.9", "原安装方式升级"),
        ):
            with self.subTest(case=assignment):
                run = self.shell(
                    FAKE_DOCKER
                    + '\n'
                    + assignment
                    + '\n_sspp_install_dependencies() { exit 91; }\nensure_docker /no/install/necessary',
                )
                self.assertEqual(run.returncode, 1, run.stderr)
                self.assertIn(diagnostic, run.stderr)

    def test_offline_assets_are_pinned_and_never_downloaded(self):
        with tempfile.TemporaryDirectory() as directory:
            trusted = Path(directory) / "trusted"
            payload = Path(directory) / "dependency"
            trusted.mkdir()
            payload.mkdir()
            engine = b"isolated synthetic engine"
            compose = b"isolated synthetic compose"
            engine_sum = hashlib.sha256(engine).hexdigest()
            compose_sum = hashlib.sha256(compose).hexdigest()
            checksums = f"{engine_sum}  docker.tgz\n{compose_sum}  docker-compose\n"
            (payload / "docker.tgz").write_bytes(engine)
            (payload / "docker-compose").write_bytes(compose)
            (payload / "SHA256SUMS").write_text(checksums)
            (trusted / "docker-dependencies.tsv").write_text(
                f"amd64\tx86_64\t29.10.2\t{engine_sum}\tv5.8.1\t{compose_sum}\n"
            )
            install = r'''
            _sspp_dependency_home=$1
            SSPP_ARCH=amd64 SSPP_DOCKER_ARCH=x86_64
            bash() { printf 'unexpected fetch\n' >&2; return 91; }
            mkdir() {
                if [[ ${!#} == /usr/local/lib/docker/cli-plugins ]]; then return 0; fi
                command mkdir "$@"
            }
            _sspp_install_new_file() {
                [[ $2 == /usr/local/lib/docker/cli-plugins/docker-compose && $3 == 0755 ]] || return 1
                printf 'synthetic installer reached\n'
            }
            _sspp_install_dependencies "$2" no
            '''
            run = self.shell(install, str(trusted), str(payload))
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("synthetic installer reached", run.stdout)

            (payload / "docker-compose").write_bytes(b"tampered")
            run = self.shell(install, str(trusted), str(payload))
            self.assertEqual(run.returncode, 1, run.stderr)
            self.assertIn("SHA256 校验失败", run.stderr)
            self.assertEqual(run.stdout, "")

            (payload / "SHA256SUMS").write_text(checksums + f"{engine_sum}  ../untrusted\n")
            run = self.shell(install, str(trusted), str(payload))
            self.assertEqual(run.returncode, 1, run.stderr)
            self.assertIn("版本锁不一致", run.stderr)
            self.assertEqual(run.stdout, "")

    def test_port_checks_detect_overlap_and_allow_a_distinct_interface(self):
        script = r'''
        listener=$1
        ss() { printf 'LISTEN 0 10 %s:8443 0.0.0.0:*\n' "$listener"; }
        HOST_IP=$2 check_host_ports 8443
        '''
        for listener, published, overlaps in (
            ("127.0.0.1", "127.0.0.1", True),
            ("0.0.0.0", "127.0.0.1", True),
            ("127.0.0.1", "0.0.0.0", True),
            ("[::]", "127.0.0.1", True),
            ("[::ffff:127.0.0.1]", "127.0.0.1", True),
            ("127.0.0.2", "127.0.0.1", False),
        ):
            with self.subTest(listener=listener, published=published):
                run = self.shell(script, listener, published)
                self.assertEqual(run.returncode, int(overlaps), run.stderr)

    @skipUnless(shutil.which("ss"), "iproute2 ss required")
    def test_live_loopback_listener_is_detected(self):
        addresses = [(socket.AF_INET, "127.0.0.1", "127.0.0.2")]
        if socket.has_ipv6:
            addresses.append((socket.AF_INET6, "::1", "0:0:0:0:0:0:0:1"))
        for family, address, alternate in addresses:
            with self.subTest(address=address), socket.socket(family, socket.SOCK_STREAM) as listener:
                listener.bind((address, 0))
                listener.listen()
                port = str(listener.getsockname()[1])
                run = self.shell('HOST_IP=$1 check_host_ports "$2"', address, port)
                self.assertEqual(run.returncode, 1, run.stderr)
                self.assertIn("监听地址占用", run.stderr)

                run = self.shell('HOST_IP=$1 check_host_ports "$2"', alternate, port)
                self.assertEqual(run.returncode, int(family == socket.AF_INET6), run.stderr)

    def test_disk_checks_the_existing_ancestor_and_both_destinations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            docker_root = root / "docker"
            docker_root.mkdir()
            run = self.shell(
                r'''
                SSPP_DOCKER_ROOT=$2
                df() {
                    if [[ ${!#} == "$SSPP_DOCKER_ROOT" ]]; then
                        printf 'Avail\n60\n'
                    else
                        [[ ${!#} == "$fake_target" ]] || return 91
                        printf 'Avail\n120\n'
                    fi
                }
                fake_target=$1
                check_host_resources "$fake_target/not-yet/created" 100
                ''',
                str(root),
                str(docker_root),
            )
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("至少 100 字节", run.stderr)
