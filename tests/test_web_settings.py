from base64 import urlsafe_b64encode
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.sessions.backends.cache import SessionStore
from django.http import JsonResponse
from django.test import Client, RequestFactory, SimpleTestCase, override_settings
from django.urls import path
from django.views.decorators.csrf import ensure_csrf_cookie
import yaml

from apps.password_manager.management.commands.doctor import DeploymentChecks
from tests.settings import data as offline_config
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_defaults import BASE_DIR
from utils.config.django_runtime import build_runtime_settings
from utils.config.realms import (
    REALM_SESSION_KEY, RealmMiddleware, current_realm, directory_login_enabled, enabled_providers, use_realm,
)
from utils.config.recovery import passkey_rp_id, recovery_policy


@ensure_csrf_cookie
def csrf_probe(request):
    return JsonResponse({"ok": True})


urlpatterns = [path("csrf-probe", csrf_probe)]


class WebRuntimeSettingsTests(SimpleTestCase):
    def setUp(self):
        self.data = deepcopy(offline_config)
        self.data["auth"].pop("provider", None)
        self.data["auth"]["providers"] = []
        self.data.pop("oauth_providers", None)
        self.data["oauth"]["home_url"] = "https://password.example.invalid"
        self.data["app"]["allowed_hosts"] = ["password.example.invalid"]
        self.data["ldap"]["security"].update(
            validate_permissions_on_startup=True, validation_mode="strict",
        )
        temp = self.enterContext(TemporaryDirectory())
        self.fixture = Path(temp) / "config.yaml"

    def config(self):
        self.fixture.write_text(yaml.safe_dump(self.data), encoding="utf-8")
        config = ConfigManager()
        config.load_config(self.fixture, {})
        config.validate()
        return config

    def runtime(self):
        return build_runtime_settings(self.config(), {})

    def assert_rejected(self, field):
        with self.assertRaises(ConfigurationError) as failure:
            self.runtime()
        self.assertEqual(failure.exception.field, field)

    def test_default_sample_enables_web_only_and_keeps_recovery_disabled(self):
        sample = yaml.safe_load((Path(BASE_DIR) / "conf/config.yaml.example").read_text(encoding="utf-8"))
        self.assertEqual(sample["auth"]["providers"], [])
        self.assertFalse(sample["auth"].get("provider"))
        self.assertEqual(sample["recovery"]["reset"], [])
        self.assertEqual(sample["recovery"]["unlock"], [])
        self.assertFalse(sample["recovery"]["allow_personal_contacts"])

    def test_production_and_offline_doctor_accept_no_external_provider(self):
        config = self.config()
        self.assertEqual(config.enabled_providers(), [])
        self.assertEqual(config.get("auth.provider", "wework"), "")
        self.assertTrue(config.directory_login_enabled())
        self.assertTrue(config.get("auth.directory_login"))
        self.assertEqual(self.runtime()["PUBLIC_ORIGIN"], "https://password.example.invalid")

        report = DeploymentChecks(Path(BASE_DIR), {"APP_CONFIG_FILE": str(self.fixture)}).run(
            online=False, tls_dir=None, realm=None,
        )
        self.assertTrue(report["ok"], report)
        self.assertTrue(any(row["id"] == "runtime" and row["status"] == "ok" for row in report["checks"]))

    def test_native_form_referrer_policy_keeps_https_csrf_checks_intact(self):
        runtime = self.runtime()
        del runtime["DATABASES"]
        runtime["ROOT_URLCONF"] = __name__
        origin = "https://password.example.invalid"
        client = Client(enforce_csrf_checks=True, HTTP_HOST="password.example.invalid")
        with override_settings(**runtime):
            page = client.get("/csrf-probe", secure=True)
            self.assertEqual(page.headers["Referrer-Policy"], "same-origin")
            form = {"csrfmiddlewaretoken": page.cookies["csrftoken"].value}
            accepted = client.post("/csrf-probe", form, secure=True, HTTP_REFERER=f"{origin}/csrf-probe")
            self.assertEqual(accepted.status_code, 200)
            denied = client.post("/csrf-probe", form, secure=True, HTTP_ORIGIN="null")
            self.assertEqual(denied.status_code, 403)

    def test_legacy_default_provider_keeps_directory_login_opt_in(self):
        self.data["auth"]["provider"] = "wework"
        self.data["oauth_providers"] = deepcopy(offline_config["oauth_providers"])
        for providers in ({}, {"providers": []}):
            with self.subTest(providers=providers):
                self.data["auth"] = {"provider": "wework", **providers}
                config = self.config()
                self.assertEqual(config.enabled_providers(), ["wework"])
                self.assertFalse(config.directory_login_enabled())
                self.assertTrue(self.runtime()["SESSION_COOKIE_SECURE"])

    def test_directory_login_is_independent_of_external_provider_in_each_realm(self):
        self.data["auth"]["providers"] = ["oidc"]
        self.data["realms"] = {
            "west": {"providers": [], "ldap": deepcopy(self.data["ldap"])},
            "east": {"directory_login": True, "ldap": deepcopy(self.data["ldap"]), "oauth_providers": {
                "oidc": {
                    "issuer": "https://issuer.example.invalid",
                    "client_id": "offline-client",
                    "client_secret": "offline-credential",
                    "allowed_email_domains": ["example.invalid"],
                },
            }},
        }
        config = self.config()
        with patch.object(get_config(), "_config", config.to_dict()):
            with use_realm("west"):
                self.assertEqual(enabled_providers(), [])
                self.assertTrue(directory_login_enabled())
            with use_realm("east"):
                self.assertEqual(enabled_providers(), ["oidc"])
                self.assertTrue(directory_login_enabled())
        self.assertTrue(self.runtime()["SESSION_COOKIE_SECURE"])

        with patch.dict(self.data["auth"], {"directory_login": False}):
            config = self.config()
            with use_realm("west", config=config):
                self.assertFalse(config.directory_login_enabled())
            with use_realm("east", config=config):
                self.assertTrue(config.directory_login_enabled())

    def test_internal_grant_types_are_never_external_provider_options(self):
        for provider in ("directory", "recovery"):
            with self.subTest(provider=provider):
                with patch.dict(self.data["auth"], {"providers": [provider]}):
                    self.assert_rejected("auth.providers")
                with patch.dict(self.data["auth"], {"provider": provider}):
                    self.assert_rejected("auth.provider")
        self.data["auth"]["directory_login"] = "true"
        self.assert_rejected("auth.directory_login")

    def test_recovery_groups_are_normalized_and_only_explicit_realm_recovers(self):
        self.data["recovery"]["reset"] = ["email", "totp"]
        self.data["realms"] = {
            "west": {
                "ldap": deepcopy(self.data["ldap"]),
                "recovery": {"reset": [["email", "sms"], ["passkey"]]},
            },
            "east": {"ldap": deepcopy(self.data["ldap"])},
        }
        config = self.config()
        with use_realm("west", config=config):
            self.assertEqual(recovery_policy("reset", config=config), (("email", "sms"), ("passkey",)))
            self.assertEqual(recovery_policy("unlock", config=config), ())
        with use_realm("east", config=config):
            self.assertEqual(recovery_policy("reset", config=config), (("email", "totp"),))

        self.data["recovery"]["reset"] = []
        for invalid in ("email", None, [[]], ["email", "email"], [["email"], ["email"]], [["directory"]]):
            with self.subTest(invalid=invalid):
                self.data["realms"]["west"]["recovery"]["reset"] = invalid
                self.assert_rejected("realms.west.recovery.reset")

    def test_recovery_uses_managed_contact_and_real_sms_without_requiring_old_factor_switches(self):
        self.data["recovery"]["reset"] = ["email"]
        self.assert_rejected("recovery.directory.email_attribute")
        self.data["recovery"]["directory"]["email_attribute"] = "mail"
        self.assertTrue(self.runtime()["SESSION_COOKIE_SECURE"])

        self.data["recovery"]["unlock"] = ["sms"]
        self.data["recovery"]["directory"]["sms_attribute"] = "mobile"
        self.assert_rejected("sms.provider")
        self.data["sms"]["provider"] = "huawei"
        self.assert_rejected("sms.huawei.app_key")
        self.data["sms"]["huawei"].update(
            app_key="offline-key", app_secret="offline-secret", sender="offline-channel", template_id="offline-template",
        )
        self.assertFalse(self.data["sms"]["enabled"])
        self.assertTrue(self.runtime()["SESSION_COOKIE_SECURE"])

    def test_durable_factors_and_personal_contact_require_control_database(self):
        for method in ("totp", "recovery_code", "passkey"):
            with self.subTest(method=method):
                self.data["recovery"]["reset"] = [method]
                self.assert_rejected("recovery.reset")
        self.data["recovery"].update(reset=[], allow_personal_contacts=True)
        self.assert_rejected("recovery.allow_personal_contacts")

    def test_totp_recovery_validates_key_without_enabling_existing_mfa_flow(self):
        self.data["control"].update(enabled=True, database={"engine": "sqlite", "name": "offline.sqlite3"})
        self.data["recovery"]["reset"] = ["totp"]
        self.assert_rejected("mfa.totp.fernet_key")

    def test_personal_contact_requires_a_separate_key_and_a_supported_directory(self):
        self.data["control"].update(enabled=True, database={"engine": "sqlite", "name": "offline.sqlite3"})
        key = urlsafe_b64encode(b"P" * 32).decode("ascii")
        self.data["mfa"] = {"totp": {"fernet_key": key}}
        self.data["recovery"].update(reset=["email"], allow_personal_contacts=True, personal_contact_fernet_key=key)
        self.assert_rejected("recovery.personal_contact_fernet_key")
        self.data["recovery"]["personal_contact_fernet_key"] = urlsafe_b64encode(b"R" * 32).decode("ascii")
        self.assertTrue(self.runtime()["CONTROL_ENABLED"])
        self.data["ldap"]["type"] = "openldap"
        self.assert_rejected("recovery.directory.email_attribute")

    def test_passkey_accepts_tls_hostname_and_development_localhost(self):
        self.assertEqual(passkey_rp_id("https://password.example.invalid:8443"), "password.example.invalid")
        self.assertEqual(passkey_rp_id("http://localhost:8000"), "localhost")
        for origin in ("https://192.0.2.1", "http://password.example.invalid"):
            with self.subTest(origin=origin), self.assertRaises(ConfigurationError):
                passkey_rp_id(origin)


class WebRealmMiddlewareTests(SimpleTestCase):
    def setUp(self):
        self.config = get_config()
        self.enterContext(patch.dict(self.config._config, {"realms": {
            "west": {"providers": ["wework"]},
            "east": {"providers": ["oidc"]},
        }}))
        self.middleware = RealmMiddleware(lambda request: JsonResponse({"realm": current_realm()}))

    @staticmethod
    def request(path, method, params):
        request = getattr(RequestFactory(), method)(path, params)
        request.session = SessionStore()
        request.session[REALM_SESSION_KEY] = "west"
        return request

    def test_login_and_recovery_entrypoints_select_domain_without_rebinding_session(self):
        for path in ("/login", "/forgotPassword", "/recover"):
            for method in ("get", "post"):
                with self.subTest(path=path, method=method):
                    request = self.request(path, method, {"realm": "east"})
                    self.assertJSONEqual(self.middleware(request).content, {"realm": "east"})
                    self.assertEqual(request.session[REALM_SESSION_KEY], "west")

    def test_verification_and_security_keep_the_server_bound_domain(self):
        for path in ("/verify", "/security", "/api/auth/status", "/resetPassword"):
            for method in ("get", "post"):
                with self.subTest(path=path, method=method):
                    request = self.request(path, method, {"realm": "east"})
                    self.assertJSONEqual(self.middleware(request).content, {"realm": "west"})
                    self.assertEqual(request.session[REALM_SESSION_KEY], "west")

    def test_oauth_alias_selects_request_domain_without_rebinding_session(self):
        for path, query in (
            ("/auth/wework", {"realm": "east"}),
            ("/auth/oidc", {"realm": "east", "provider": "oidc"}),
            ("/auth/oidc", {"realm": "east"}),
        ):
            with self.subTest(path=path, query=query):
                request = self.request(path, "get", query)
                request.session.create()
                session_key = request.session.session_key
                self.assertJSONEqual(self.middleware(request).content, {"realm": "east"})
                self.assertEqual(request.session[REALM_SESSION_KEY], "west")
                self.assertEqual(request.session.session_key, session_key)

    def test_unknown_entrypoint_realm_is_rejected_without_silent_fallback(self):
        request = self.request("/login", "post", {"realm": "missing"})
        response = self.middleware(request)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(request.session[REALM_SESSION_KEY], "west")
