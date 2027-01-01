"""Smoke test the release application image through its normal entry points."""

import ast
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

from utils.plugins import KINDS, discover

PLUGIN_ASSETS = ("manifest.json", "schema.json", "locales/*.json", "notifications/schema.json",
                 "notifications/locales/*.json")
LOCALE_ASSETS = ("frontend.json", "javascript.json", "locale/*/LC_MESSAGES/django.mo", "schemas/*.json")
PLUGIN_DEV_DIRS = {"tests", "examples", "docs", "backups", "__pycache__", ".git", ".venv", "venv", ".pytest_cache"}
LEGACY_PACKAGES = {
    "sms": (Path("utils/sms/providers"), "_provider"),
    "authentication": (Path("utils/oauth/providers"), "_provider"),
    "notifications": (Path("apps/password_manager/office_message_providers"), "_provider"),
    "directory": (Path("utils/ldap/adapters"), "_adapter"),
}
LEGACY_REDIRECTS = {("utils.plugins", "load_legacy_provider"),
                    ("utils.sms.providers", "_load_legacy_sms_provider")}


def plugin_files(directory, kind):
    patterns = (*PLUGIN_ASSETS, *LOCALE_ASSETS) if kind == "locales" else PLUGIN_ASSETS
    for pattern in patterns:
        yield from (path for path in directory.glob(pattern) if path.is_file())
    for path in directory.rglob("*.py"):
        parents = path.relative_to(directory).parts[:-1]
        if (path.is_file() and not PLUGIN_DEV_DIRS.intersection(parents)
                and path.name != "conftest.py" and not path.name.startswith("test_")
                and not path.name.endswith("_test.py")):
            yield path


def _is_legacy_redirect(path):
    statements = ast.parse(path.read_bytes(), filename=str(path)).body
    names = {alias.asname or alias.name for statement in statements if isinstance(statement, ast.ImportFrom)
             for alias in statement.names if (statement.module, alias.name) in LEGACY_REDIRECTS}
    return any(
        isinstance(statement, ast.Expr) and isinstance(call := statement.value, ast.Call)
        and isinstance(call.func, ast.Name) and call.func.id in names
        and [arg.id if isinstance(arg, ast.Name) else None for arg in call.args] == ["__name__"]
        for statement in statements
    )


def _legacy_names(directory, suffix):
    sources = {path: path.stem.removesuffix(suffix) for path in directory.glob(f"*{suffix}.py")}
    sources.update((path, path.parent.name.removesuffix(suffix))
                   for path in directory.glob(f"*{suffix}/__init__.py"))
    if suffix == "_provider":
        sources.update((path, path.parent.name) for path in directory.glob("*/provider.py")
                       if not path.parent.name.endswith(suffix) and (path.parent / "__init__.py").is_file())
    return sorted({name for path, name in sources.items() if not _is_legacy_redirect(path)})


def provider_inventory():
    """List the source declarations independently of runtime registration."""
    plugins = {
        kind: sorted(path.parent for path in (Path("plugins") / kind).glob("*/manifest.json"))
        for kind in KINDS
    }
    return {
        "legacy": {kind: _legacy_names(*package) for kind, package in LEGACY_PACKAGES.items()},
        "plugins": {kind: [directory.name for directory in directories] for kind, directories in plugins.items()},
        "assets": sorted(path.as_posix() for kind, directories in plugins.items()
                         for directory in directories for path in plugin_files(directory, kind)),
    }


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
    import yaml

    inventory = provider_inventory()
    expected = json.loads(os.environ.pop("SSPP_IMAGE_PROVIDER_INVENTORY", "null"))
    if expected is not None:
        assert inventory == expected, (inventory, expected)
    files = {path.as_posix() for path in Path("plugins").rglob("*") if path.is_file() or path.is_symlink()}
    assets = set(inventory["assets"])
    assert files == assets, (files - assets, assets - files)
    run("manage.py", "check_plugins")

    with TemporaryDirectory(prefix="sspp-image-check-") as tmp:
        root = Path(tmp)
        config = yaml.safe_load(Path("conf/config.en.yaml.example").read_text(encoding="utf-8"))
        assert config == yaml.safe_load(Path("conf/config.yaml.example").read_text(encoding="utf-8"))
        assert config["control"]["file_config"] is True
        assert config["control"]["managed_config"] is False
        schema = json.loads(Path("conf/config.schema.json").read_text(encoding="utf-8"))
        assert schema["$schema"] == "http://json-schema.org/draft-07/schema#"
        for path in (
            "conf/config.yaml", "conf/config.en.yaml", "conf/config.yaml.bak", "conf/backups/.apply.json",
            "conf/schemas/config.yaml", "conf/schemas/backups/copy.json",
        ):
            assert not Path(path).exists(), path
        assert not Path("tests").exists()
        config["app"]["debug"] = True
        directory_types = set(inventory["legacy"]["directory"]) | set(inventory["plugins"]["directory"])
        assert directory_types, "The application image smoke test requires an installed directory adapter."
        if config["ldap"].get("type") not in directory_types:
            config["ldap"]["type"] = min(directory_types.intersection(config["ldap"]) or directory_types)
        config["ldap"].update(host="directory.invalid", login_password="fixture-password")
        config["ldap"]["security"].update(validate_permissions_on_startup=False, validation_mode="disabled")
        config["control"].update(enabled=True, file_config=False, managed_config=True)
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
        from django.urls import reverse
        from django.utils.html import escape
        from django.utils.translation import gettext, override
        from apps.password_manager.office_notifications import office_message_adapters
        from utils.config.schema_catalog import schema_documents
        from utils.config.schema_i18n import check_locale_coverage
        from utils.config.schema_manifest import check_plugin_schema_manifests, schema_manifest
        from utils.config.sms_provider_contracts import sms_provider_extensions
        from utils.i18n.locale_plugins import locale_plugins
        from utils.ldap.factory import LDAPFactory
        from utils.mfa_otp import otp_provider_statuses
        from utils.oauth.factory import OAuthFactory
        from utils.sms.factory import SMSFactory

        assert application is not None
        assert schema_manifest()["version"] == 1
        documents = schema_documents()
        assert {"deployment", "ldap"} <= documents.keys()
        check_plugin_schema_manifests()
        check_locale_coverage()
        discovered = {kind: discover(kind) for kind in inventory["plugins"]}
        for kind, plugins in discovered.items():
            assert {plugin.id for plugin in plugins} == set(inventory["plugins"][kind]), kind
        for kind in ("sms", "authentication", "notifications"):
            for plugin in discovered[kind]:
                declaration = json.loads((plugin.path / "schema.json").read_text(encoding="utf-8"))
                if "manifest" in declaration:
                    assert declaration["id"] in documents, (kind, plugin.id)
        assert {plugin.id for plugin in locale_plugins()} == set(inventory["plugins"]["locales"])
        available_otp = {item["id"] for item in otp_provider_statuses() if item["status"] == "available"}
        assert available_otp == set(inventory["plugins"]["mfa"])
        assert set(inventory["plugins"]["sms"]) <= sms_provider_extensions().keys()
        registered = {
            "authentication": set(OAuthFactory.login_providers()),
            "directory": set(LDAPFactory.get_supported_types()),
            "sms": set(SMSFactory.list_providers()) - {"mock"},
            "notifications": set(office_message_adapters()),
        }
        for kind, names in registered.items():
            declared = set(inventory["legacy"][kind]) | set(inventory["plugins"][kind])
            if kind == "sms":
                declared.discard("mock")
            assert names == declared, (kind, names, declared)
        browser = Client(HTTP_HOST="pwd.example.test")
        assert browser.get("/healthz", secure=True).status_code == 200
        assert browser.get("/console/", secure=True).status_code in (200, 302)
        assert reverse("saml_acs", kwargs={"realm": "default"}) == "/sso/saml/default/acs"
        assert reverse("teams_entry") == "/integrations/teams/"
        heading = "员工服务中心"
        with override("en"):
            translated = gettext(heading)
        assert translated != heading, "The employee English catalog did not load"
        portal = browser.get(reverse("serviceCenter"), secure=True, HTTP_ACCEPT_LANGUAGE="en")
        assert portal.status_code == 200
        assert portal.headers.get("Content-Language") == "en"
        assert escape(translated).encode() in portal.content


if __name__ == "__main__":
    if sys.argv[1:] == ["--provider-inventory"]:
        print(json.dumps(provider_inventory(), sort_keys=True))
    else:
        main()
