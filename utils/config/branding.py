import re

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from utils.config.config_manager import ConfigurationError


TITLE_MODES = ("auto", "service", "domain", "organization", "custom")
DOMAIN_DISPLAY_MODES = ("auto", "always", "never")
USERNAME_FORMATS = ("auto", "username", "domain_username", "upn")
EMPLOYEE_BORDER_RADIUS = 8
CONSOLE_BORDER_RADIUS = 14

_MISSING = object()
_CHOICES = {
    "title_mode": TITLE_MODES,
    "account.domain_display": DOMAIN_DISPLAY_MODES,
    "account.username_format": USERNAME_FORMATS,
}
_FLAGS = (
    "account.display_name", "account.show_login_method",
    "office_client.show_switch_account", "office_client.show_logout",
)


def normalize_text(value):
    if isinstance(value, str):
        cleaned = value.strip()
        if 0 < len(cleaned) <= 120 and cleaned.isprintable():
            return cleaned
    return ""


def normalize_border_radius(value):
    if isinstance(value, str):
        match = re.fullmatch(r"([0-9]{1,2})(?:px)?", value)
        value = int(match[1]) if match else None
    return value if type(value) is int and 0 <= value <= 48 else None


def normalize_support_email(value):
    email = normalize_text(value)
    if re.fullmatch(r"[A-Za-z0-9._+@-]+", email):
        try:
            validate_email(email)
        except ValidationError:
            return ""
        return email
    return ""


def normalize_support_phone(value):
    phone = normalize_text(value)
    if re.fullmatch(r"\+?[0-9() .-]{3,32}", phone) and 3 <= sum(char.isdigit() for char in phone) <= 20:
        return phone
    return ""


def _validate_layer(config, prefix, site):
    layer = config.get(prefix, {})
    if not isinstance(layer, dict):
        raise ConfigurationError(prefix, "品牌配置须为映射。")
    for section in ("account", "office_client", "support"):
        field = f"{prefix}.{section}"
        if not isinstance(config.get(field, {}), dict):
            raise ConfigurationError(field, "此项须为映射。")
    for path, choices in _CHOICES.items():
        field = f"{prefix}.{path}"
        value = config.get(field, _MISSING)
        if value is not _MISSING and value not in choices:
            raise ConfigurationError(field, "请选择 " + "、".join(choices) + "。")
    for path in _FLAGS:
        field = f"{prefix}.{path}"
        value = config.get(field, _MISSING)
        if value is not _MISSING and type(value) is not bool:
            raise ConfigurationError(field, "请选择 true 或 false。")
    for path, normalize in (("email", normalize_support_email), ("phone", normalize_support_phone)):
        field = f"{prefix}.support.{path}"
        value = config.get(field, "")
        if value != "" and not normalize(value):
            raise ConfigurationError(field, "请填写员工可见的有效联系方式，或留空。")
    if layer.get("title_mode", site.get("title_mode")) == "custom" and not (
        normalize_text(layer.get("name")) or normalize_text(site.get("name"))
    ):
        raise ConfigurationError(f"{prefix}.name", "请填写完整的自定义标题。")
    return layer


def validate_branding(config):
    site = _validate_layer(config, "branding", {})
    if config.has_realms:
        for realm in config.realm_names():
            _validate_layer(config, f"realms.{realm}.branding", site)
