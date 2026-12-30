from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.sessions.backends.cache import SessionStore
from django.core.exceptions import ImproperlyConfigured
from django.http import JsonResponse
from django.test import RequestFactory, SimpleTestCase, override_settings
import yaml

from apps.password_manager.apps import validate_ldap_startup
from apps.password_manager.response_handler import SessionManager
from tests.settings import data as offline_config
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.realms import (
    REALM_SESSION_KEY, RealmMiddleware, current_realm, enabled_providers, realm_label, realm_names, use_realm,
)
from utils.ldap.factory import LDAPFactory
from utils.ldap.security_validator import LDAPSecurityValidator


class RealmTests(SimpleTestCase):
    def setUp(self):
        self.data = deepcopy(offline_config)
        self.data["oauth"]["home_url"] = "https://password.example.invalid"
        self.data["app"]["allowed_hosts"] = ["password.example.invalid"]
        self.data["auth"]["providers"] = ["wework", "feishu"]
        self.data["realms"] = {
            "west": {
                "label": "西区",
                "providers": ["feishu"],
                "ldap": self.directory_config("west"),
                "oauth_providers": {"feishu": {"app_id": "west-app", "app_secret": "west-credential"}},
            },
            "east": {
                "label": "东区",
                "providers": ["wework"],
                "ldap": self.directory_config("east"),
                "oauth_providers": {"wework": {
                    "corp_id": "east-corp", "agent_id": 1001, "agent_secret": "east-credential",
                }},
                "oauth": {"user_identifier_mapping": {"wework": {"primary": "userid"}}},
            },
        }
        directory = self.enterContext(TemporaryDirectory())
        self.config_file = Path(directory) / "config.yaml"

    def directory_config(self, name):
        config = deepcopy(self.data["ldap"])
        config["host"] = f"{name}.directory.invalid"
        config["security"].update(validate_permissions_on_startup=True, validation_mode="strict")
        return config

    def load(self):
        config = ConfigManager()
        self.config_file.write_text(yaml.safe_dump(self.data, sort_keys=False), encoding="utf-8")
        config.load_config(self.config_file, {})
        config.validate()
        return config

    def install(self):
        config = self.load()
        global_config = get_config()
        self.enterContext(patch.object(global_config, "_config", config.to_dict()))
        return global_config

    def test_legacy_configuration_uses_default(self):
        del self.data["realms"]
        del self.data["auth"]["providers"]
        config = self.install()
        self.assertEqual(realm_names(), ["default"])
        self.assertEqual(current_realm(), "default")
        self.assertEqual(enabled_providers(), ["wework"])
        self.assertEqual(config.get("oauth_providers.wework.agent_id"), "offline-agent")

    def test_config_reference_follows_nested_context_and_recovers_after_error(self):
        config = self.install()
        self.assertEqual(realm_names(), ["west", "east"])
        self.assertEqual(current_realm(), "west")
        self.assertEqual(realm_label("east"), "东区")
        self.assertEqual(config.get("auth.provider"), "feishu")
        self.assertIsNone(config.get("oauth_providers.wework.agent_secret"))
        with use_realm("east"):
            self.assertEqual(current_realm(), "east")
            self.assertEqual(config.get_dict("ldap")["host"], "east.directory.invalid")
            self.assertEqual(config.get("auth.provider"), "wework")
            self.assertEqual(config.get("oauth.user_identifier_mapping.wework.primary"), "userid")
            self.assertEqual(config.get_dict("oauth")["user_identifier_mapping"], {"wework": {"primary": "userid"}})
            with self.assertRaises(RuntimeError), use_realm("west"):
                self.assertEqual(enabled_providers(), ["feishu"])
                raise RuntimeError("test")
            self.assertEqual(current_realm(), "east")
        self.assertEqual(config.get("ldap.host"), "west.directory.invalid")

    def test_parallel_contexts_use_only_their_own_credentials(self):
        config = self.install()
        barrier = Barrier(2)

        def read_host(name):
            with use_realm(name):
                barrier.wait(timeout=5)
                return config.get("ldap.host")

        with ThreadPoolExecutor(max_workers=2) as workers:
            west = workers.submit(read_host, "west")
            east = workers.submit(read_host, "east")
            self.assertEqual(west.result(timeout=5), "west.directory.invalid")
            self.assertEqual(east.result(timeout=5), "east.directory.invalid")

    def test_production_validates_all_realm_credentials_without_global_fallback(self):
        settings = build_runtime_settings(self.load(), {})
        self.assertEqual(settings["LDAP_STARTUP_CHECK_MODES"], {"west": "strict", "east": "strict"})
        del self.data["realms"]["east"]["oauth_providers"]["wework"]["agent_secret"]
        with self.assertRaises(ConfigurationError) as failure:
            build_runtime_settings(self.load(), {})
        self.assertEqual(failure.exception.field, "realms.east.oauth_providers.wework.agent_secret")

    def test_ldap_settings_are_not_inherited_from_top_level(self):
        del self.data["realms"]["east"]["ldap"]["host"]
        with self.assertRaises(ConfigurationError) as failure:
            self.load()
        self.assertEqual(failure.exception.field, "realms.east.ldap.host")

    def test_runtime_rejects_unsupported_ldap_authentication_in_non_default_realm(self):
        ldap = self.data["realms"]["east"]["ldap"]
        for ldap_type, unsupported in (("ad", "sasl"), ("openldap", "NTLM")):
            with self.subTest(ldap_type=ldap_type):
                ldap["type"] = ldap_type
                ldap[ldap_type]["authentication"] = unsupported
                with self.assertRaises(ConfigurationError) as failure:
                    build_runtime_settings(self.load(), {})
                self.assertEqual(failure.exception.field, f"realms.east.ldap.{ldap_type}.authentication")

    def test_oidc_provider_configuration_is_validated_inside_each_realm(self):
        east = self.data["realms"]["east"]
        east["providers"] = ["oidc"]
        east["oauth_providers"]["oidc"] = {
            "issuer": "https://identity.example.invalid/tenant",
            "client_id": "east-client",
            "client_secret": "east-oidc-secret",
            "allowed_email_domains": ["east.example.invalid"],
        }
        self.assertTrue(build_runtime_settings(self.load(), {})["LDAP_STARTUP_CHECK_MODES"])
        east["oauth_providers"]["oidc"]["issuer"] = "http://identity.example.invalid/tenant"
        with self.assertRaises(ConfigurationError) as failure:
            build_runtime_settings(self.load(), {})
        self.assertEqual(failure.exception.field, "realms.east.oauth_providers.oidc.issuer")

    def test_invalid_realms_never_fall_back_to_legacy_default(self):
        for realms_value in ({}, {"invalid.name": {}}, {"valid": []}):
            with self.subTest(realms=realms_value):
                self.data["realms"] = realms_value
                with self.assertRaises(ConfigurationError):
                    self.load()

    def test_strict_startup_checks_each_realm_and_closes_each_connection(self):
        self.install()
        adapters = [Mock(), Mock()]
        validator_realms = []

        def verify(_validator):
            validator_realms.append(current_realm())
            return current_realm() != "west", "fixture details"

        with (
            override_settings(LDAP_STARTUP_CHECK_MODES={"west": "strict", "east": "strict"}),
            patch.object(LDAPFactory, "create_adapter", side_effect=adapters),
            patch.object(LDAPSecurityValidator, "validate_service_account", autospec=True, side_effect=verify),
            self.assertRaises(ImproperlyConfigured),
        ):
            validate_ldap_startup()
        self.assertEqual(validator_realms, ["west", "east"])
        for adapter in adapters:
            adapter.disconnect.assert_called_once_with()

    def request(self, path, *, method="get", values=None, realm="west"):
        request = getattr(RequestFactory(), method)(path, values or {})
        request.session = SessionStore()
        if realm is not None:
            request.session[REALM_SESSION_KEY] = realm
        middleware = RealmMiddleware(lambda _: JsonResponse({"realm": current_realm()}))
        return request, middleware

    def test_direct_change_uses_explicit_realm_without_rebinding_session(self):
        self.install()
        request, middleware = self.request("/api/password/change", method="post", values={"realm": "east"})
        self.assertJSONEqual(middleware(request).content, {"realm": "east"})
        self.assertEqual(request.session[REALM_SESSION_KEY], "west")

    def test_cross_realm_auth_preserves_previous_session_until_authorization_starts(self):
        self.data["realms"]["east"]["ldap"].update(
            type="openldap", openldap={"account_status": {"lock_detection": []}},
        )
        self.install()
        request, _ = self.request("/auth", values={"realm": "east"})
        with use_realm("west"):
            SessionManager.bind_oauth_identity(
                request, "employee", "west-object", "fixture-member", {}, provider="feishu",
            )
        request.session.save()
        previous_key = request.session.session_key
        self.client.cookies[settings.SESSION_COOKIE_NAME] = previous_key

        for provider, destination, result in (
            ("feishu", "serviceCenter", "INVALID_STATE"),
            ("wework", "unlockAccount", "DIRECTORY_OPERATION_UNSUPPORTED"),
        ):
            with self.subTest(result=result):
                response = self.client.get("/auth", {"realm": "east", "provider": provider, "next": destination})
                self.assertRedirects(response, f"/messages?result={result}", fetch_redirect_response=False)
                self.assertEqual(self.client.session.session_key, previous_key)
                self.assertEqual(self.client.session[REALM_SESSION_KEY], "west")
                self.assertTrue(self.client.get("/serviceCenter").context["authenticated"])

        response = self.client.get("/auth", {"realm": "east", "provider": "wework", "next": "serviceCenter"})
        self.assertEqual(response.status_code, 200)
        session = self.client.session
        self.assertEqual(session[REALM_SESSION_KEY], "east")
        self.assertNotEqual(session.session_key, previous_key)
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, session)
        self.assertEqual(session[SessionManager.OAUTH_STATE_SESSION_KEY]["realm"], "east")

    def test_home_authorization_intent_is_independent_of_configured_callback(self):
        self.data["realms"]["east"]["ldap"].update(
            type="openldap", openldap={"account_status": {"lock_detection": []}},
        )
        self.data["app"]["landing_page"] = "auth"
        self.data["app"]["auto_redirect_in_office_clients"] = False
        self.data["oauth"]["redirect_url_prefix"] = "/unlockAccount"
        self.install()

        home = self.client.get("/", {"realm": "east"}, follow=True, HTTP_USER_AGENT="wxwork/5.0")
        self.assertEqual(home.redirect_chain, [("/auth?next=serviceCenter&realm=east", 302)])
        self.assertEqual(home.status_code, 200)
        self.assertIn("/unlockAccount?entry=east.wework", home.context["oauth_config"]["redirect_url"])
        self.assertEqual(self.client.session[SessionManager.OAUTH_STATE_SESSION_KEY]["destination"], "serviceCenter")

        # Existing bare links still select the operation associated with the configured callback.
        legacy = self.client.get("/auth", {"realm": "east", "provider": "wework"}, follow=True)
        self.assertEqual(legacy.redirect_chain, [("/messages?result=DIRECTORY_OPERATION_UNSUPPORTED", 302)])
        self.assertContains(legacy, 'href="/serviceCenter"')
        legacy_supported = self.client.get("/auth", {"realm": "west", "provider": "feishu"})
        self.assertEqual(legacy_supported.status_code, 200)
        self.assertEqual(self.client.session[SessionManager.OAUTH_STATE_SESSION_KEY]["destination"], "unlockAccount")

    def test_unlock_recovery_redirect_preserves_the_non_default_realm_without_oauth(self):
        self.data["realms"]["east"].update(providers=[], recovery={"unlock": ["totp"]})
        self.install()
        response = self.client.get("/auth", {"realm": "east", "next": "unlockAccount"}, follow=True)
        self.assertEqual(response.redirect_chain, [("/recover?operation=unlock&realm=east", 302)])
        self.assertEqual(response.context["realm"], "east")
        self.assertTrue(response.context["groups"])

    def test_unlock_entry_offers_other_realms_when_the_default_does_not_support_it(self):
        realms = self.data["realms"]
        realms["east"]["ldap"].update(type="openldap", openldap={"account_status": {"lock_detection": []}})
        self.data["realms"] = {"east": realms["east"], "west": realms["west"]}
        self.install()
        with patch.object(SessionManager, "begin_oauth") as begin:
            response = self.client.get("/auth", {"next": "unlockAccount"}, HTTP_USER_AGENT="Lark/7.0")
            self.assertEqual(response.status_code, 200)
            self.assertEqual([option["name"] for option in response.context["auth_options"]], ["west"])
            response = self.client.get("/auth", {"realm": "east", "next": "unlockAccount"})
            self.assertRedirects(
                response, "/messages?result=DIRECTORY_OPERATION_UNSUPPORTED", fetch_redirect_response=False,
            )
            begin.assert_not_called()

    def test_callback_and_other_write_paths_cannot_override_realm(self):
        self.install()
        for path, method, values in (
            ("/resetPassword", "get", {"realm": "east", "state": "fixture-state"}),
            ("/auth", "get", {"realm": "east", "state": "fixture-state"}),
            ("/api/password/reset", "post", {"realm": "east"}),
        ):
            with self.subTest(path=path):
                request, middleware = self.request(path, method=method, values=values)
                self.assertJSONEqual(middleware(request).content, {"realm": "west"})
                self.assertEqual(request.session[REALM_SESSION_KEY], "west")

    def test_unknown_explicit_realm_cannot_fall_back_to_session_realm(self):
        self.install()
        request, middleware = self.request("/changePassword", values={"realm": "not-configured"})
        self.assertEqual(middleware(request).status_code, 400)
        self.assertEqual(request.session[REALM_SESSION_KEY], "west")
