import json
import os
import runpy
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, override_settings

from apps.control.config_store import PublishedConfig
from apps.password_manager import api, views
from utils.config import get_config
from utils.config.django_defaults import BASE_DIR
from utils.config.django_runtime import build_runtime_settings
from utils.config import managed_runtime
from utils.password_validator import get_password_validator
from utils.sms.factory import SMSFactory


def yaml_config(database):
    config = deepcopy(get_config().to_dict())
    config["control"] = {"enabled": True, "database": {"engine": "sqlite", "name": str(database)}}
    return config


class ManagedRuntimeTests(SimpleTestCase):
    def setUp(self):
        original = get_config()
        file_data = yaml_config(Path(BASE_DIR) / "unused-managed-runtime.sqlite3")
        for patcher in (
            patch.object(original, "_config", file_data),
            patch.multiple(managed_runtime, _yaml_config=None, _yaml_settings=None, _initialized=False, _running_version=None),
            patch("utils.password_validator._password_validator", None),
            patch.dict(os.environ, {"APP_ENV": "dev"}),
            override_settings(SSPP_MANAGED_CONFIG=True, CONTROL_ENABLED=True),
        ):
            patcher.__enter__()
            self.addCleanup(patcher.__exit__, None, None, None)
        managed_runtime.capture_yaml_baseline(original, build_runtime_settings(original, os.environ))

    @override_settings(SSPP_MANAGED_CONFIG=False)
    def test_disabled_uses_yaml_without_reading_any_publication(self):
        with patch.object(managed_runtime, "_read_published_config") as read:
            managed_runtime.activate_managed_config()
        read.assert_not_called()
        self.assertFalse(managed_runtime.managed_config_enabled())
        self.assertIsNone(managed_runtime.get_managed_runtime_version())
        self.assertEqual(get_config().get("app.title"), managed_runtime.get_yaml_baseline().get("app.title"))

    @override_settings(CONTROL_ENABLED=False)
    def test_enabled_without_control_database_fails_before_reading_publication(self):
        with patch.object(managed_runtime, "_read_published_config") as read:
            with self.assertRaisesMessage(ImproperlyConfigured, "必须启用 control.enabled"):
                managed_runtime.activate_managed_config()
        read.assert_not_called()

    def test_startup_applies_publication_to_settings_and_existing_consumers_once(self):
        previous = get_password_validator()
        publication = PublishedConfig(41, {
            "app.title": "已发布平台",
            "password_policy.min_length": 16,
            "approvals.enabled": True,
            "approvals.operations": ["unlock"],
            "approvals.ttl_seconds": 180,
            "auth.session_timeout": 135,
            "auth.session_expire_at_browser_close": False,
            "notifications.operations.enabled": True,
            "notifications.expiry.enabled": True,
            "notifications.expiry.days": [4, 0],
            "notifications.email.host_user": "fixture-mail-user",
            "notifications.email.host_password": "fixture-mail-password",
            "notifications.email.from_email": "service@example.test",
        })
        original_databases = settings.DATABASES
        original_caches = settings.CACHES
        with (
            patch.object(managed_runtime, "_read_published_config", return_value=publication) as read,
            patch.object(SMSFactory, "_current_provider", object()),
        ):
            managed_runtime.activate_managed_config()
            managed_runtime.activate_managed_config()
            self.assertIsNone(SMSFactory._current_provider)
        read.assert_called_once_with()
        self.assertEqual(managed_runtime.get_managed_runtime_version(), 41)
        self.assertIs(settings.DATABASES, original_databases)
        self.assertIs(settings.CACHES, original_caches)
        self.assertEqual(settings.SESSION_COOKIE_AGE, 135)
        self.assertFalse(settings.SESSION_EXPIRE_AT_BROWSER_CLOSE)
        self.assertTrue(settings.APPROVALS_ENABLED)
        self.assertEqual(settings.APPROVAL_OPERATIONS, ["unlock"])
        self.assertEqual(settings.APPROVAL_TTL_SECONDS, 180)
        self.assertTrue(settings.PASSWORD_OPERATION_NOTIFICATIONS_ENABLED)
        self.assertTrue(settings.PASSWORD_EXPIRY_REMINDERS_ENABLED)
        self.assertEqual(settings.PASSWORD_EXPIRY_REMINDER_DAYS, [4, 0])
        self.assertEqual(settings.EMAIL_HOST_USER, "fixture-mail-user")
        self.assertEqual(settings.EMAIL_HOST_PASSWORD, "fixture-mail-password")
        self.assertEqual(settings.DEFAULT_FROM_EMAIL, "service@example.test")

        self.assertIsNot(get_password_validator(), previous)
        request = RequestFactory().get("/changePassword")
        with patch.object(views, "render", return_value=HttpResponse()) as render:
            response = views.index(request, manual=True)
        self.assertEqual(render.call_args.args[2]["password_rules"]["min_length"], 16)
        self.assertIn('no-store', response['Cache-Control'])
        payload = json.loads(api.api_password_rules(RequestFactory().get("/api/password/rules")).content)
        self.assertEqual(payload["data"]["min_length"], 16)

        baseline = managed_runtime.get_yaml_baseline()
        title = baseline.get("app.title")
        baseline.to_dict()["app"]["title"] = "仅修改返回的副本"
        self.assertEqual(managed_runtime.get_yaml_baseline().get("app.title"), title)
        self.assertEqual(get_config().get("app.title"), "已发布平台")

    def test_invalid_revision_fails_with_no_partial_install(self):
        publication = PublishedConfig(3, {"password_policy.min_length": 48, "app.title": "不应生效"})
        with patch.object(managed_runtime, "_read_published_config", return_value=publication):
            with self.assertRaisesMessage(ImproperlyConfigured, "版本 3 校验失败"):
                managed_runtime.activate_managed_config()
        self.assertEqual(get_config().get("app.title"), managed_runtime.get_yaml_baseline().get("app.title"))
        self.assertIsNone(managed_runtime.get_managed_runtime_version())

    def test_wsgi_loads_publication_after_django_and_before_ldap_and_middleware(self):
        calls = []
        with (
            patch("django.setup", side_effect=lambda **kwargs: calls.append(("django", kwargs))),
            patch.object(managed_runtime, "activate_managed_config", side_effect=lambda: calls.append("managed")),
            patch("apps.password_manager.apps.validate_ldap_startup", side_effect=lambda: calls.append("ldap")),
            patch("django.core.handlers.wsgi.WSGIHandler", side_effect=lambda: calls.append("handler")),
        ):
            runpy.run_module("config.wsgi")
        self.assertEqual(calls, [("django", {"set_prefix": False}), "managed", "ldap", "handler"])


class ManagedCommandTests(SimpleTestCase):
    def test_startup_fails_when_storage_is_missing_or_corrupt_and_rescue_does_not_require_it(self):
        with TemporaryDirectory(prefix="sspp-managed-cli-") as folder:
            root = Path(folder)
            config = root / "config.yaml"
            file_data = yaml_config(root / "control.sqlite3")
            file_data["control"]["managed_config"] = True
            config.write_text(yaml.safe_dump(file_data), encoding="utf-8")
            environ = {
                **{key: os.environ[key] for key in ("PATH", "PYTHONPATH", "SYSTEMROOT") if key in os.environ},
                "APP_ENV": "dev", "APP_CONFIG_FILE": str(config), "DJANGO_SETTINGS_MODULE": "config.settings",
                "PYTHONIOENCODING": "utf-8",
            }

            def run(*command, overrides=None):
                return subprocess.run(
                    [sys.executable, "-B", *command], cwd=BASE_DIR, env=environ | (overrides or {}),
                    capture_output=True, text=True, encoding="utf-8", timeout=20, check=False,
                )

            missing = run("manage.py", "check")
            self.assertEqual(missing.returncode, 1, missing.stderr)
            self.assertIn("执行 migrate", missing.stderr)
            migrated = run("manage.py", "migrate", "--noinput", "--verbosity=0")
            self.assertEqual(migrated.returncode, 0, migrated.stderr)
            self.assertEqual(json.loads(run("manage.py", "managed_config_status").stdout), {"published_version": 0})

            corrupt = "fixture-damaged-record-content"
            create = run("-c", (
                "import django; django.setup(); "
                "from apps.control.config_models import ManagedConfigVersion; "
                f"ManagedConfigVersion.objects.create(version=1, previous_version=0, encrypted_overrides={corrupt!r})"
            ))
            self.assertEqual(create.returncode, 0, create.stderr)
            rejected = run("manage.py", "check")
            self.assertEqual(rejected.returncode, 1, rejected.stderr)
            self.assertIn("完整性校验失败", rejected.stderr)
            self.assertNotIn(corrupt, rejected.stdout + rejected.stderr)
            yaml_check = run("manage.py", "check", overrides={"SSPP_MANAGED_CONFIG": "0"})
            self.assertEqual(yaml_check.returncode, 0, yaml_check.stderr)
            self.assertEqual(json.loads(run("manage.py", "managed_config_status").stdout), {"published_version": 1})

            raced = run("manage.py", "managed_config_rollback", "0", "--expected-version", "0")
            self.assertEqual(raced.returncode, 1, raced.stderr)
            rollback = run("manage.py", "managed_config_rollback", "0", "--expected-version", "1")
            self.assertEqual(rollback.returncode, 0, rollback.stderr)
            self.assertIn("已发布回退版本 2", rollback.stdout)
            self.assertEqual(json.loads(run("manage.py", "managed_config_status").stdout), {"published_version": 2})
            recovered = run("manage.py", "shell", "-c", (
                "from utils.config.managed_runtime import get_managed_runtime_version; "
                "print(get_managed_runtime_version())"
            ))
            self.assertEqual(recovered.returncode, 0, recovered.stderr)
            self.assertEqual(recovered.stdout.strip().splitlines()[-1], "2")
