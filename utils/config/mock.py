import hashlib
import json
import re

from django.conf import settings
from ldap3.core.exceptions import LDAPInvalidDnError
from ldap3.utils.dn import parse_dn

from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.realms import current_realm


_CHANNELS = ("email", "sms")


def mock_enabled() -> bool:
    return getattr(settings, "MOCK_ENABLED", False) is True


def mock_channel(channel: str, realm: str | None = None) -> bool:
    if not mock_enabled():
        return False
    return configured_mock_channel(get_config(), channel, current_realm() if realm is None else realm)


def configured_mock_channel(config, channel, realm) -> bool:
    realms = config.get("mock.scope.allowed_realms", [])
    return (
        channel in _CHANNELS
        and config.get("mock.enabled", False) is True
        and config.get("mock.inbox.enabled", False) is True
        and config.get(f"mock.{channel}.enabled", False) is True
        and isinstance(realms, list)
        and realm in realms
    )


def _bool(config, field):
    value = config.get(field, False)
    if type(value) is not bool:
        raise ConfigurationError(field, "此项必须为布尔值")
    return value


def _scope_list(config, field):
    value = config.get(field, [])
    if not isinstance(value, list) or not value or any(
        not isinstance(item, str) or not item.strip() or "*" in item or "?" in item for item in value
    ):
        raise ConfigurationError(field, "显式指定非空列表，禁止通配符")
    return value


def _group_dn(group, field):
    try:
        components = parse_dn(group, strip=True)
    except (LDAPInvalidDnError, ValueError):
        raise ConfigurationError(field, "填写完整组 DN") from None
    if not any(separator == "," for _, _, separator in components) or re.search(r"\\(?:2a|3f)", group, re.I):
        raise ConfigurationError(field, "填写完整组 DN，禁止通配符")
    return tuple((name.casefold(), value.casefold(), separator) for name, value, separator in components)


def _channel_settings(config, channel):
    prefix = f"mock.{channel}"
    delay = config.get(f"{prefix}.delay_seconds", 0)
    if type(delay) not in (int, float) or not 0 <= delay < float("inf"):
        raise ConfigurationError(f"{prefix}.delay_seconds", "此项必须为有限的非负数")
    rate = config.get(f"{prefix}.failure_rate", 0)
    if type(rate) not in (int, float) or not 0 <= rate <= 1:
        raise ConfigurationError(f"{prefix}.failure_rate", "此项必须为 0 到 1 之间的数字")
    return (_bool(config, f"{prefix}.enabled"), delay, rate)


def mock_cache_namespace(config, environ):
    """Validate Mock settings and return the namespace for its authentication state."""
    if not isinstance(config.get("mock", {}), dict):
        raise ConfigurationError("mock", "此项必须为映射")
    if not _bool(config, "mock.enabled"):
        return None

    environment = environ.get("APP_ENV")
    if environment not in ("dev", "test"):
        raise ConfigurationError("mock.enabled", "仅在 APP_ENV 为 dev 或 test 时可启用 Mock")
    if config.get("control.enabled", False) is not True:
        raise ConfigurationError("mock.enabled", "启用 Mock 需要启用持久管理数据库 control.enabled")
    for field in ("mock.email", "mock.sms", "mock.inbox", "mock.scope"):
        if not isinstance(config.get(field, {}), dict):
            raise ConfigurationError(field, "此项必须为映射")

    realm_field = "mock.scope.allowed_realms"
    realms = _scope_list(config, realm_field)
    if len(set(realms)) != len(realms) or set(realms) - set(config.realm_names()):
        raise ConfigurationError(realm_field, "填写已配置的目录域，且不得重复")
    group_field = "mock.scope.allowed_groups"
    groups = [_group_dn(group, group_field) for group in _scope_list(config, group_field)]
    if len(set(groups)) != len(groups):
        raise ConfigurationError(group_field, "组 DN 不得重复")

    retention_field = "mock.inbox.retention_minutes"
    retention = config.get(retention_field, 5)
    if type(retention) is not int or not 1 <= retention <= 10:
        raise ConfigurationError(retention_field, "收件箱保留时间必须为 1 到 10 分钟")

    fingerprint = json.dumps({
        "environment": environment,
        "realms": sorted(realms),
        "groups": sorted(groups),
        "inbox": (_bool(config, "mock.inbox.enabled"), retention),
        "channels": {channel: _channel_settings(config, channel) for channel in _CHANNELS},
    }, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()[:24]
    return f"sspp-mock:{digest}"
