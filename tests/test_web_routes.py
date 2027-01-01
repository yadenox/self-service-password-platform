from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.test import Client, RequestFactory, SimpleTestCase
from django.urls import Resolver404, resolve, reverse

from apps.password_manager import views
from apps.password_manager.navigation import employee_navigation
from apps.password_manager.response_handler import SessionManager
from utils.auth_routes import auth_entry_route
from utils.config import get_config
from utils.config.realms import REALM_SESSION_KEY, use_realm
from utils.oauth import OAuthFactory
from utils.oauth.providers.oidc_provider import OIDCProvider


class WebRouteTests(SimpleTestCase):
    def setUp(self):
        config = get_config()
        self.config = deepcopy(config.to_dict())
        self.enterContext(patch.object(config, "_config", self.config))

    def pure_web(self):
        self.config["auth"].update(provider="", providers=[], directory_login=True)
        self.config["oauth_providers"] = {}

    def test_employee_route_names_and_legacy_password_entry(self):
        for name, path in {
            "index": "/", "changePassword": "/changePassword", "login": "/login",
            "logout": "/logout", "security": "/security", "history": "/history", "help_page": "/help",
            "auth": "/auth", "resetPassword": "/resetPassword", "unlockAccount": "/unlockAccount",
            "forgot_password": "/forgotPassword", "recover": "/recover", "verify": "/verify",
            "passkeys": "/security/passkeys/", "passkey_register_begin": "/api/passkeys/register/begin",
            "personal_recovery_contacts": "/security/contacts",
            "factor_email_send": "/api/factors/email/send",
        }.items():
            with self.subTest(name=name):
                self.assertEqual(reverse(name), path)
                self.assertEqual(resolve(path).url_name, name)
        self.assertIs(resolve("/").func, views.home)
        self.assertIs(resolve("/changePassword").func, views.index)
        self.assertEqual(resolve("/changePassword").kwargs, {"manual": True})

    def test_oauth_aliases_use_fixed_providers_and_reject_query_overrides(self):
        with patch.object(views, "_oauth_provider") as select_provider:
            for provider in ("wework", "ding", "feishu", "oidc"):
                with self.subTest(provider=provider):
                    path = reverse(f"auth_{provider}")
                    self.assertEqual(path, f"/auth/{provider}")
                    route = resolve(path)
                    self.assertIs(route.func, views.auth)
                    self.assertEqual(route.kwargs, {"route_provider": provider})
                    request = RequestFactory().get(path)
                    request.resolver_match = route
                    self.assertEqual(employee_navigation(request, {'center': {'route': 'serviceCenter'}}), [])
                    response = self.client.get(path, {"provider": provider})
                    self.assertRedirects(
                        response, f"{reverse('messages')}?result=INVALID_STATE", fetch_redirect_response=False,
                    )
        select_provider.assert_not_called()
        with self.assertRaises(Resolver404):
            resolve("/auth/unconfigured")

    def test_alias_remains_reserved_without_a_bundled_adapter(self):
        self.config['auth'].update(provider='wework', providers=['wework'])
        path = reverse('auth_wework')
        invalid = f"{reverse('messages')}?result=INVALID_STATE"
        with patch.dict(OAuthFactory._providers), patch.object(views, '_start_oauth') as start:
            del OAuthFactory._providers['wework']
            self.assertEqual(reverse('auth_wework'), path)
            self.assertEqual(resolve(path).url_name, 'auth_wework')
            self.assertEqual(auth_entry_route('wework'), ('auth', {'provider': 'wework'}))
            self.assertRedirects(self.client.get(path), invalid, fetch_redirect_response=False)
        start.assert_not_called()

        adapter = OAuthFactory.provider_class('wework')
        with TemporaryDirectory() as root:
            substitute = replace(adapter.__plugin__, path=Path(root) / 'authentication' / 'wework')
            with patch.object(adapter, '__plugin__', substitute), patch.object(views, '_start_oauth') as start:
                self.assertEqual(auth_entry_route('wework'), ('auth', {'provider': 'wework'}))
                self.assertRedirects(self.client.get(path), invalid, fetch_redirect_response=False)
            start.assert_not_called()

    def test_alias_link_generation_does_not_require_an_enabled_realm(self):
        self.pure_web()
        self.assertEqual(auth_entry_route('oidc'), ('auth_oidc', {}))
        self.assertEqual(auth_entry_route('entra'), ('auth', {'provider': 'entra'}))

    def test_enabled_office_provider_works_without_oidc_on_both_routes(self):
        self.config["auth"].update(provider="wework", providers=["wework"])
        for name, query in (("auth", {"provider": "wework"}), ("auth_wework", {})):
            with self.subTest(name=name):
                response = self.client.get(reverse(name), {**query, "next": "serviceCenter"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["oauth_config"]["provider_type"], "wework")

    def test_oauth_alias_changes_realm_only_for_a_valid_request(self):
        issuer = "https://identity.example.invalid"
        self.config["realms"] = {
            "west": {
                "ldap": self.config["ldap"], "providers": ["wework"],
                "oauth_providers": self.config["oauth_providers"],
            },
            "east": {
                "ldap": self.config["ldap"],
                "providers": ["oidc"],
                "oauth_providers": {"oidc": {
                    "issuer": issuer, "client_id": "offline-app", "client_secret": "offline-secret",
                    "allowed_email_domains": ["example.invalid"],
                }},
            },
        }
        request = RequestFactory().get("/serviceCenter")
        request.session = self.client.session
        with use_realm("west"):
            SessionManager.bind_oauth_identity(request, "employee", "west-object", "west-member", {}, provider="wework")
        request.session.save()
        previous_key = request.session.session_key
        self.client.cookies[settings.SESSION_COOKIE_NAME] = previous_key
        path = reverse("auth_oidc")

        for route, values in (("auth_wework", {"realm": "east"}), ("auth_oidc", {"realm": "east", "provider": "oidc"})):
            with self.subTest(route=route):
                rejected = self.client.get(reverse(route), values)
                self.assertRedirects(rejected, "/messages?result=INVALID_STATE", fetch_redirect_response=False)
                self.assertEqual(self.client.session[REALM_SESSION_KEY], "west")
                self.assertEqual(self.client.session.session_key, previous_key)
                self.assertTrue(self.client.get("/serviceCenter").context["authenticated"])

        discovery = {
            "issuer": issuer, "authorization_endpoint": f"{issuer}/authorize", "token_endpoint": f"{issuer}/token",
            "jwks_uri": f"{issuer}/keys", "response_types_supported": ["code"],
            "id_token_signing_alg_values_supported": ["RS256"],
        }
        with patch.object(OIDCProvider, "_request_json", return_value=discovery) as request_json:
            response = self.client.get(path, {"realm": "east", "next": "serviceCenter"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["oauth_config"]["provider_type"], "oidc")
        request_json.assert_called_once_with("GET", f"{issuer}/.well-known/openid-configuration")
        session = self.client.session
        self.assertEqual(session[REALM_SESSION_KEY], "east")
        self.assertNotEqual(session.session_key, previous_key)
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, session)
        pending = session[SessionManager.OAUTH_STATE_SESSION_KEY]
        self.assertEqual((pending["realm"], pending["provider"], pending["destination"]), ("east", "oidc", "serviceCenter"))

    def test_pure_web_home_and_login_do_not_start_oauth(self):
        self.pure_web()
        with patch.object(views, "_oauth_provider") as select_provider:
            home = self.client.get(reverse("index"), HTTP_USER_AGENT="Mobile")
            self.assertTemplateUsed(home, "home.html")
            self.assertContains(home, f'href="{reverse("login")}"')
            self.assertFalse(home.context["has_external_providers"])
            self.assertContains(self.client.get(reverse("changePassword")), 'id="changePasswordForm"')
            self.assertContains(self.client.get(reverse("login")), 'autocomplete="current-password"')
            self.assertEqual(self.client.get(reverse("help_page")).status_code, 200)

            self.assertRedirects(
                self.client.get(reverse("auth")), f"{reverse('login')}?realm=default",
                fetch_redirect_response=False,
            )
            self.assertRedirects(
                self.client.get(reverse("auth_oidc")), f"{reverse('messages')}?result=INVALID_STATE",
                fetch_redirect_response=False,
            )
        select_provider.assert_not_called()

    def test_pure_web_can_open_recovery_pages_without_external_providers(self):
        self.pure_web()
        for name, query in (("forgot_password", {}), ("recover", {"operation": "unlock"}), ("verify", {})):
            with self.subTest(name=name):
                page = self.client.get(reverse(name), query)
                self.assertEqual(page.status_code, 200)
                self.assertTemplateUsed(page, "recovery.html")

    def test_directory_session_can_reach_personal_pages_and_posts_logout(self):
        self.pure_web()
        browser = Client(enforce_csrf_checks=True)
        login = reverse("login")
        self.assertEqual(browser.get(login).status_code, 200)
        token = browser.cookies[settings.CSRF_COOKIE_NAME].value
        with (
            patch("apps.password_manager.portal.LDAPFactory.create_adapter") as create_adapter,
            patch("apps.password_manager.portal._login_rate_limit", return_value=0),
        ):
            adapter = create_adapter.return_value.__enter__.return_value
            adapter.resolve_identity.return_value = {"username": "route-fixture", "stable_id": "fixture-stable-id"}
            adapter.authenticate.return_value = (True, "")
            result = browser.post(login, {"username": "route-fixture", "password": "fixture-password"},
                                  HTTP_X_CSRFTOKEN=token)
        self.assertRedirects(result, reverse("serviceCenter"), fetch_redirect_response=False)
        self.assertEqual(browser.session[SessionManager.OAUTH_AUTH_SESSION_KEY]["provider"], "directory")

        for name in ("security", "history"):
            with self.subTest(name=name):
                self.assertEqual(browser.get(reverse(name)).status_code, 200)
        logout = reverse("logout")
        self.assertEqual(browser.get(logout).status_code, 405)
        self.assertEqual(browser.post(logout).status_code, 403)
        token = browser.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertRedirects(
            browser.post(logout, HTTP_X_CSRFTOKEN=token), reverse("serviceCenter"), fetch_redirect_response=False,
        )
        self.assertNotIn(SessionManager.OAUTH_AUTH_SESSION_KEY, browser.session)
