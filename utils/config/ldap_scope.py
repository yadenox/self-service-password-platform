import re
from dataclasses import dataclass

from ldap3.core.exceptions import LDAPInvalidDnError
from ldap3.utils.dn import parse_dn

from utils.config.config_manager import ConfigurationError


SCOPE_FIELDS = ("allowed_ous", "excluded_ous", "allowed_groups")
_HEX_ESCAPES = re.compile(r"(?:\\[0-9a-fA-F]{2})+")
_ESCAPES = re.compile(r"(?:\\[0-9a-fA-F]{2})+|\\.")


@dataclass(frozen=True)
class LDAPScope:
    base_dn: str
    allowed_ous: tuple[str, ...]
    excluded_ous: tuple[str, ...]
    allowed_groups: tuple[str, ...]


def _unescape(match):
    value = match.group()
    if _HEX_ESCAPES.fullmatch(value):
        return bytes.fromhex(value.replace("\\", "")).decode("utf-8")
    return value[1:]


def dn_key(value):
    """Normalize an LDAP DN for equality and ancestor comparisons."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Invalid LDAP DN")
    rdns, attributes = [], []
    try:
        for name, escaped_value, separator in parse_dn(value, strip=True):
            attributes.append((name.casefold(), _ESCAPES.sub(_unescape, escaped_value).casefold()))
            if separator != "+":
                rdns.append(tuple(sorted(attributes)))
                attributes = []
    except (LDAPInvalidDnError, ValueError):
        raise ValueError("Invalid LDAP DN") from None
    if not rdns or attributes:
        raise ValueError("Invalid LDAP DN")
    return tuple(rdns)


def _in_subtree(dn, ancestor):
    return dn[-len(ancestor):] == ancestor


def dn_is_within(value, ancestor):
    """Return whether value identifies the ancestor itself or a descendant."""
    return _in_subtree(dn_key(value), dn_key(ancestor))


def _ad_domain(dn):
    components = []
    for rdn in reversed(dn):
        if len(rdn) != 1 or rdn[0][0] != "dc":
            break
        components.append(rdn)
    return tuple(components)


def _scope_list(items, field, *, base=None, ad_domain=None):
    seen = set()
    for item in items:
        try:
            key = dn_key(item)
        except ValueError:
            raise ConfigurationError(field, "每个条目都需要填写有效的完整 DN。") from None
        if any("*" in value or "?" in value for rdn in key for _, value in rdn):
            raise ConfigurationError(field, "DN 中不能使用通配符。")
        if base is None and len(key) < 2:
            raise ConfigurationError(field, "请填写包含上级路径的完整组 DN。")
        if base is not None and not _in_subtree(key, base):
            raise ConfigurationError(field, "每个 OU 必须位于当前目录域的 ldap.base_dn 范围内。")
        if ad_domain and _ad_domain(key) != ad_domain:
            raise ConfigurationError(field, "每个 OU 必须属于员工 Base DN 所在的 AD 域。")
        if key in seen:
            raise ConfigurationError(field, "列表中的 DN 不能重复。")
        seen.add(key)
    return tuple(items)


def validate_ldap_scope(base_dn, scope, *, ldap_type="ad"):
    """Validate the deployment scope without connecting to a directory."""
    if not isinstance(scope, dict) or scope.keys() - SCOPE_FIELDS:
        raise ConfigurationError("ldap.scope", "此项仅包含 allowed_ous、excluded_ous 和 allowed_groups 三种列表。")
    for name in SCOPE_FIELDS:
        if not isinstance(scope.get(name, []), list):
            raise ConfigurationError(f"ldap.scope.{name}", "请填写完整 DN 的列表。")
    base_dn = base_dn if isinstance(base_dn, str) else ""
    base = None
    if any(scope.values()):
        try:
            base = dn_key(base_dn)
        except ValueError:
            raise ConfigurationError("ldap.base_dn", "配置目录范围时，请填写有效的员工 Base DN。") from None

    ad_domain = _ad_domain(base) if base is not None and ldap_type == "ad" else None
    allowed_ous = _scope_list(scope.get("allowed_ous", []), "ldap.scope.allowed_ous", base=base, ad_domain=ad_domain)
    excluded_ous = _scope_list(scope.get("excluded_ous", []), "ldap.scope.excluded_ous", base=base, ad_domain=ad_domain)
    allowed_groups = _scope_list(scope.get("allowed_groups", []), "ldap.scope.allowed_groups")
    return LDAPScope(base_dn, allowed_ous or ((base_dn,) if base_dn else ()), excluded_ous, allowed_groups)


def read_ldap_scope(config):
    return validate_ldap_scope(
        config.get("ldap.base_dn", ""), config.get("ldap.scope", {}), ldap_type=config.get("ldap.type", "ad"),
    )
