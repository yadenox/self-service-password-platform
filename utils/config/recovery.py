from ipaddress import ip_address
from urllib.parse import urlsplit

from utils.config import get_config
from utils.config.config_manager import ConfigurationError


_METHODS = {"email", "sms", "totp", "recovery_code", "passkey"}


def recovery_policy(operation, *, config=None) -> tuple[tuple[str, ...], ...]:
    if operation not in ("reset", "unlock"):
        return ()
    config = get_config() if config is None else config
    field = f"recovery.{operation}"
    configured = config.get(field, [])
    if not isinstance(configured, list):
        raise ConfigurationError(field, "填写一组验证方式或由多组验证方式组成的列表")
    if not configured:
        return ()

    groups = [configured] if all(isinstance(method, str) for method in configured) else configured
    policies = []
    seen = set()
    for group in groups:
        if not isinstance(group, list) or not group or any(
            not isinstance(method, str) or method not in _METHODS for method in group
        ):
            raise ConfigurationError(field, "每组至少填写一种 email、sms、totp、recovery_code 或 passkey")
        methods = frozenset(group)
        if len(methods) != len(group) or methods in seen:
            raise ConfigurationError(field, "同组验证方式及备选组合不得重复")
        seen.add(methods)
        policies.append(tuple(group))
    return tuple(policies)


def passkey_rp_id(origin: str) -> str:
    field = "oauth.home_url"
    try:
        url = urlsplit(origin)
        host = url.hostname
        if (not host or not (url.scheme == "https" or url.scheme == "http" and host == "localhost")
                or url.username is not None or url.password is not None or url.port == 0
                or url.path not in ("", "/") or url.query or url.fragment):
            raise ValueError
    except (ValueError, AttributeError):
        raise ConfigurationError(field, "Passkey 需要 HTTPS 域名来源，本地开发可使用 HTTP localhost") from None

    try:
        ip_address(host)
    except ValueError:
        return host
    raise ConfigurationError(field, "Passkey 的站点来源必须使用域名")
