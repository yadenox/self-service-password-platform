"""Resolve presentation settings without exposing the application configuration."""

import re

from django.templatetags.static import static
from django.utils.translation import gettext, gettext_noop

from apps.password_manager.oauth_entry import OFFICE_PROVIDERS, office_client_providers
from utils.config import get_config
from utils.config.branding import (
    CONSOLE_BORDER_RADIUS, DOMAIN_DISPLAY_MODES, EMPLOYEE_BORDER_RADIUS, TITLE_MODES, USERNAME_FORMATS,
    normalize_border_radius, normalize_support_email, normalize_support_phone, normalize_text as _text,
)


_COLOR = re.compile(r"#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?")
_ASSET_PATH = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)*")
_IMAGE_TYPES = (".avif", ".gif", ".ico", ".jpeg", ".jpg", ".png", ".webp")
_EMPLOYEE_SERVICE_NAME = gettext_noop("账号自助服务")
_LEGACY_SERVICE_NAMES = ("密码自助服务", "Self-Service")
_AD_SHORT_DOMAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,14}")


def _color(value):
    if isinstance(value, str) and _COLOR.fullmatch(value):
        return value.lower()
    return ""


def _radius(value):
    radius = normalize_border_radius(value)
    return f"{radius}px" if radius is not None else ""


def _image(value):
    path = _text(value).removeprefix("/static/")
    if not _ASSET_PATH.fullmatch(path) or not path.lower().endswith(_IMAGE_TYPES):
        return ""
    try:
        url = static(path)
    except ValueError:
        return ""
    if not url.startswith("/") or not _ASSET_PATH.fullmatch(url[1:]):
        return ""
    return url


def _value(layers, field, normalize, default=""):
    for config in reversed(layers):
        candidate = config
        for key in field.split("."):
            candidate = candidate.get(key) if isinstance(candidate, dict) else None
        cleaned = normalize(candidate)
        if cleaned is not None and cleaned != "":
            return cleaned
    return default


def _bool(value):
    return value if type(value) is bool else None


def _setting(layers, field, choices, default=""):
    return _value(layers, field, lambda value: value if value in choices else "", default)


def _branding_layers(config, realm):
    site = config.get_dict("branding")
    return [site, config.get_dict(f"realms.{realm}.branding") if realm else {}]


def _ad_domain(config):
    if config.get("ldap.type", "ad") == "ad":
        return _text(config.get("ldap.domain"))
    return ""


def employee_site_title(config=None):
    config = get_config() if config is None else config
    title = config.get("app.title", _EMPLOYEE_SERVICE_NAME)
    return gettext(_EMPLOYEE_SERVICE_NAME) if title == _EMPLOYEE_SERVICE_NAME else title


def _brand_name(config, layers, *, mode, signed_in, console):
    app_title = _text(config.get("app.title"))
    if console:
        if app_title == _EMPLOYEE_SERVICE_NAME:
            fallback = gettext(_EMPLOYEE_SERVICE_NAME)
        elif app_title and app_title != "密码自助服务":
            fallback = app_title
        else:
            fallback = gettext("密码自助服务")
        return _value(layers, "name", _text, fallback)

    default_name = gettext(_EMPLOYEE_SERVICE_NAME)
    if not mode:
        fallback = (app_title if app_title and app_title not in (*_LEGACY_SERVICE_NAMES, _EMPLOYEE_SERVICE_NAME)
                    else default_name)
        return _value(layers, "name", _text, fallback)

    service_name = _value(layers, "name", _text, default_name)
    if mode in ("service", "custom"):
        return service_name

    organization = _value(layers, "organization", _text) if mode in ("auto", "organization") else ""
    domain = _ad_domain(config) if signed_in and mode in ("auto", "domain") else ""
    prefix = organization or domain
    return f"{prefix} · {service_name}" if prefix and prefix != service_name else service_name


def _account_preferences(layers):
    return {
        "display_name": _value(layers, "account.display_name", _bool, True),
        "domain_display": _setting(layers, "account.domain_display", DOMAIN_DISPLAY_MODES, "auto"),
        "username_format": _setting(layers, "account.username_format", USERNAME_FORMATS, "auto"),
        "show_login_method": _value(layers, "account.show_login_method", _bool, True),
    }


def employee_account_preferences(config=None):
    config = get_config() if config is None else config
    return _account_preferences(_branding_layers(config, config.current_realm()))


def employee_display_context(request, grant, *, config=None):
    from apps.password_manager.navigation import employee_realm_label

    config = get_config() if config is None else config
    realm = config.current_realm()
    layers = _branding_layers(config, realm)
    preferences = _account_preferences(layers)
    grant = grant if grant and grant.get("realm") == realm else None
    account = grant.get("username", "") if grant else ""
    organization, organization_label = "", ""
    is_office = False
    if grant:
        domain = _ad_domain(config)
        if account and preferences["username_format"] == "domain_username" and _AD_SHORT_DOMAIN.fullmatch(domain):
            account = f"{domain}\\{account}"
        mode = preferences["domain_display"]
        multiple_realms = len(config.realm_names()) > 1
        if mode == "always" or mode == "auto" and multiple_realms:
            visible_layers = layers[1:] if multiple_realms else layers
            organization = _value(visible_layers, "organization", _text)
            if organization:
                organization_label = gettext("所属组织")
            else:
                organization = employee_realm_label(realm, config=config, show_single=True, fallback=domain)
                organization_label = gettext("所属域") if organization else ""
        provider = grant.get("provider")
        if request is not None and provider in OFFICE_PROVIDERS.values():
            is_office = office_client_providers(request.META.get("HTTP_USER_AGENT", "")) == {provider}

    return {
        "account": account,
        "organization": organization,
        "organization_label": organization_label,
        "show_display_name": bool(grant) and preferences["display_name"],
        "show_login_method": bool(grant) and preferences["show_login_method"],
        "show_switch_account": bool(grant) and (
            not is_office or _value(layers, "office_client.show_switch_account", _bool, False)
        ),
        "show_logout": bool(grant) and (not is_office or _value(layers, "office_client.show_logout", _bool, True)),
        "is_office": is_office,
    }


def _platform_brand(settings, provider):
    platforms = settings.get("platforms")
    return platforms.get(provider, {}) if isinstance(platforms, dict) else {}


def _authorization(request, console):
    if console or not hasattr(request, "session"):
        return None
    from apps.password_manager.response_handler import SessionManager

    try:
        return SessionManager.get_authorization(request)
    except Exception:
        return None


def _provider(request, config, realm, grant):
    enabled = config.enabled_providers()
    if request.path_info == "/auth":
        selected = request.GET.getlist("provider")
        if len(selected) == 1 and selected[0] in enabled:
            return selected[0]
    if isinstance(grant, dict) and grant.get("realm") == realm and grant.get("provider") in enabled:
        return grant["provider"]
    return enabled[0] if len(enabled) == 1 else None


def _white_contrast(color):
    hex_value = color[1:]
    if len(hex_value) == 3:
        hex_value = "".join(char * 2 for char in hex_value)
    components = [int(hex_value[index:index + 2], 16) / 255 for index in (0, 2, 4)]
    linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in components]
    luminance = sum(weight * value for weight, value in zip((0.2126, 0.7152, 0.0722), linear))
    return 1.05 / (luminance + 0.05)


def branding(request):
    from apps.password_manager.navigation import employee_links, employee_navigation
    from apps.password_manager.service import employee_account_menu_context

    config = get_config()
    console = request.path_info.startswith("/console/")
    realm = getattr(request, "console_realm", None) if console else config.current_realm()
    layers = _branding_layers(config, realm)
    grant = _authorization(request, console)
    mode = _setting(layers, "title_mode", TITLE_MODES)
    explicit_legacy_realm = not mode and request.GET.getlist("realm") == [realm]
    if not (console or grant or explicit_legacy_realm):
        layers = layers[:1]
        mode = _setting(layers, "title_mode", TITLE_MODES)
    links = employee_links(config, grant) if not console and getattr(request, "resolver_match", None) else {}
    provider = _provider(request, config, realm, grant) if not console else None
    platform = [_platform_brand(level, provider) for level in layers] if provider else []
    default_primary, default_background, default_radius, default_ink = (
        ("#1559cc", "#f3f7fc", CONSOLE_BORDER_RADIUS, "#142b49") if console
        else ("#2563eb", "#f8f9fa", EMPLOYEE_BORDER_RADIUS, "#18181b")
    )

    theme = {
        "primary_color": _value(platform, "primary_color", _color)
        or _value(layers, "theme.primary_color", _color, default_primary),
        "background_color": _value(platform, "background_color", _color)
        or _value(layers, "theme.background_color", _color, default_background),
        "border_radius": _value(platform, "border_radius", _radius)
        or _value(layers, "theme.border_radius", _radius, f"{default_radius}px"),
    }
    primary_has_white_contrast = _white_contrast(theme["primary_color"]) >= 4.5
    background_contrast = _white_contrast(theme["background_color"])
    brand = {
        "name": _brand_name(config, layers, mode=mode, signed_in=bool(grant), console=console),
        "logo": _value(layers, "logo", _image),
        "favicon": _value(layers, "favicon", _image),
        "organization": _value(layers if console or grant else layers[:1], "organization", _text),
        "theme": theme,
        "support": {
            "name": _value(layers, "support.name", _text),
            "email": _value(layers, "support.email", normalize_support_email),
            "phone": _value(layers, "support.phone", normalize_support_phone),
        },
        "footer": {"copyright": _value(layers, "footer.copyright", _text)},
    }
    css = {
        "primary": theme["primary_color"],
        "background": theme["background_color"],
        "radius": theme["border_radius"],
        "on-primary": "#fff" if primary_has_white_contrast else "#000",
        "accent-ink": theme["primary_color"] if primary_has_white_contrast else default_ink,
        "on-background": "#fff" if background_contrast >= 4.5 else "#000" if background_contrast > 3.0 else default_ink,
    }
    display = {} if console else employee_display_context(request, grant, config=config)
    return {
        "brand": brand,
        "brand_css": ";".join(f"--brand-{key}:{value}" for key, value in css.items()),
        "employee_authenticated": bool(grant),
        "employee_links": links,
        "employee_navigation": employee_navigation(request, links),
        "employee_display": display,
        "employee_account_menu": employee_account_menu_context(request, grant, display),
        "employee_multiple_realms": not console and len(config.realm_names()) > 1,
    }
