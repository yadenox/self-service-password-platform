from copy import deepcopy
import os
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, SimpleTestCase, override_settings
from django.urls import reverse
import yaml

from apps.password_manager import views
from apps.password_manager.apps import validate_ldap_startup
from tests.settings import data as offline_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_defaults import BASE_DIR
from utils.config.django_runtime import build_runtime_settings, config_path
from utils.ldap.factory import LDAPFactory
from utils.ldap.security_validator import LDAPSecurityValidator


class RuntimeSettingsTests(SimpleTestCase):
    def setUp(self):
        self.data = deepcopy(offline_config)
        self.data["oauth"]["home_url"] = "password.example.invalid:8443"
        del self.data["app"]["allowed_hosts"]
        self.data["ldap"]["security"].update(
            validate_permissions_on_startup=True, validation_mode="strict"
        )
        self.folder = self.enterContext(TemporaryDirectory())
        self.config_file = Path(self.folder) / "config.yaml"

    def runtime(self, environ=None):
        environ = {} if environ is None else environ
        self.config_file.write_text(yaml.safe_dump(self.data), encoding="utf-8")
        config = ConfigManager()
        config.load_config(self.config_file, environ)
        config.validate()
        return build_runtime_settings(config, environ)

    def assert_invalid(self, field, environ=None):
        with self.assertRaises(ConfigurationError) as failure:
            self.runtime(environ)
        self.assertEqual(failure.exception.field, field)

    def test_enabled_sms_reports_invalid_challenge_key_before_first_request(self):
        self.data["sms"]["enabled"] = True
        for key, invalid in (
            ("code.length", False), ("code.expire_seconds", 0), ("code.code_type", "arbitrary"),
            ("rate_limiting.same_mobile_interval", -1), ("rate_limiting.same_mobile_daily_limit", 1.2),
            ("rate_limiting.verify_max_attempts", "5"),
        ):
            section, field = key.split(".")
            with self.subTest(key=key), patch.dict(self.data["sms"][section], {field: invalid}):
                self.assert_invalid("sms." + key)

    def test_production_uses_one_fixed_https_origin_and_secure_cookies(self):
        self.data["auth"].update(session_timeout=240, session_expire_at_browser_close=False)
        self.data["security"]["session"].update(max_lifetime=180, absolute_timeout=900)
        settings = self.runtime()
        self.assertEqual(settings["ALLOWED_HOSTS"], ["password.example.invalid"])
        self.assertEqual(settings["PUBLIC_ORIGIN"], "https://password.example.invalid:8443")
        self.assertEqual(settings["CSRF_TRUSTED_ORIGINS"], ["https://password.example.invalid:8443"])
        self.assertTrue(settings["SECURE_SSL_REDIRECT"])
        self.assertTrue(settings["SESSION_COOKIE_SECURE"])
        self.assertTrue(settings["SESSION_COOKIE_HTTPONLY"])
        self.assertEqual(settings["SESSION_COOKIE_SAMESITE"], "Lax")
        self.assertTrue(settings["CSRF_COOKIE_SECURE"])
        self.assertTrue(settings["CSRF_COOKIE_HTTPONLY"])
        self.assertEqual(settings["SESSION_COOKIE_AGE"], 180)
        self.assertFalse(settings["SESSION_EXPIRE_AT_BROWSER_CLOSE"])
        self.assertFalse(settings["SESSION_SAVE_EVERY_REQUEST"])
        self.assertEqual(settings["LDAP_STARTUP_CHECK_MODE"], "strict")

    def test_public_origin_uses_browser_authority_for_default_ports(self):
        for configured, environ, expected in (
            ("https://password.example.invalid:443", {}, "https://password.example.invalid"),
            ("password.example.invalid:443", {}, "https://password.example.invalid"),
            ("https://[2001:db8::1]:443", {}, "https://[2001:db8::1]"),
            ("http://password.example.invalid:80", {"APP_ENV": "dev"}, "http://password.example.invalid"),
        ):
            with self.subTest(configured=configured):
                self.data["oauth"]["home_url"] = configured
                settings = self.runtime(environ)
                self.assertEqual(settings["PUBLIC_ORIGIN"], expected)
                self.assertEqual(settings["CSRF_TRUSTED_ORIGINS"], [expected])

    def test_oauth_callback_accepts_browser_request_without_configured_default_port(self):
        self.data["oauth"]["home_url"] = "https://password.example.invalid:443"
        self.data["cache"]["memory"]["location"] = "runtime-oauth-origin-test"
        settings = self.runtime()
        del settings["DATABASES"]
        client = Client(HTTP_HOST="password.example.invalid")
        with override_settings(**settings), patch.object(
            views.provider, "get_user_detail", return_value=(False, None, None),
        ) as exchange:
            start = client.get(reverse("auth"), secure=True).context["oauth_config"]
            callback = client.get(
                reverse("resetPassword"), {"code": "offline-code", "state": start["state"]}, secure=True,
            )

        self.assertRedirects(callback, "/messages?result=OAUTH_FAILED", fetch_redirect_response=False)
        exchange.assert_called_once_with("offline-code", "https://password.example.invalid/resetPassword")

    def test_runtime_rejects_invalid_password_policy(self):
        for field, value in (
            ("forbidden_regex", ["["]),
            ("forbidden_password_file", str(Path(self.folder) / "missing-password-dictionary")),
            ("check_history", True),
        ):
            with self.subTest(field=field), patch.dict(self.data["password_policy"], {field: value}):
                self.assert_invalid(f"password_policy.{field}")

    def test_rejects_wildcard_or_unrelated_allowed_hosts(self):
        for hosts in (["*"], [".example.invalid"], ["another.example.invalid"]):
            with self.subTest(hosts=hosts):
                self.data["app"]["allowed_hosts"] = hosts
                self.assert_invalid("app.allowed_hosts")

    def test_production_disallows_cleartext_callbacks_and_origin_credentials(self):
        for origin in ("http://password.example.invalid", "https://user:secret@password.example.invalid"):
            with self.subTest(origin=origin):
                self.data["oauth"]["home_url"] = origin
                self.assert_invalid("oauth.home_url")

    def test_proxy_scheme_is_only_enabled_by_explicit_configuration(self):
        settings = self.runtime()
        self.assertIsNone(settings["SECURE_PROXY_SSL_HEADER"])
        self.assertFalse(settings["USE_X_FORWARDED_HOST"])

        self.data["app"]["trust_proxy_headers"] = "${TRUST_PROXY_HEADERS:false}"
        settings = self.runtime({"TRUST_PROXY_HEADERS": "true"})
        self.assertEqual(settings["SECURE_PROXY_SSL_HEADER"], ("HTTP_X_FORWARDED_PROTO", "https"))
        self.assertFalse(settings["USE_X_FORWARDED_HOST"])

    def test_middleware_rejects_unknown_hosts_and_ignores_untrusted_proxy_headers(self):
        client = Client()
        runtime = self.runtime()
        del runtime["DATABASES"]
        with override_settings(**runtime):
            response = client.get("/healthz", HTTP_HOST="password.example.invalid:8443", HTTP_X_FORWARDED_PROTO="https")
            self.assertEqual(response.status_code, 301)
            response = client.get("/healthz", secure=True, HTTP_HOST="untrusted.example.invalid")
            self.assertEqual(response.status_code, 400)

        self.data["app"]["trust_proxy_headers"] = True
        runtime = self.runtime()
        del runtime["DATABASES"]
        with override_settings(**runtime):
            response = client.get(
                "/healthz", HTTP_HOST="password.example.invalid:8443", HTTP_X_FORWARDED_PROTO="https",
                HTTP_X_FORWARDED_HOST="untrusted.example.invalid",
            )
            self.assertEqual(response.status_code, 200)

    def test_production_rejects_insecure_ldap_config(self):
        for field, section, key, value in (
            ("ldap.host", self.data["ldap"], "host", "ldap://directory.invalid"),
            ("ldap.use_ssl", self.data["ldap"], "use_ssl", False),
            ("ldap.ad.tls.validate", self.data["ldap"]["ad"]["tls"], "validate", "none"),
            ("ldap.ad.tls.validate_hostname", self.data["ldap"]["ad"]["tls"], "validate_hostname", False),
            ("ldap.security.validation_mode", self.data["ldap"]["security"], "validation_mode", "warning"),
            ("ldap.security.validation_mode", self.data["ldap"]["security"], "validate_permissions_on_startup", False),
        ):
            with self.subTest(field=field), patch.dict(section, {key: value}):
                self.assert_invalid(field)

    def test_ad_channel_binding_accepts_legacy_and_case_insensitive_modes(self):
        section = self.data["ldap"]["ad"]
        section.pop("channel_binding", None)
        with patch("utils.ldap.channel_binding.channel_binding_supported", return_value=False):
            self.assertEqual(self.runtime()["LDAP_STARTUP_CHECK_MODE"], "strict")
            for mode in ("AuTo", "DISABLED"):
                with self.subTest(mode=mode), patch.dict(section, {"channel_binding": mode}):
                    self.assertEqual(self.runtime()["LDAP_STARTUP_CHECK_MODE"], "strict")
            section["channel_binding"] = "ReQuIrEd"
            with self.assertRaises(ConfigurationError) as failure:
                self.runtime()
            self.assertEqual(failure.exception.field, "ldap.ad.channel_binding")
            self.assertIn("ldap3", failure.exception.detail)
        with patch("utils.ldap.channel_binding.channel_binding_supported", return_value=True):
            self.assertEqual(self.runtime()["LDAP_STARTUP_CHECK_MODE"], "strict")

    def test_required_ad_channel_binding_rejects_simple_and_unverified_ldaps(self):
        ldap = self.data["ldap"]
        ldap["ad"]["channel_binding"] = "required"
        with patch("utils.ldap.channel_binding.channel_binding_supported", return_value=True):
            for section, field, value in (
                (ldap["ad"], "authentication", "simple"),
                (ldap, "use_ssl", False),
                (ldap, "host", " LDAP://directory.invalid"),
                (ldap["ad"]["tls"], "validate", "optional"),
                (ldap["ad"]["tls"], "validate_hostname", False),
            ):
                with self.subTest(field=field), patch.dict(section, {field: value}):
                    self.assert_invalid("ldap.ad.channel_binding", {"APP_ENV": "dev"})
                    with patch.dict(ldap["ad"], {"channel_binding": "auto"}):
                        self.assertTrue(self.runtime({"APP_ENV": "dev"}))

    def test_invalid_ad_channel_binding_reports_the_configured_realm(self):
        ldap = self.data["ldap"]
        for value in ("unrecognized-cbt-value", "", None, True):
            with self.subTest(value=value), patch.dict(ldap["ad"], {"channel_binding": value}):
                self.assert_invalid("ldap.ad.channel_binding")

        self.data["realms"] = {
            "company": {"ldap": ldap, "oauth_providers": self.data["oauth_providers"]},
            "branch": {"ldap": deepcopy(ldap), "oauth_providers": self.data["oauth_providers"]},
        }
        branch = self.data["realms"]["branch"]["ldap"]
        branch["ad"]["channel_binding"] = "required"
        with patch("utils.ldap.channel_binding.channel_binding_supported", return_value=False):
            self.assert_invalid("realms.branch.ldap.ad.channel_binding")
            branch["type"] = "openldap"
            self.assertTrue(self.runtime())

    def test_service_account_search_can_use_a_separate_base_dn(self):
        self.data["ldap"]["security"]["service_account_base_dn"] = "ou=Services,dc=example,dc=invalid"
        self.assertEqual(self.runtime()["LDAP_STARTUP_CHECK_MODE"], "strict")
        self.data["ldap"]["security"]["service_account_base_dn"] = "invalid DN"
        self.assert_invalid("ldap.security.service_account_base_dn")

    def test_production_requires_enabled_oauth_credentials_and_disallows_mock_sms(self):
        self.data["auth"].update(providers=["wework"], directory_login=False)
        with patch.dict(self.data["oauth_providers"]["wework"], {"agent_secret": ""}):
            self.assert_invalid("oauth_providers.wework.agent_secret")
        self.data["sms"].update(enabled=True, provider="MOCK")
        self.assert_invalid("sms.provider")

    def test_memory_requires_single_worker_and_instance(self):
        for field in ("GUNICORN_WORKERS", "APP_REPLICAS"):
            with self.subTest(field=field):
                self.assert_invalid("cache.backend", {field: "2"})

    def test_directory_read_replicas_require_tls_and_unique_hosts(self):
        self.data["ldap"]["read_hosts"] = ["backup.directory.invalid", "[2001:db8::1]"]
        self.assertTrue(self.runtime({"APP_ENV": "dev"}))
        with patch.dict(self.data["ldap"], {"use_ssl": False}):
            self.assert_invalid("ldap.read_hosts", {"APP_ENV": "dev"})
        for invalid in ("DIRECTORY.INVALID.", "host.invalid:636", "host..invalid", "fe80::1%eth0"):
            with self.subTest(invalid=invalid), patch.dict(self.data["ldap"], {"read_hosts": [invalid]}):
                self.assert_invalid("ldap.read_hosts", {"APP_ENV": "dev"})

    def test_control_database_and_approval_configuration_are_explicit(self):
        self.data["approvals"] = {"enabled": True, "operations": ["unlock"], "ttl_seconds": 120}
        self.assert_invalid("approvals.enabled")
        self.data["control"] = {"enabled": True, "database": {
            "engine": "postgresql", "name": "platform", "user": "platform", "host": "/tmp/pg-socket",
            "sslmode": "verify-full", "port": 5433,
        }}
        runtime = self.runtime()
        self.assertTrue(runtime["CONTROL_ENABLED"])
        self.assertTrue(runtime["APPROVALS_ENABLED"])
        self.assertEqual(runtime["APPROVAL_OPERATIONS"], ["unlock"])
        self.assertEqual(runtime["APPROVAL_TTL_SECONDS"], 120)
        self.assertIsNone(runtime["APPROVAL_REALMS"])
        db = runtime["DATABASES"]["default"]
        self.assertEqual(db["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(db["HOST"], "/tmp/pg-socket")
        self.assertEqual(db["PORT"], 5433)
        self.assertEqual(db["OPTIONS"], {"connect_timeout": 5, "sslmode": "verify-full"})

    def test_managed_config_uses_yaml_unless_the_deployment_overrides_it(self):
        control = self.data["control"]
        self.assertIs(control["managed_config"], False)
        self.assertIs(control["file_config"], True)
        del control["file_config"]
        control["managed_config"] = True
        self.assertFalse(self.runtime()["SSPP_MANAGED_CONFIG"])
        self.assert_invalid("SSPP_MANAGED_CONFIG", {"SSPP_MANAGED_CONFIG": "1"})
        control.update(enabled=True, database={"engine": "sqlite", "name": "file-for-runtime-test.sqlite3"})
        self.assertTrue(self.runtime()["SSPP_MANAGED_CONFIG"])
        self.assertTrue(self.runtime({"SSPP_MANAGED_CONFIG": ""})["SSPP_MANAGED_CONFIG"])
        self.assertFalse(self.runtime({"SSPP_MANAGED_CONFIG": "0"})["SSPP_MANAGED_CONFIG"])
        control["managed_config"] = False
        self.assertFalse(self.runtime()["SSPP_MANAGED_CONFIG"])
        self.assertTrue(self.runtime({"SSPP_MANAGED_CONFIG": "1"})["SSPP_MANAGED_CONFIG"])
        del control["managed_config"]
        self.assertFalse(self.runtime()["SSPP_MANAGED_CONFIG"])
        self.assert_invalid("SSPP_MANAGED_CONFIG", {"SSPP_MANAGED_CONFIG": "unsupported"})
        control["managed_config"] = "true"
        self.assert_invalid("control.managed_config")

    def test_explicit_approval_realms_must_be_a_nonempty_unique_list_of_configured_names(self):
        self.data["approvals"]["realms"] = ["default"]
        self.assertEqual(self.runtime()["APPROVAL_REALMS"], ("default",))
        for invalid in ([], ["unknown"], ["default", "default"], [1], "default", None):
            with self.subTest(invalid=invalid):
                self.data["approvals"]["realms"] = invalid
                self.assert_invalid("approvals.realms")

    def test_control_sqlite_rejects_multiple_application_instances(self):
        self.data["cache"]["backend"] = "redis"
        self.data["cache"]["redis"]["url"] = "redis://cache.example.invalid:6379/2"
        self.data["control"] = {"enabled": True, "database": {"engine": "sqlite", "name": "platform.sqlite3"}}
        self.assert_invalid("control.database.engine", {"APP_REPLICAS": "2"})
        self.assertEqual(self.runtime()["DATABASES"]["default"]["ENGINE"], "django.db.backends.sqlite3")

    def test_expiry_policy_and_schedule_are_validated_during_startup(self):
        expiry = self.data["notifications"]["expiry"]
        for key, value in (("expired_days", [-1]), ("strategy", "random"), ("channel_priority", ["sms", "sms"])):
            with self.subTest(key=key), patch.dict(expiry, {key: value}):
                self.assert_invalid(f"notifications.expiry.{key}")
        for key, value in (("time", "25:00"), ("timezone", "Invalid/Zone"), ("realms", ["missing"])):
            with self.subTest(key=key), patch.dict(expiry["schedule"], {key: value}):
                self.assert_invalid(f"notifications.expiry.schedule.{key}")

        expiry["schedule"].update(enabled=True, realms=["default"])
        self.assert_invalid("notifications.expiry.schedule.enabled")
        self.data["cache"]["backend"] = "redis"
        self.data["cache"]["redis"]["url"] = "redis://cache.example.invalid:6379/1"
        self.assertEqual(self.runtime()["PASSWORD_EXPIRY_REMINDER_DAYS"], [7, 3, 1])

    def test_expiry_startup_without_office_notification_plugins(self):
        notifications = self.data["notifications"]
        expiry = notifications["expiry"]
        self.data["cache"].update(backend="redis")
        self.data["cache"]["redis"]["url"] = "redis://cache.example.invalid:6379/1"
        expiry["schedule"]["realms"] = ["default"]
        with patch("apps.password_manager.office_notifications.office_message_adapters", return_value={}):
            self.assertFalse(self.runtime()["PASSWORD_EXPIRY_REMINDERS_ENABLED"])
            expiry["channel_priority"] = ["email", "sms", "wework", "ding", "feishu"]
            self.assertFalse(self.runtime()["PASSWORD_EXPIRY_REMINDERS_ENABLED"])
            office_expiry = notifications.setdefault("office", {}).setdefault("expiry", {})
            for switch in (expiry, expiry["sms"], office_expiry, expiry["schedule"]):
                with patch.dict(switch, enabled=True):
                    self.assert_invalid("notifications.expiry.channel_priority")
            expiry["channel_priority"] = ["sms", "email"]
            expiry["enabled"] = True
            self.assertTrue(self.runtime()["PASSWORD_EXPIRY_REMINDERS_ENABLED"])

    def test_expiry_sms_requires_unique_templates_and_directory_contact_at_startup(self):
        expiry = self.data["notifications"]["expiry"]
        sms = expiry["sms"]
        sms["enabled"] = True
        field = "notifications.expiry.sms"
        self.assert_invalid(f"{field}.mobile_attribute")
        sms.update(mobile_attribute="customMobile", upcoming_template_id="fixture-expiry")
        self.assert_invalid("sms.provider")
        self.data["sms"]["provider"] = "aliyun"
        self.data["sms"]["aliyun"].update(
            access_key_id="sample", access_key_secret="fake-secret", sign_name="fixture", template_code="fixture-otp",
        )
        self.assertTrue(self.runtime())
        with patch.dict(sms, upcoming_template_id="fixture-otp"):
            self.assert_invalid(f"{field}.upcoming_template_id")
        expiry["expired_days"] = [1]
        self.assert_invalid(f"{field}.expired_template_id")
        sms["expired_template_id"] = "fixture-expired"
        with patch.dict(sms, test_template_id="fixture-expiry"):
            self.assert_invalid(f"{field}.test_template_id")
        self.assertTrue(self.runtime())

    def test_office_links_need_control_and_an_independent_key(self):
        office = self.data["office_links"]
        office["enabled"] = True
        self.assert_invalid("office_links.enabled")
        self.data["control"].update(enabled=True, database={"engine": "sqlite", "name": "office-links-runtime.sqlite3"})
        self.assert_invalid("office_links.fernet_key")
        key = Fernet.generate_key().decode("ascii")
        office["fernet_key"] = key
        self.assertTrue(self.runtime())
        with patch.dict(self.data, mfa={"totp": {"fernet_key": key}}):
            self.assert_invalid("office_links.fernet_key")
        with patch.dict(self.data["recovery"], personal_contact_fernet_key=key):
            self.assert_invalid("office_links.fernet_key")

    def test_explicit_feishu_tenant_and_security_notice_flag_are_validated(self):
        feishu = self.data["oauth_providers"]["feishu"]
        with patch.dict(feishu, tenant_key="http://external.example.invalid/"):
            self.assert_invalid("oauth_providers.feishu.tenant_key")
        with patch.dict(feishu, tenant_key="tenant_1.example"), patch.dict(
            self.data["notifications"]["security"], enabled="true",
        ):
            self.assert_invalid("notifications.security.enabled")

    def test_dormant_office_plugins_validate_per_realm_options(self):
        providers = self.data['oauth_providers']
        with patch.dict(self.data['auth'], providers=[], directory_login=True):
            with patch.dict(providers['wework'], trust_userid_mapping='invalid'):
                self.assert_invalid('oauth_providers.wework.trust_userid_mapping')
            with patch.dict(providers['feishu'], tenant_key='invalid tenant'):
                self.assert_invalid('oauth_providers.feishu.tenant_key')

    def test_metrics_token_uses_environment_key_and_bearer_format(self):
        self.data["monitoring"]["metrics"]["enabled"] = True
        for invalid in ("too-short", "invalid token with whitespace" * 2, "令牌" * 16):
            with self.subTest(invalid=invalid):
                self.assert_invalid("monitoring.metrics.token", {"SSPP_METRICS_TOKEN": invalid})
        token = "offline_bearer-token-for-metrics-fixture"
        runtime = self.runtime({"SSPP_METRICS_TOKEN": token})
        self.assertTrue(runtime["METRICS_ENABLED"])
        self.assertEqual(runtime["METRICS_TOKEN"], token)

    def test_redis_allows_shared_workers_with_verified_tls(self):
        self.data["cache"].update(backend="redis", key_prefix="installation-a")
        self.data["cache"]["redis"]["url"] = "rediss://cache.example.invalid:6380/2"
        settings = self.runtime({"GUNICORN_WORKERS": "2", "APP_REPLICAS": "2"})
        cache = settings["CACHES"]["default"]
        self.assertEqual(cache["BACKEND"], "django.core.cache.backends.redis.RedisCache")
        self.assertEqual(cache["KEY_PREFIX"], "installation-a")
        self.assertTrue(cache["OPTIONS"]["ssl_check_hostname"])
        self.assertEqual(cache["OPTIONS"]["ssl_cert_reqs"], "required")
        self.data["cache"]["redis"]["url"] += "?ssl_cert_reqs=none"
        self.assert_invalid("cache.redis.url")

    def test_development_database_needs_a_path_and_production_rejects_it(self):
        self.data["cache"]["backend"] = "database"
        self.assert_invalid("cache.backend")
        self.assert_invalid("cache.database.path", {"APP_ENV": "dev"})
        self.data["cache"]["database"]["path"] = str(Path(self.folder) / "cache.sqlite3")
        settings = self.runtime({"APP_ENV": "dev"})
        self.assertEqual(settings["DATABASES"]["default"]["ENGINE"], "django.db.backends.sqlite3")
        self.assertEqual(settings["CACHES"]["default"]["BACKEND"], "django.core.cache.backends.db.DatabaseCache")

    def test_explicit_config_path_precedes_environment_default(self):
        self.assertEqual(config_path({"APP_CONFIG_FILE": str(self.config_file), "APP_ENV": "dev"}), self.config_file)
        self.assertEqual(config_path({"APP_ENV": "dev"}).name, "config.dev.yaml")

    def test_yaml_errors_dont_expose_configuration_content(self):
        self.config_file.write_text("ldap: [\n  login_password: private-fixture-value\n  =", encoding="utf-8")
        config = ConfigManager()
        with self.assertRaises(ConfigurationError) as failure:
            config.load_config(self.config_file, {})
        self.assertEqual(failure.exception.field, "configuration.yaml")
        self.assertNotIn("private-fixture-value", str(failure.exception))


class LDAPStartupTests(SimpleTestCase):
    @override_settings(LDAP_STARTUP_CHECK_MODE="strict")
    def test_wsgi_refuses_invalid_account_without_run_main(self):
        adapter = Mock()
        with patch.dict(os.environ), patch.object(LDAPFactory, "create_adapter", return_value=adapter):
            os.environ.pop("RUN_MAIN", None)
            with patch.object(LDAPSecurityValidator, "validate_service_account", return_value=(False, "details")):
                with self.assertRaisesMessage(ImproperlyConfigured, "LDAP 服务账号权限验证失败"):
                    runpy.run_path(str(Path(BASE_DIR) / "config" / "wsgi.py"))
        adapter.disconnect.assert_called_once_with()

    @override_settings(LDAP_STARTUP_CHECK_MODE="strict")
    def test_strict_mode_refuses_directory_connection_failure(self):
        with patch.object(LDAPFactory, "create_adapter", side_effect=OSError):
            with self.assertRaises(ImproperlyConfigured):
                validate_ldap_startup()

    @override_settings(LDAP_STARTUP_CHECK_MODE="warning")
    def test_warning_mode_allows_dev_startup_and_releases_connection(self):
        adapter = Mock()
        with patch.object(LDAPFactory, "create_adapter", return_value=adapter):
            with patch.object(LDAPSecurityValidator, "validate_service_account", return_value=(False, "details")):
                validate_ldap_startup()
        adapter.disconnect.assert_called_once_with()
