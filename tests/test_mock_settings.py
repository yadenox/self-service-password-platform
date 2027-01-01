from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
import yaml

from apps.password_manager.management.commands.doctor import DeploymentChecks
from tests.settings import data as offline_config
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_defaults import BASE_DIR
from utils.config.django_runtime import build_runtime_settings
from utils.config.mock import mock_channel, mock_enabled
from utils.config.realms import use_realm


TEST_GROUP = "CN=Recovery Test,OU=Groups,DC=example,DC=invalid"
OTHER_GROUP = "CN=Another Test,OU=Groups,DC=example,DC=invalid"


class MockSettingsTests(SimpleTestCase):
    def setUp(self):
        self.data = deepcopy(offline_config)
        self.data["auth"] = {"providers": []}
        self.data["oauth"]["home_url"] = "https://password.example.invalid"
        self.data["app"]["allowed_hosts"] = ["password.example.invalid"]
        self.data["ldap"]["security"].update(
            validate_permissions_on_startup=True, validation_mode="strict",
        )
        temp = self.enterContext(TemporaryDirectory())
        self.data["control"].update(enabled=True, database={"engine": "sqlite", "name": str(Path(temp) / "offline.sqlite3")})
        self.data["recovery"] = {"reset": ["email", "sms"], "unlock": []}
        self.data["mock"] = {
            "enabled": True,
            "email": {"enabled": True},
            "sms": {"enabled": True},
            "inbox": {"enabled": True},
            "scope": {"allowed_realms": ["default"], "allowed_groups": [TEST_GROUP]},
        }
        self.fixture = Path(temp) / "config.yaml"

    def config(self):
        self.fixture.write_text(yaml.safe_dump(self.data), encoding="utf-8")
        config = ConfigManager()
        config.load_config(self.fixture, {})
        config.validate()
        return config

    def runtime(self, environment="test"):
        return build_runtime_settings(self.config(), {} if environment is None else {"APP_ENV": environment})

    def assert_rejected(self, field, environment="test"):
        with self.assertRaises(ConfigurationError) as failure:
            self.runtime(environment)
        self.assertEqual(failure.exception.field, field)

    def test_only_exact_dev_and_test_allow_mock(self):
        for environment in ("dev", "test"):
            with self.subTest(environment=environment):
                self.assertTrue(self.runtime(environment)["MOCK_ENABLED"])
        for environment in (None, "prod", "TEST", "Dev", "qa", "test "):
            with self.subTest(environment=environment):
                self.assert_rejected("mock.enabled", environment)

    def test_test_environment_keeps_production_https_and_ldap_checks(self):
        self.data["oauth"]["home_url"] = "http://password.example.invalid"
        self.assert_rejected("oauth.home_url")
        self.assertTrue(self.runtime("dev")["MOCK_ENABLED"])
        self.data["oauth"]["home_url"] = "https://password.example.invalid"
        self.data["ldap"]["use_ssl"] = False
        self.assert_rejected("ldap.use_ssl")

    def test_doctor_uses_same_offline_checks_without_contacting_delivery_backends(self):
        self.config()
        for name, expected in (("test", True), ("prod", False)):
            with self.subTest(environment=name):
                report = DeploymentChecks(Path(BASE_DIR), {
                    "APP_CONFIG_FILE": str(self.fixture), "APP_ENV": name,
                }).run(online=False, tls_dir=None, realm=None)
                self.assertEqual(report["ok"], expected, report)
                if not expected:
                    self.assertIn(("mock.enabled", "error"), [(row["id"], row["status"]) for row in report["checks"]])

        self.data["mock"]["inbox"]["enabled"] = False
        self.config()
        report = DeploymentChecks(Path(BASE_DIR), {
            "APP_CONFIG_FILE": str(self.fixture), "APP_ENV": "test",
        }).run(online=False, tls_dir=None, realm=None)
        self.assertFalse(report["ok"])
        errors = {row["id"] for row in report["checks"] if row["status"] == "error"}
        self.assertEqual(errors, {"recovery.reset"})

    def test_enabled_mock_requires_working_control_configuration(self):
        self.data["control"]["enabled"] = False
        self.assert_rejected("mock.enabled")
        self.data["control"]["enabled"] = True
        self.data["control"]["database"]["name"] = ""
        self.assert_rejected("control.database.name")

    def test_test_mode_only_waives_credentials_for_independent_recovery(self):
        self.data["notifications"]["email"].update(host_user="unused-username", host_password="")
        self.assertTrue(self.runtime()["MOCK_ENABLED"])
        self.data["sms"].update(enabled=True, provider="mock")
        self.assert_rejected("sms.provider")
        self.data["sms"]["enabled"] = False
        self.data["mock"]["sms"]["enabled"] = False
        self.assert_rejected("recovery.reset")

    def test_configured_scope_rejects_empty_unknown_duplicate_and_pattern_values(self):
        scope = self.data["mock"]["scope"]
        for invalid in (None, [], ["*"], ["unknown"], ["default", "default"], "default"):
            with self.subTest(realms=invalid), patch.dict(scope, {"allowed_realms": invalid}):
                self.assert_rejected("mock.scope.allowed_realms")

        for invalid in (
            None, [], ["*"], ["Recovery Test"], ["CN=Recovery Test"], ["CN=*,DC=example,DC=invalid"],
            [r"CN=\2A,DC=example,DC=invalid"], [TEST_GROUP, TEST_GROUP.lower()],
            [TEST_GROUP, {"name": "Recovery Test"}],
        ):
            with self.subTest(groups=invalid), patch.dict(scope, {"allowed_groups": invalid}):
                self.assert_rejected("mock.scope.allowed_groups")

    def test_range_and_boolean_checks(self):
        # Exercise business validation even for scalars rejected earlier by the native YAML loader.
        self.data["control"]["file_config"] = False
        cases = (
            ("email", "enabled", "true"),
            ("email", "delay_seconds", -1),
            ("sms", "delay_seconds", float("inf")),
            ("sms", "failure_rate", float("nan")),
            ("sms", "failure_rate", 1.01),
            ("inbox", "retention_minutes", 11),
            ("inbox", "retention_minutes", 0),
            ("inbox", "retention_minutes", True),
        )
        for section, key, invalid in cases:
            with self.subTest(field=key, value=invalid), patch.dict(self.data["mock"][section], {key: invalid}):
                self.assert_rejected(f"mock.{section}.{key}")

    def test_native_yaml_rejects_non_finite_mock_values(self):
        self.data["control"]["file_config"] = True
        for key, invalid in (("delay_seconds", float("inf")), ("failure_rate", float("nan"))):
            with self.subTest(field=key), patch.dict(self.data["mock"]["sms"], {key: invalid}):
                self.assert_rejected("configuration.yaml")

    def test_mail_and_sms_are_mocked_only_for_explicit_realms(self):
        self.data["realms"] = {
            "east": {"ldap": deepcopy(self.data["ldap"])},
            "west": {"ldap": deepcopy(self.data["ldap"]), "recovery": {}},
        }
        self.data["mock"]["scope"]["allowed_realms"] = ["east"]
        self.assertTrue(self.runtime()["MOCK_ENABLED"])
        config = self.config()
        with override_settings(MOCK_ENABLED=True), patch.object(get_config(), "_config", config.to_dict()):
            self.assertTrue(mock_enabled())
            with use_realm("east"):
                self.assertTrue(mock_channel("email"))
                self.assertFalse(mock_channel("email", realm="west"))
                self.assertFalse(mock_channel("totp"))
            with use_realm("west"):
                self.assertFalse(mock_channel("sms"))
            config.get("mock")["inbox"]["enabled"] = False
            self.assertFalse(mock_channel("email", realm="east"))

        self.data["realms"]["west"]["recovery"]["reset"] = ["sms"]
        self.assert_rejected("realms.west.recovery.reset")

    def test_disabled_mock_preserves_existing_provider_and_cache_behavior(self):
        self.data["mock"]["enabled"] = False
        self.data["sms"].update(enabled=False, provider="mock")
        self.data["recovery"] = {}
        runtime = self.runtime("prod")
        self.assertFalse(runtime["MOCK_ENABLED"])
        self.assertEqual(runtime["CACHES"]["default"]["KEY_PREFIX"], self.data["cache"]["key_prefix"])
        with override_settings(MOCK_ENABLED=False), patch.object(get_config(), "_config", self.config().to_dict()):
            self.assertFalse(mock_channel("email", realm="default"))

    def test_mock_state_cannot_cross_to_another_scope_or_production(self):
        mock_caches = self.runtime()["CACHES"]
        self.data["mock"]["scope"]["allowed_groups"] = [OTHER_GROUP]
        other_caches = self.runtime()["CACHES"]
        self.assertNotEqual(mock_caches["default"]["KEY_PREFIX"], other_caches["default"]["KEY_PREFIX"])

        with patch.dict(self.data["mock"], {"enabled": False}), patch.dict(self.data, {"recovery": {}}):
            production_caches = self.runtime("prod")["CACHES"]
        self.assertNotIn("sspp-mock", production_caches["default"]["KEY_PREFIX"])

        with override_settings(CACHES=mock_caches):
            session = SessionStore()
            session["mock_grant"] = "synthetic"
            session.save()
            cache.set("recovery-challenge", "synthetic", 60)
            self.assertEqual(SessionStore(session.session_key)["mock_grant"], "synthetic")
            self.addCleanup(self.clear_fixture_keys, mock_caches, session.session_key)

        for other in (other_caches, production_caches):
            with override_settings(CACHES=other):
                self.assertIsNone(cache.get("recovery-challenge"))
                self.assertNotIn("mock_grant", SessionStore(session.session_key))

    @staticmethod
    def clear_fixture_keys(caches, session_key):
        with override_settings(CACHES=caches):
            cache.delete("recovery-challenge")
            SessionStore(session_key).delete()

    def test_all_caches_use_deterministic_scope_prefix_without_key_material(self):
        groups = self.data["mock"]["scope"]["allowed_groups"]
        groups.append(OTHER_GROUP)
        original = self.runtime()["CACHES"]["default"]["KEY_PREFIX"]
        groups.reverse()
        self.data["app"]["secret_key"] = "independent-test-signing-secret-value"
        self.assertEqual(self.runtime()["CACHES"]["default"]["KEY_PREFIX"], original)
        self.assertNotIn(self.data["app"]["secret_key"], original)
        self.data["mock"]["sms"]["failure_rate"] = 0.25
        self.assertNotEqual(self.runtime()["CACHES"]["default"]["KEY_PREFIX"], original)

        with patch("utils.config.django_runtime._cache", return_value={
            "CACHES": {
                "default": {"KEY_PREFIX": "one"},
                "another": {"KEY_PREFIX": "two"},
            },
            "DATABASES": {"default": {}},
        }):
            configured = self.runtime()["CACHES"]
        for alias, prefix in (("default", "one:"), ("another", "two:")):
            self.assertTrue(configured[alias]["KEY_PREFIX"].startswith(prefix + "sspp-mock:"))
