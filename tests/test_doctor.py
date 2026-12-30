import json
import os
import subprocess
import sys
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from apps.password_manager.management.commands.doctor import NTLM_CHANNEL_BINDING_CHECK, probe_ldap
from utils.config import get_config
from utils.config.config_manager import ConfigManager
from utils.config.django_defaults import BASE_DIR


COMMAND = "apps.password_manager.management.commands.doctor"
CHANNEL_BINDING_SUPPORTED = "utils.ldap.channel_binding.channel_binding_supported"
SECRET = "doctor-fixture-signing-key-value-54221"
LDAP_PASSWORD = "doctor-fixture-ldap-secret"
OAUTH_SECRET = "doctor-fixture-oauth-secret"
PROXY_SECRET = "doctor-fixture-proxy-secret"


class DoctorTests(SimpleTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config_path = self.root / "config.yaml"
        self.logging_path = self.root / "logging.yaml"
        self.logging_path.write_text("version: 1\nhandlers: {}\n", encoding="utf-8")
        self.environment = {
            "APP_ENV": "",
            "APP_CONFIG_FILE": str(self.config_path),
            "APP_LOGGING_CONFIG_FILE": str(self.logging_path),
            "GUNICORN_WORKERS": "1",
            "APP_REPLICAS": "1",
            "DJANGO_SETTINGS_MODULE": "config.settings",
        }
        self.config = {
            "app": {"title": "Doctor fixture", "secret_key": SECRET},
            "auth": {"provider": "wework"},
            "oauth": {"home_url": "https://service.invalid"},
            "oauth_providers": {
                "wework": {"corp_id": "fixture", "agent_id": 123, "agent_secret": OAUTH_SECRET}
            },
            "ldap": {
                "type": "ad",
                "host": "directory.invalid",
                "domain": "example.invalid",
                "login_user": "doctor-fixture-account",
                "login_password": LDAP_PASSWORD,
                "base_dn": "dc=doctor-fixture,dc=invalid",
                "security": {"validate_permissions_on_startup": True, "validation_mode": "strict"},
            },
            "password_policy": {"min_length": 12},
            "cache": {"backend": "memory"},
            "network": {
                "proxy": {
                    "enabled": True,
                    "https_proxy": f"http://doctor-fixture-proxy-user:{PROXY_SECRET}@proxy.invalid:3128",
                }
            },
        }

    def write_config(self):
        self.config_path.write_text(yaml.safe_dump(self.config), encoding="utf-8")

    def run_doctor(self, *args, fails=False):
        output = StringIO()
        with patch.dict(os.environ, self.environment):
            if fails:
                with self.assertRaises(CommandError) as error:
                    call_command("doctor", "--json", *args, stdout=output)
                self.assertEqual(error.exception.returncode, 1)
            else:
                call_command("doctor", "--json", *args, stdout=output)
        text = output.getvalue()
        for secret in (SECRET, LDAP_PASSWORD, OAUTH_SECRET, PROXY_SECRET, "doctor-fixture-account"):
            self.assertNotIn(secret, text)
        return json.loads(text)

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(Path(BASE_DIR) / "manage.py"), "doctor", *args],
            cwd=self.root,
            env={**os.environ, **self.environment, "PYTHONIOENCODING": "utf-8"},
            capture_output=True,
            encoding="utf-8",
            timeout=20,
            check=False,
        )

    def test_valid_default_is_offline_and_leaves_config_unchanged(self):
        self.write_config()
        saved = deepcopy(get_config().to_dict())
        before = self.config_path.read_bytes()
        with (
            patch(f"{COMMAND}.probe_ldap") as probe,
            patch(CHANNEL_BINDING_SUPPORTED, return_value=False),
            patch("socket.getaddrinfo") as resolve,
        ):
            result = self.run_doctor()
        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "offline")
        checks = {check["id"]: check for check in result["checks"]}
        self.assertEqual(checks[NTLM_CHANNEL_BINDING_CHECK]["status"], "warning")
        self.assertIn("auto 模式将不启用", checks[NTLM_CHANNEL_BINDING_CHECK]["message"])
        probe.assert_not_called()
        resolve.assert_not_called()
        self.assertEqual(get_config().to_dict(), saved)
        self.assertEqual(self.config_path.read_bytes(), before)

    def test_ntlm_channel_binding_mode_reports_the_local_capability(self):
        for mode, supported, status, message in (
            ("auto", True, "ok", "LDAPS 连接将启用通道绑定"),
            ("auto", False, "warning", "auto 模式将不启用"),
            ("required", True, "ok", "已配置为要求通道绑定"),
            ("required", False, "error", "当前 ldap3 不支持"),
            ("disabled", True, "warning", "配置已关闭 NTLM 通道绑定"),
            (LDAP_PASSWORD, True, "error", "须为 auto、required 或 disabled"),
        ):
            with self.subTest(mode=mode, supported=supported):
                self.config["ldap"]["ad"] = {"channel_binding": mode}
                self.write_config()
                with patch(CHANNEL_BINDING_SUPPORTED, return_value=supported):
                    result = self.run_doctor(fails=status == "error")
                check = next(check for check in result["checks"] if check["id"] == NTLM_CHANNEL_BINDING_CHECK)
                self.assertEqual(check["status"], status)
                self.assertIn(message, check["message"])

    def test_required_mode_error_prevents_online_probe(self):
        self.config["ldap"]["ad"] = {"channel_binding": "required"}
        self.write_config()
        with patch(CHANNEL_BINDING_SUPPORTED, return_value=False), patch(f"{COMMAND}.probe_ldap") as probe:
            result = self.run_doctor("--online", fails=True)
        self.assertEqual({item["id"]: item["status"] for item in result["checks"]}["ldap.online"], "skip")
        probe.assert_not_called()

    def test_capable_client_needs_verified_ldaps_to_enable_cbt(self):
        self.config["ldap"]["ad"] = {"tls": {"validate_hostname": False}}
        self.write_config()
        with patch(CHANNEL_BINDING_SUPPORTED, return_value=True), patch(f"{COMMAND}.probe_ldap") as probe:
            result = self.run_doctor("--online", fails=True)
        checks = {check["id"]: check for check in result["checks"]}
        self.assertEqual(checks[NTLM_CHANNEL_BINDING_CHECK]["status"], "warning")
        self.assertIn("服务器证书和主机名校验", checks[NTLM_CHANNEL_BINDING_CHECK]["message"])
        self.assertEqual(checks["ldap.online"]["status"], "skip")
        probe.assert_not_called()

    def test_simple_directories_are_not_reported_as_ntlm(self):
        for ldap_type, mode, expected in (
            ("ad", "auto", None), ("ad", "disabled", None),
            ("ad", "required", "error"), ("openldap", "required", None),
        ):
            with self.subTest(ldap_type=ldap_type, mode=mode):
                self.config["ldap"].update(type=ldap_type, ad={"authentication": "simple", "channel_binding": mode})
                self.write_config()
                with patch(CHANNEL_BINDING_SUPPORTED) as capability:
                    result = self.run_doctor(fails=expected == "error")
                self.assertEqual({item["id"]: item["status"] for item in result["checks"]}.get(NTLM_CHANNEL_BINDING_CHECK), expected)
                capability.assert_not_called()

    def test_missing_config_cli_reports_json_even_with_explicit_prod_settings(self):
        result = self.run_cli("--settings=config.settings", "--json")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(str(self.config_path), result.stdout + result.stderr)
        self.assertIn("configuration.file", [check["id"] for check in json.loads(result.stdout)["checks"]])
        self.assertEqual(set(self.root.iterdir()), {self.logging_path})

    def test_bad_yaml_cli_never_prints_the_offending_source_line(self):
        self.config_path.write_text(f'app: "{SECRET}\n', encoding="utf-8")
        result = self.run_cli("--json")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertIn("configuration.yaml", [check["id"] for check in json.loads(result.stdout)["checks"]])

    def test_cli_does_not_run_logger_or_create_cache_directory(self):
        self.environment["APP_ENV"] = "dev"
        self.logging_path.write_text(
            "version: 1\nhandlers:\n  file:\n    class: logging.FileHandler\n"
            "    filename: create-only-on-real-start.log\n",
            encoding="utf-8",
        )
        self.config["cache"].update(backend="file", file={"location": str(self.root / "cache")})
        self.write_config()
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("预检通过", result.stdout)
        self.assertEqual(set(self.root.iterdir()), {self.config_path, self.logging_path})

    def test_checks_proxy_ldap_tls_and_runtime_errors_without_network(self):
        self.config["cache"]["backend"] = "redis"
        self.config["cache"]["redis"] = {"url": f"redis://user:{SECRET}@cache.invalid:broken"}
        self.config["ldap"]["ad"] = {"tls": {"local_certificate_file": str(self.root / OAUTH_SECRET)}}
        self.config["network"]["proxy"]["https_proxy"] += "/" + PROXY_SECRET
        self.write_config()
        with patch(f"{COMMAND}.probe_ldap") as probe:
            result = self.run_doctor("--online", fails=True)
        probe.assert_not_called()
        checks = {check["id"]: check["status"] for check in result["checks"]}
        self.assertEqual(checks["cache.redis.url"], "error")
        self.assertEqual(checks["network.proxy"], "error")
        self.assertEqual(checks["ldap.ad.tls.local_certificate_file"], "error")
        self.assertEqual(checks["ldap.online"], "skip")

    def test_online_does_not_connect_to_plaintext_ldap_url(self):
        self.config["ldap"]["host"] = "ldap://directory.invalid"
        self.write_config()
        with patch(f"{COMMAND}.probe_ldap") as probe:
            result = self.run_doctor("--online", fails=True)
        probe.assert_not_called()
        self.assertTrue(any(check["id"] == "ldap.host" and check["status"] == "error" for check in result["checks"]))

    def test_online_reports_failure_without_raw_ldap_exception(self):
        self.write_config()
        with patch(f"{COMMAND}.probe_ldap", side_effect=OSError(LDAP_PASSWORD)) as probe:
            result = self.run_doctor("--online", fails=True)
        self.assertEqual(result["checks"][-1]["status"], "error")
        probe.assert_called_once()

    def test_online_reports_success_after_static_checks(self):
        self.write_config()
        with (
            patch(f"{COMMAND}.probe_ldap", return_value=(True, "primary")) as probe,
            patch(CHANNEL_BINDING_SUPPORTED, return_value=False),
        ):
            result = self.run_doctor("--online")
        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "online")
        checks = {check["id"]: check for check in result["checks"]}
        self.assertEqual(checks[NTLM_CHANNEL_BINDING_CHECK]["status"], "warning")
        self.assertEqual(checks["ldap.online"]["status"], "ok")
        self.assertIn("单次绑定结果无法判断域控制器是否强制要求通道绑定", checks["ldap.online"]["message"])
        probe.assert_called_once()

    def test_multi_realm_validation_and_online_explicit_selection(self):
        base = {"ldap": self.config.pop("ldap"), "oauth_providers": self.config.pop("oauth_providers")}
        self.config["realms"] = realms = {
            "east": base, "west": deepcopy(base), "simple-ad": deepcopy(base), "openldap": deepcopy(base),
        }
        realms["east"]["ldap"]["ad"] = {"channel_binding": "disabled"}
        realms["west"]["ldap"].update(host="west-directory.invalid", ad={"authentication": "NTLM"})
        realms["simple-ad"]["ldap"]["ad"] = {"authentication": "simple"}
        realms["openldap"]["ldap"].update(type="openldap", login_user="cn=svc,dc=example,dc=invalid")
        self.write_config()

        def selected(config):
            self.assertEqual(config.current_realm(), "west")
            self.assertEqual(config.get("ldap.host"), "west-directory.invalid")
            return True, "replica"

        with (
            patch(f"{COMMAND}.probe_ldap", side_effect=selected) as probe,
            patch(CHANNEL_BINDING_SUPPORTED, return_value=True),
        ):
            result = self.run_doctor("--online", fails=True)
            probe.assert_not_called()
            result = self.run_doctor("--online", "--realm", "west")
        checks = {check["id"]: check["status"] for check in result["checks"]}
        self.assertEqual(checks["realms.east.ldap.tls"], "ok")
        self.assertEqual(checks["realms.west.ldap.tls"], "ok")
        self.assertEqual(checks["realms.west.ldap.online"], "warning")
        self.assertEqual({key: value for key, value in checks.items() if key.endswith(".ntlm_channel_binding")}, {
            "realms.east.ldap.ad.ntlm_channel_binding": "warning",
            "realms.west.ldap.ad.ntlm_channel_binding": "ok",
        })
        probe.assert_called_once()

    def test_all_enabled_authentication_providers_are_validated(self):
        self.config["auth"]["providers"] = ["wework", "feishu"]
        self.config["oauth_providers"]["feishu"] = {"app_id": "local-feishu"}
        self.write_config()
        result = self.run_doctor(fails=True)
        self.assertTrue(any(check["id"] == "oauth_providers.feishu.app_secret" for check in result["checks"]))

    def test_sqlite_preflight_checks_paths_without_creating_a_database(self):
        database = self.root / "control.sqlite3"
        self.config["control"] = {"enabled": True, "database": {"engine": "sqlite", "name": str(database)}}
        self.write_config()
        self.assertTrue(any(check["id"] == "database.sqlite" for check in self.run_doctor()["checks"]))
        self.assertFalse(database.exists())

        self.config["control"]["database"]["name"] = str(self.root / "missing" / "control.sqlite3")
        self.write_config()
        result = self.run_doctor(fails=True)
        self.assertTrue(any(check["id"] == "database.sqlite" and check["status"] == "error" for check in result["checks"]))
        self.assertFalse((self.root / "missing").exists())

    def test_https_certificate_checks_are_explicit_and_redacted(self):
        self.write_config()
        certs = self.root / LDAP_PASSWORD
        certs.mkdir()
        (certs / "server.crt").write_text(SECRET, encoding="utf-8")
        (certs / "server.key").write_text(SECRET, encoding="utf-8")
        result = self.run_doctor("--tls-dir", str(certs), fails=True)
        self.assertTrue(any(check["id"] == "https.certificate" and check["status"] == "error"
                            for check in result["checks"]))

    @patch(f"{COMMAND}.LDAPFactory.create_adapter")
    def test_ldap_probe_uses_read_only_adapter_from_selected_config(self, create_adapter):
        self.write_config()
        config = ConfigManager()
        config.load_config(self.config_path)
        adapter = create_adapter.return_value
        adapter.connection_timeout = 30
        adapter.response_timeout = 60
        adapter.__enter__.return_value = adapter
        adapter.probe_base.return_value = True
        adapter.connection_info.return_value = {"role": "primary"}
        self.assertEqual(probe_ldap(config), (True, "primary"))
        create_adapter.assert_called_once_with(read_only=True, config=config)
        self.assertEqual(adapter.connection_timeout, 10)
        self.assertEqual(adapter.response_timeout, 10)
        adapter.probe_base.assert_called_once_with()
        adapter.__exit__.assert_called_once()

        adapter.probe_base.side_effect = OSError(LDAP_PASSWORD)
        with self.assertRaises(OSError):
            probe_ldap(config)
        self.assertEqual(adapter.__exit__.call_count, 2)
