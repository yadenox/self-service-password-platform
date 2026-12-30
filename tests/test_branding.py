from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.cache import SessionStore
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, override_settings

from apps.password_manager.branding import branding, employee_account_preferences, employee_display_context
from apps.password_manager.navigation import employee_realm_label
from apps.password_manager.response_handler import SessionManager
from utils.config.config_manager import ConfigManager
from utils.config.realms import use_realm


class BrandingTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.config = ConfigManager()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config_path = Path(folder.name) / "branding.yaml"
        override = patch("apps.password_manager.branding.get_config", return_value=self.config)
        override.start()
        self.addCleanup(override.stop)

    def load(self, **data):
        self.config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
        self.config.load_config(self.config_path, {})

    def test_defaults_and_site_branding(self):
        self.load(app={"title": "员工密码服务"})
        defaults = branding(self.factory.get("/"))
        self.assertEqual(defaults["brand"]["name"], "员工密码服务")
        self.assertEqual(defaults["brand"]["theme"], {
            "primary_color": "#2563eb", "background_color": "#f8f9fa", "border_radius": "8px",
        })

        self.load(branding={
            "name": "北辰密码服务",
            "logo": "img/company.png",
            "favicon": "/static/img/company.ico",
            "organization": "北辰组织",
            "theme": {"primary_color": "#FDB", "background_color": "#eef4ff", "border_radius": 8},
            "support": {"name": "支持台", "email": "support+ops@example.test", "phone": "+86 010-12345678"},
            "footer": {"copyright": "© 北辰组织"},
        })
        context = branding(self.factory.get("/"))
        brand = context["brand"]
        self.assertEqual(brand["logo"], "/static/img/company.png")
        self.assertEqual(brand["favicon"], "/static/img/company.ico")
        self.assertEqual(brand["support"]["email"], "support+ops@example.test")
        self.assertEqual(brand["support"]["phone"], "+86 010-12345678")
        self.assertEqual(brand["footer"]["copyright"], "© 北辰组织")
        self.assertIn("--brand-primary:#fdb", context["brand_css"])
        self.assertIn("--brand-on-primary:#000", context["brand_css"])
        self.assertIn("--brand-radius:8px", context["brand_css"])

    def test_directory_and_platform_overrides_follow_selected_context(self):
        self.load(
            auth={"providers": ["wework", "feishu"]},
            branding={
                "name": "全局品牌", "theme": {"primary_color": "#226699"},
                "platforms": {"feishu": {"primary_color": "#173579", "border_radius": "9px"}},
            },
            realms={
                "east": {"branding": {
                    "name": "东区服务", "theme": {"primary_color": "#205070"},
                    "platforms": {"feishu": {"primary_color": "#343499", "background_color": "#ffeeff"}},
                }},
                "west": {"branding": {"name": "西区服务"}},
            },
        )
        with use_realm("east", config=self.config):
            selected = branding(self.factory.get("/auth", {"realm": "east", "provider": "feishu"}))["brand"]
            self.assertEqual(selected["name"], "东区服务")
            self.assertEqual(selected["theme"], {
                "primary_color": "#343499", "background_color": "#ffeeff", "border_radius": "9px",
            })
            unsupported = branding(self.factory.get("/auth", {"realm": "east", "provider": "oidc"}))["brand"]
            self.assertEqual(unsupported["theme"]["primary_color"], "#205070")

        request = self.factory.get("/console/")
        request.console_realm = "east"
        console = branding(request)["brand"]
        self.assertEqual(console["name"], "东区服务")
        self.assertEqual(console["theme"]["primary_color"], "#205070")

        request = self.factory.get("/resetPassword")
        request.session = {}
        with (
            use_realm("east", config=self.config),
            patch.object(SessionManager, "get_authorization", return_value={"provider": "feishu", "realm": "east"}),
        ):
            self.assertEqual(branding(request)["brand"]["theme"]["primary_color"], "#343499")
        with use_realm("west", config=self.config), patch.object(SessionManager, "get_authorization", return_value=None):
            self.assertEqual(branding(request)["brand"]["theme"]["primary_color"], "#226699")

    def test_employee_title_modes_and_public_context(self):
        request = self.factory.get("/serviceCenter")
        request.session = {}
        grant = {"provider": "directory", "username": "employee", "realm": "default"}
        for mode, signed_in, anonymous in (
            ("auto", "北辰 · 账号服务", "北辰 · 账号服务"),
            ("service", "账号服务", "账号服务"),
            ("domain", "sspplab.example.test · 账号服务", "账号服务"),
            ("organization", "北辰 · 账号服务", "北辰 · 账号服务"),
            ("custom", "账号服务", "账号服务"),
        ):
            with self.subTest(mode=mode):
                self.load(
                    app={"title": "旧站点标题 · SSPPLAB"},
                    branding={"title_mode": mode, "name": "账号服务", "organization": "北辰"},
                    ldap={"type": "ad", "domain": "sspplab.example.test"},
                )
                with patch.object(SessionManager, "get_authorization", return_value=grant):
                    self.assertEqual(branding(request)["brand"]["name"], signed_in)
                with patch.object(SessionManager, "get_authorization", return_value=None):
                    self.assertEqual(branding(request)["brand"]["name"], anonymous)

    def test_auto_title_uses_current_directory_organization_before_site_or_ad_domain(self):
        self.load(
            app={"title": "旧站点标题 · 内网"},
            branding={"title_mode": "auto", "organization": "全站公开组织"},
            realms={"default": {
                "branding": {"organization": "研发中心", "name": "账号服务"},
                "ldap": {"type": "ad", "domain": "SSPPLAB"},
            }},
        )
        public = branding(self.factory.get("/serviceCenter"))["brand"]
        self.assertEqual(public["name"], "全站公开组织 · 账号自助服务")
        self.assertEqual(public["organization"], "全站公开组织")

        request = self.factory.get("/serviceCenter")
        request.session = {}
        grant = {"provider": "directory", "username": "employee", "realm": "default"}
        with patch.object(SessionManager, "get_authorization", return_value=grant):
            self.assertEqual(branding(request)["brand"]["name"], "研发中心 · 账号服务")
            self.load(branding={"title_mode": "auto"}, ldap={"type": "ad", "domain": "SSPPLAB"})
            self.assertEqual(branding(request)["brand"]["name"], "SSPPLAB · 账号自助服务")
            self.load(branding={"title_mode": "auto"}, ldap={"type": "openldap", "domain": "ignored"})
            self.assertEqual(branding(request)["brand"]["name"], "账号自助服务")

    def test_legacy_custom_title_is_preserved_without_exposing_implicit_realm_branding(self):
        self.load(app={"title": "密码自助服务"})
        self.assertEqual(branding(self.factory.get("/"))["brand"]["name"], "账号自助服务")
        self.load(app={"title": "员工账号中心"}, realms={"default": {"branding": {"name": "研发账号服务"}}})
        self.assertEqual(branding(self.factory.get("/"))["brand"]["name"], "员工账号中心")
        self.assertEqual(branding(self.factory.get("/auth", {"realm": "default"}))["brand"]["name"], "研发账号服务")
        self.load(app={"title": "员工账号中心"}, realms={"default": {"branding": {"title_mode": "auto"}}})
        self.assertEqual(branding(self.factory.get("/"))["brand"]["name"], "员工账号中心")

    def test_account_display_is_separate_from_grant_and_fqdn_is_not_a_short_login_domain(self):
        request = self.factory.get("/serviceCenter")
        grant = {"provider": "directory", "username": "employee", "realm": "default"}
        for format_name, domain, expected in (
            ("auto", "SSPPLAB", "employee"),
            ("username", "SSPPLAB", "employee"),
            ("domain_username", "SSPPLAB", "SSPPLAB\\employee"),
            ("domain_username", "sspplab.example.test", "employee"),
            ("upn", "SSPPLAB", "employee"),
        ):
            with self.subTest(format_name=format_name, domain=domain):
                self.load(
                    ldap={"type": "ad", "domain": domain},
                    branding={"account": {"username_format": format_name}},
                )
                view = employee_display_context(request, grant, config=self.config)
                self.assertEqual(view["account"], expected)
                self.assertEqual(view["organization"], "")
                self.assertEqual(grant["username"], "employee")

    def test_realm_labels_are_public_friendly_and_metadata_uses_scoped_settings(self):
        self.load(
            branding={"account": {"display_name": True, "domain_display": "auto", "show_login_method": True}},
            realms={
                "default": {
                    "label": "默认目录",
                    "ldap": {"type": "ad", "domain": "SSPPLAB"},
                    "branding": {"account": {"display_name": False, "show_login_method": False}},
                },
                "internal-key": {"label": ""},
                "field": {"label": "外勤团队"},
            },
        )
        self.assertEqual(employee_realm_label("default", config=self.config), "组织 1")
        self.assertEqual(employee_realm_label("internal-key", config=self.config), "组织 3")
        self.assertEqual(employee_realm_label("field", config=self.config), "外勤团队")
        request = self.factory.get("/serviceCenter")
        grant = {"provider": "directory", "username": "employee", "realm": "default"}
        with use_realm("default", config=self.config):
            preferences = employee_account_preferences(self.config)
            self.assertFalse(preferences["display_name"])
            view = employee_display_context(request, grant, config=self.config)
            self.assertEqual(view["organization"], "SSPPLAB")
            self.assertEqual(view["organization_label"], "所属域")
            self.assertFalse(view["show_display_name"])
            self.assertFalse(view["show_login_method"])
        with use_realm("field", config=self.config):
            self.assertEqual(employee_display_context(request, grant, config=self.config)["account"], "")

    def test_domain_display_can_show_single_domain_or_hide_configured_organization(self):
        request = self.factory.get("/serviceCenter")
        grant = {"provider": "directory", "username": "employee", "realm": "default"}
        for mode, expected in (("always", "北辰"), ("auto", ""), ("never", "")):
            with self.subTest(mode=mode):
                self.load(branding={"organization": "北辰", "account": {"domain_display": mode}})
                view = employee_display_context(request, grant, config=self.config)
                self.assertEqual(view["organization"], expected)
                self.assertEqual(view["organization_label"], "所属组织" if expected else "")
                self.assertEqual(employee_realm_label("default", config=self.config), "")

    def test_office_preferences_only_affect_authenticated_matching_client(self):
        office = self.factory.get("/serviceCenter", HTTP_USER_AGENT="Mozilla/5.0 wxwork/8.1.0")
        browser = self.factory.get("/serviceCenter", HTTP_USER_AGENT="Mozilla/5.0 Chrome/130.0")
        ambiguous = self.factory.get("/serviceCenter", HTTP_USER_AGENT="Mozilla/5.0 wxwork/8.1.0 Lark/7.1.0")
        grant = {"provider": "wework", "username": "employee", "realm": "default"}
        self.load()
        view = employee_display_context(office, grant, config=self.config)
        self.assertTrue(view["is_office"])
        self.assertFalse(view["show_switch_account"])
        self.assertTrue(view["show_logout"])

        self.load(branding={"office_client": {"show_switch_account": True, "show_logout": False}})
        view = employee_display_context(office, grant, config=self.config)
        self.assertTrue(view["show_switch_account"])
        self.assertFalse(view["show_logout"])
        for request, authorization in ((browser, grant), (ambiguous, grant), (office, {**grant, "provider": "oidc"})):
            view = employee_display_context(request, authorization, config=self.config)
            self.assertFalse(view["is_office"])
            self.assertTrue(view["show_switch_account"])
            self.assertTrue(view["show_logout"])
        self.assertFalse(employee_display_context(office, None, config=self.config)["is_office"])

    def test_employee_shell_uses_authorization_and_preserves_console_session(self):
        self.load()
        request = self.factory.get("/security/recovery-codes")
        request.session = {}
        with patch.object(SessionManager, "get_authorization", return_value={"provider": "wework"}) as auth:
            self.assertTrue(branding(request)["employee_authenticated"])
            auth.assert_called_once_with(request)
            console = self.factory.get("/console/")
            console.session = {}
            self.assertFalse(branding(console)["employee_authenticated"])
            self.assertEqual(auth.call_count, 1)
        with patch.object(SessionManager, "get_authorization", side_effect=RuntimeError):
            self.assertFalse(branding(request)["employee_authenticated"])

    def test_employee_template_shows_logout_for_a_valid_employee_session(self):
        self.load()
        request = self.factory.get("/security/recovery-codes")
        request.session = SessionStore()
        SessionManager.bind_oauth_identity(
            request, "fixture-user", "fixture-id", "fixture-identity", {}, provider="wework",
        )
        try:
            html = render_to_string("base.html", branding(request), request=request)
            self.assertIn('action="/logout"', html)
            self.assertNotIn("fixture-id", html)
        finally:
            SessionManager.clear_session(request)
        html = render_to_string("base.html", branding(request), request=request)
        self.assertNotIn('action="/logout"', html)

    def test_styles_and_assets_reject_unsafe_values_before_rendering(self):
        for asset in (
            "https://other.example/icon.png", "//other.example/icon.png", "data:image/png,ABC",
            "img/../other.png", "img/%2e%2e/other.png", "img/other.png?redirect=1", "img/other.svg",
            "img\\other.png", "img/avatar.png#x", "/outside/img.png",
        ):
            with self.subTest(asset=asset):
                self.load(branding={"logo": asset, "favicon": asset})
                brand = branding(self.factory.get("/"))["brand"]
                self.assertEqual(brand["logo"], "")
                self.assertEqual(brand["favicon"], "")

        payload = '<script>alert("brand")</script>'
        self.load(branding={
            "name": payload,
            "support": {"email": "help@example.test?bcc=outside@example.test", "phone": "javascript:alert(1)"},
            "theme": {"primary_color": "#fff;background:url(https://outside.example/x)", "border_radius": "1px;display:none"},
        })
        request = self.factory.get("/console/login/")
        request.user = AnonymousUser()
        context = branding(request)
        page = render_to_string("control/base.html", {**context, "request": request})
        self.assertIn("&lt;script&gt;alert(&quot;brand&quot;)&lt;/script&gt;", page)
        self.assertNotIn(payload, page)
        self.assertNotIn("outside.example", page)
        self.assertNotIn("display:none", page)
        self.assertNotIn("javascript:", page)
        self.assertIn("--brand-primary:#1559cc", page)
        self.assertIn("--brand-radius:14px", page)

    @override_settings(STATIC_URL="https://static.other.example/files/")
    def test_asset_storage_must_resolve_to_same_origin(self):
        self.load(branding={"logo": "img/brand.png"})
        self.assertEqual(branding(self.factory.get("/"))["brand"]["logo"], "")
