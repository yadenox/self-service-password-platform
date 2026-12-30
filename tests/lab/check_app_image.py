"""Smoke test the release application image through its normal entry points."""

import json
import os
import re
import subprocess
import sys
import time
from contextlib import closing
from http.client import HTTPConnection
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml


def run(*args):
    return subprocess.check_output([sys.executable, *args], text=True, timeout=60)


def check_http(command, port, host, paths):
    """Run one real HTTP listener at a time inside the network-isolated test container."""
    with subprocess.Popen([sys.executable, *command], stdout=subprocess.DEVNULL) as process:
        try:
            for path, expected in paths.items():
                deadline = time.monotonic() + 15
                while True:
                    try:
                        with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as client:
                            client.request("GET", path, headers={"Host": host})
                            response = client.getresponse()
                            body = response.read()
                        break
                    except ConnectionRefusedError:
                        if process.poll() is not None or time.monotonic() >= deadline:
                            raise
                        time.sleep(0.1)
                assert response.status == expected, (path, response.status)
                assert not re.search(r"\d+\.\d+", response.getheader("Server", "")), path
                for name in ("X-Powered-By", "X-Version", "X-App-Version", "X-Runtime-Version"):
                    assert not response.getheader(name), (path, name)
                assert not re.search(rb"(?:Django|Python|Gunicorn|WSGIServer)[ /]+\d+\.\d+|Django Version", body, re.I)
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()


def main():
    with TemporaryDirectory(prefix="sspp-image-check-") as tmp:
        root = Path(tmp)
        config = yaml.safe_load(Path("conf/config.yaml.example").read_text(encoding="utf-8"))
        config["app"]["debug"] = True
        config["ldap"].update(host="directory.invalid", login_password="fixture-password")
        config["ldap"]["security"].update(validate_permissions_on_startup=False, validation_mode="disabled")
        config["control"].update(enabled=True, managed_config=True)
        config["control"]["database"].update(name=str(root / "control.sqlite3"))
        config_path = root / "config.yaml"
        config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
        os.environ.update(
            APP_CONFIG_FILE=str(config_path), APP_ENV="dev", HOME_URL="https://pwd.example.test",
            DJANGO_SECRET_KEY="isolated-image-fixture-signing-key-000000000000",
        )

        assert "usage:" in run("-m", "apps.setup", "--help").lower()
        assert Path("apps/setup/templates/setup/wizard.html").is_file()
        assert Path("apps/setup/assets/setup.js").is_file()
        assert Path("static/js/deployment-yaml.js").is_file()
        assert json.loads(run("manage.py", "doctor", "--json"))["ok"] is True
        preflight = ("manage.py", "managed_config_preflight", "--json", "--expected-version", "0")
        assert json.loads(run(*preflight, "--allow-uninitialized"))["published_version"] == 0
        assert not (root / "control.sqlite3").exists()
        run("manage.py", "migrate", "--noinput")
        assert json.loads(run(*preflight))["published_version"] == 0
        run("manage.py", "check")
        run("manage.py", "makemigrations", "--check", "--dry-run")

        check_http(["-m", "apps.setup"], 8765, "127.0.0.1:8765", {"/": 200, "/missing": 404})
        paths = {"/healthz": 200, "/missing": 404}
        check_http(["-m", "gunicorn", "-c", "run/gunicorn_conf.py", "-b", "127.0.0.1:9000"],
                   9000, "pwd.example.test", paths)
        check_http(["manage.py", "runserver", "127.0.0.1:8000", "--noreload"],
                   8000, "pwd.example.test", {**paths, "/static/js/app.js": 200})

        import_module("utils.config.modules")
        application = import_module("config.wsgi").application
        from django.test import Client
        from utils.oauth.factory import OAuthFactory
        from utils.sms.factory import SMSFactory

        assert application is not None
        assert {"ding", "feishu", "oidc", "wework"} <= set(OAuthFactory.get_registered_providers())
        assert all(SMSFactory.get_provider_info(name)["registered"] for name in ("aliyun", "huawei", "tencent"))
        browser = Client(HTTP_HOST="pwd.example.test")
        assert browser.get("/healthz", secure=True).status_code == 200
        assert browser.get("/console/", secure=True).status_code in (200, 302)


if __name__ == "__main__":
    main()
