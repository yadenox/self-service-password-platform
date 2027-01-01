import re
from ipaddress import ip_address

from utils.config.config_manager import ConfigurationError


def read_boolean(config, field, default, *, from_env=False):
    value = config.get(field, default)
    if from_env and isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    if type(value) is not bool:
        raise ConfigurationError(field, "此项必须为布尔值")
    return value


def read_text(config, field, default="", *, required=False):
    value = config.get(field, default)
    if not isinstance(value, str) or (required and not value.strip()):
        raise ConfigurationError(field, "此项必须为非空字符串" if required else "此项必须为字符串")
    return value


def read_strings(config, field, default):
    value = config.get(field, default)
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise ConfigurationError(field, "此项必须为非空字符串的列表")
    return value


def canonical_host(host):
    if "%" in host:
        raise ValueError("invalid host")
    try:
        return str(ip_address(host))
    except ValueError:
        name = host.removesuffix(".")
        labels = name.split(".")
        if len(name) <= 253 and all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label) for label in labels
        ):
            return name.lower()
    raise ValueError("invalid host")


def control_config_modes(config, environ):
    """Resolve the console mode and the deployment opt-in for file writes."""
    enabled = read_boolean(config, "control.enabled", False)
    managed = read_boolean(config, "control.managed_config", False)
    file_config = read_boolean(config, "control.file_config", False)
    file_override = environ.get("SSPP_FILE_CONFIG")
    if "SSPP_FILE_CONFIG" in environ and file_override not in ("0", "1"):
        raise ConfigurationError("SSPP_FILE_CONFIG", "请选择 0 或 1。")
    managed_override = "0" if file_override == "1" else environ.get("SSPP_MANAGED_CONFIG", "")
    if managed_override not in ("", "0", "1"):
        raise ConfigurationError("SSPP_MANAGED_CONFIG", "请选择 0 或 1，留空时使用 YAML 配置。")
    if managed_override == "1" and not enabled:
        raise ConfigurationError("SSPP_MANAGED_CONFIG", "设置为 1 时需要启用 control.enabled。")

    native = file_override == "1" if file_override is not None else file_config and managed_override != "1"
    managed = managed_override == "1" if managed_override else managed
    return {
        "CONTROL_ENABLED": enabled,
        "SSPP_FILE_CONFIG": enabled and native,
        "SSPP_FILE_CONFIG_WRITE": enabled and file_override == "1",
        "SSPP_MANAGED_CONFIG": enabled and not native and managed,
    }
