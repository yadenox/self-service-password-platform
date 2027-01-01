"""Verify a managed-config restart in an isolated local Compose project.

Run as root on Linux with locally built images and the local Docker socket:
python -m tests.lab.restart_control --app-image IMAGE --proxy-image IMAGE
"""

import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit

import requests
import yaml

from tests.lab.linux_package import ADMIN_USER, activate_console, assert_local_docker, csrf, health, run


ROOT = Path(__file__).resolve().parents[2]
DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")
APP = "password-self-service"
PROXY = "password-self-openresty"
GROUP = "站点与品牌"
BEFORE = "Restart Lab YAML"
AFTER = "Restart Lab Published"
SETTINGS_PATH = "/console/settings/"
STATUS_PATH = "/console/config/restart-status/"
CONTAINER_SOCKET = "/run/sspp-restart/control.sock"


def local_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def write_yaml(path, value):
    path.write_text(yaml.safe_dump(value, allow_unicode=True), encoding="utf-8")


def make_tls(folder):
    folder.mkdir(mode=0o755)
    certificate = folder / "server.crt"
    key = folder / "server.key"
    run(
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-keyout", str(key), "-out", str(certificate), "-subj", "/CN=localhost",
        "-addext", "subjectAltName=DNS:localhost", "-addext", "extendedKeyUsage=serverAuth",
    )
    os.chown(key, 0, 101)
    key.chmod(0o640)
    return certificate


def prepare(folder, project, port, app_image, proxy_image, mount_worktree):
    origin = f"https://localhost:{port}"
    certificate = make_tls(folder / "tls")
    data = yaml.safe_load((ROOT / "conf/config.yaml.example").read_text(encoding="utf-8"))
    data["app"].update(title=BEFORE, debug=False, allowed_hosts=["localhost"])
    data["branding"] = {"name": BEFORE}
    data["auth"] = {"providers": [], "directory_login": True}
    data["oauth"]["home_url"] = origin
    data["ldap"].update(
        host="directory.invalid", domain="directory.invalid", base_dn="DC=directory,DC=invalid",
        login_user="offline-lab", login_password=secrets.token_urlsafe(32),
    )
    data["ldap"]["security"].update(validate_permissions_on_startup=False, validation_mode="disabled")
    data["cache"]["backend"] = "memory"
    data["control"].update(
        enabled=True, file_config=False, managed_config=True,
        database={"engine": "sqlite", "name": "/var/lib/sspp/control.sqlite3"},
    )
    write_yaml(folder / "application.yaml", data)
    state = folder / "state"
    state.mkdir(mode=0o700)
    os.chown(state, 10001, 10001)
    sockets = folder / "socket"
    sockets.mkdir(mode=0o750)
    os.chown(sockets, 0, 10001)
    env = folder / ".env"
    env.write_text(f"COMPOSE_PROJECT_NAME={project}\nDJANGO_SECRET_KEY={secrets.token_urlsafe(48)}\n", encoding="ascii")
    env.chmod(0o600)

    app_mounts = ["./application.yaml:/run/sspp/config.yaml:ro", "./state:/var/lib/sspp", "./socket:/run/sspp-restart:ro"]
    if mount_worktree:
        paths = (
            "apps", "utils", "config", "templates", "static", "manage.py", "run/gunicorn_conf.py",
            "run/healthcheck.py", "conf/config.yaml.example", "conf/config.en.yaml.example", "conf/config.schema.json",
            "conf/logging_config.yaml", "conf/schemas", "plugins",
        )
        app_mounts.extend(f"{ROOT / path}:/opt/project/{path}:ro" for path in paths)
    runtime = {"read_only": True, "pull_policy": "never", "tmpfs": ["/tmp:mode=1777"]}
    write_yaml(folder / "compose.yaml", {
        "name": project,
        "networks": {"default": {"driver_opts": {"com.docker.network.bridge.enable_ip_masquerade": "false"}}},
        "services": {
            APP: {
                **runtime, "image": app_image, "env_file": [".env"],
                "environment": {
                    "APP_ENV": "dev", "APP_CONFIG_FILE": "/run/sspp/config.yaml", "HOME_URL": origin,
                    "ENABLE_HTTPS": "true", "TRUST_PROXY_HEADERS": "true", "DJANGO_PORT": "9000",
                    "GUNICORN_WORKERS": "1", "GUNICORN_THREADS": "2", "LOG_PATH": "/tmp",
                    "SSPP_RESTART_SOCKET": CONTAINER_SOCKET, "SSPP_DEPLOYMENT_KIND": "compose",
                },
                "volumes": app_mounts,
                "healthcheck": {
                    "test": ["CMD", "python", "run/healthcheck.py"], "interval": "1s", "timeout": "3s", "retries": 10,
                },
            },
            PROXY: {
                **runtime, "image": proxy_image,
                "environment": {"HOME_URL": origin, "ENABLE_HTTPS": "true", "DJANGO_PORT": "9000"},
                "volumes": ["./tls:/run/sspp/tls:ro"], "ports": [f"127.0.0.1:{port}:8443"],
                "depends_on": {APP: {"condition": "service_healthy"}},
            },
        },
    })
    return origin, certificate, sockets / "control.sock"


def compose(folder, *args, **options):
    return run(*DOCKER, "compose", "--project-directory", str(folder), "--env-file", str(folder / ".env"),
               "-f", str(folder / "compose.yaml"), *args, **options)


def create_administrator(folder, password):
    compose(folder, "run", "--rm", "--no-deps", "-T", APP, "python", "manage.py", "migrate", "--noinput")
    seed = """
import json
import sys

import django
django.setup()

from django.contrib.auth import get_user_model
from apps.control.mfa import issue_console_activation
from apps.control.permissions import bootstrap_roles, grant_role

user = get_user_model().objects.create_user(username=sys.argv[1], password=json.load(sys.stdin)['password'])
bootstrap_roles()
grant_role(user, 'system')
print(issue_console_activation(user))
"""
    result = compose(folder, "run", "--rm", "--no-deps", "-T", APP, "python", "-c", seed, ADMIN_USER,
                     input_text=json.dumps({"password": password}), redact=(password,))
    token = result.stdout.strip().splitlines()[-1]
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token), "Console activation did not issue a credential."
    return token


def stop_agent(agent):
    if agent.poll() is not None:
        return
    agent.terminate()
    try:
        agent.wait(timeout=5)
    except subprocess.TimeoutExpired:
        agent.kill()
        agent.wait()


def wrapper_command(folder):
    wrapper = ROOT / "deploy/restart/wrapper.py"
    if not Path("/").stat().st_mode & 0o022:
        return [sys.executable, "-I", "-B", str(wrapper)]

    # Some WSL distributions expose / as writable by everyone. Give the
    # unmodified wrapper a private root without changing host permissions.
    launcher = folder / "isolated-wrapper.py"
    launcher.write_text("""
import os
import subprocess
import sys
from pathlib import Path

project, wrapper = Path(sys.argv[1]), Path(sys.argv[2])
root = project / "wrapper-root"
root.mkdir(mode=0o755, exist_ok=True)
for name in ("lib", "lib64"):
    symlink = root / name
    if not symlink.is_symlink():
        symlink.symlink_to("usr/" + name)

binds = (
    (Path("/usr"), root / "usr"),
    (project, root / project.relative_to("/")),
    (Path("/var/run/docker.sock"), root / "var/run/docker.sock"),
    (Path("/dev/null"), root / "dev/null"),
    (wrapper, root / "wrapper.py"),
)
for source, target in binds:
    if source.is_dir():
        target.mkdir(parents=True, exist_ok=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch(exist_ok=True)
    subprocess.run(["/usr/bin/mount", "--bind", str(source), str(target)], check=True)

os.chroot(root)
os.chdir("/")
os.execv("/usr/bin/python3", ["python3", "-I", "-B", "/wrapper.py", *sys.argv[3:]])
""", encoding="utf-8")
    return ["/usr/bin/unshare", "--mount", "--propagation", "private", sys.executable, "-I", "-B",
            str(launcher), str(folder), str(wrapper)]


def start_agent(folder, socket_path, output):
    return subprocess.Popen([
        sys.executable, "-B", str(ROOT / "deploy/restart/agent.py"), "--socket", str(socket_path),
        "--gid", "10001", "--mode", "compose", "--",
        *wrapper_command(folder), "compose",
        "--project-directory", str(folder), "--env-file", str(folder / ".env"),
        "--compose-file", str(folder / "compose.yaml"),
    ], stdout=output, stderr=output)


def wait_for_socket(agent, socket_path):
    deadline = monotonic() + 10
    while monotonic() < deadline and agent.poll() is None:
        if socket_path.is_socket():
            return
        sleep(0.1)
    raise AssertionError("Restart agent did not open the isolated socket.")


def instance_started(folder, service):
    container_id = compose(folder, "ps", "-q", service).stdout.strip()
    assert re.fullmatch(r"[0-9a-f]{12,64}", container_id), "Expected one project container."
    started_at = run(*DOCKER, "inspect", "--format", "{{.State.StartedAt}}", container_id).stdout.strip()
    return container_id, started_at


def editor(browser, origin):
    page = browser.get(f"{origin}{SETTINGS_PATH}", params={"group": GROUP}, timeout=8)
    assert page.status_code == 200 and 'name="yaml_text"' in page.text, page.status_code
    return page


def hidden(page, name):
    match = re.search(fr'name="{re.escape(name)}"\s+value="([^"]*)"', page.text)
    assert match is not None, f"Configuration form lacks {name}."
    return unescape(match[1])


def submit(browser, origin, page, action, extra):
    fields = {key: hidden(page, key) for key in ("expected_version", "draft_revision")}
    return browser.post(
        f"{origin}{SETTINGS_PATH}",
        data={**fields, "csrfmiddlewaretoken": csrf(page), "group": GROUP, "action": action, **extra},
        headers={"Origin": origin}, allow_redirects=False, timeout=15,
    )


def request_restart(browser, origin, password):
    initial = editor(browser, origin)
    assert hidden(initial, "expected_version") == "0"
    saved = submit(browser, origin, initial, "save", {"mode": "yaml", "yaml_text": yaml.safe_dump({"branding": {"name": AFTER}})})
    assert saved.status_code == 302, ("save", saved.status_code)
    draft = editor(browser, origin)
    assert hidden(draft, "draft_revision")
    accepted = submit(browser, origin, draft, "publish_restart", {"password": password})
    assert accepted.status_code == 302, ("publish_restart", accepted.status_code)
    receipt = parse_qs(urlsplit(accepted.headers["Location"]).query)
    restart_id, = receipt["restart"]
    version, = receipt["restart_target"]
    assert re.fullmatch(r"[0-9a-f]{32}", restart_id) and version == "1"
    return restart_id, int(version)


def wait_for_revision(browser, origin, restart_id, version):
    deadline = monotonic() + 125
    last = None
    while monotonic() < deadline:
        try:
            response = browser.get(
                f"{origin}{STATUS_PATH}", params={"id": restart_id, "version": version},
                allow_redirects=False, timeout=6,
            )
        except (requests.ConnectionError, requests.Timeout):
            sleep(0.5)
            continue
        if response.status_code == 200:
            last = response.json()
            if last.get("state") == "ready":
                assert last.get("id") == restart_id and last.get("version") == version, last
                assert last.get("running_version") == last.get("published_version") == version, last
                return last
            if last.get("state") == "failed":
                raise AssertionError(f"Restart agent reported failure: {last}")
        else:
            last = response.status_code
        sleep(0.5)
    raise AssertionError(f"Restart did not reach the published revision: {last}")


def assert_title(browser, origin, title):
    homepage = browser.get(origin, timeout=8)
    assert homepage.status_code == 200 and f"<title>{title}</title>" in homepage.text, homepage.status_code


def exercise(folder, project, app_image, proxy_image, mount_worktree):
    origin, certificate, socket_path = prepare(folder, project, local_port(), app_image, proxy_image, mount_worktree)
    password = "Offline-Console-" + secrets.token_urlsafe(28)
    try:
        activation = create_administrator(folder, password)
        with (folder / "agent.log").open("w", encoding="utf-8") as output:
            agent = start_agent(folder, socket_path, output)
            try:
                wait_for_socket(agent, socket_path)
                compose(folder, "up", "--detach", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "40")
                old_app = instance_started(folder, APP)
                old_proxy = instance_started(folder, PROXY)
                with requests.Session() as browser:
                    browser.trust_env = False
                    browser.verify = str(certificate)
                    health(browser, origin)
                    assert_title(browser, origin, BEFORE)
                    activate_console(browser, origin, password, activation)
                    restart_id, version = request_restart(browser, origin, password)
                    status = wait_for_revision(browser, origin, restart_id, version)
                    assert status.get("mode") == "compose", status
                    health(browser, origin)
                    assert_title(browser, origin, AFTER)
                app = instance_started(folder, APP)
                assert app[0] == old_app[0] and app[1] != old_app[1], "Expected a new application process."
                assert instance_started(folder, PROXY) == old_proxy, "Proxy was unexpectedly restarted."
                print(f"Compose restart verified. Published revision {version} is running and healthy.")
            finally:
                stop_agent(agent)
    finally:
        compose(folder, "down", "--volumes", "--remove-orphans", "--timeout", "10")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-image", required=True)
    parser.add_argument("--proxy-image", required=True)
    parser.add_argument("--mount-worktree", action="store_true", help="Mount current application code read-only.")
    args = parser.parse_args()
    assert_local_docker()
    for image in (args.app_image, args.proxy_image):
        run(*DOCKER, "image", "inspect", image)
    project = "sspprestartlab-" + secrets.token_hex(8)
    # The production wrapper requires directories that are owned by root and are not group-writable.
    with TemporaryDirectory(prefix=project + ".", dir="/root") as path:
        exercise(Path(path), project, args.app_image, args.proxy_image, args.mount_worktree)


if __name__ == "__main__":
    main()
