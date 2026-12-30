"""Validate LDAP credential changes and optional per-realm target allowlists."""

from dataclasses import dataclass

from django.views.decorators.debug import sensitive_variables

from utils.config.config_manager import ConfigurationError
from utils.config.realms import use_realm


_HOST = 'ldap.host'
_PORT = 'ldap.port'
_REPLICAS = 'ldap.read_hosts'
_PASSWORD = 'ldap.login_password'
_TARGETS = 'ldap.managed_targets'


@dataclass(frozen=True)
class _Target:
    host: str
    port: int
    read_hosts: tuple[str, ...]


def _target(host, port, read_hosts, *, field):
    from utils.config.django_runtime import _directory_host, validate_read_hosts

    if not isinstance(host, str) or type(port) is not int or not 1 <= port <= 65535:
        raise ConfigurationError(field, '请填写主机名或 IP 地址和有效端口。')
    try:
        normalized_host = _directory_host(host)
    except ValueError:
        raise ConfigurationError(field, '主机地址须为主机名或 IP 地址。') from None
    try:
        replicas = validate_read_hosts({_HOST: host, _PORT: port, _REPLICAS: read_hosts})
    except ConfigurationError as error:
        raise ConfigurationError(field, error.detail) from None
    # ldap3 passes the primary host to the resolver with any explicit DNS root intact.
    if host.endswith('.'):
        normalized_host += '.'
    return _Target(normalized_host, port, tuple(replicas))


def _configured_target(config, *, field):
    return _target(config.get(_HOST), config.get(_PORT, 636), config.get(_REPLICAS, []), field=field)


def managed_targets(config, *, prefix=''):
    """Return the deployed target followed by the optional alternatives for this realm."""
    field = prefix + _TARGETS
    values = config.get(_TARGETS, [])
    if not isinstance(values, list):
        raise ConfigurationError(field, '请填写部署批准的目录连接组合列表。')
    if not values:
        return ()

    ldap_type = config.get('ldap.type', 'ad')
    tls = f'ldap.{ldap_type}.tls'
    mode = config.get(f'{tls}.validate', 'required')
    if (config.get('ldap.use_ssl', True) is not True or not isinstance(mode, str) or mode.lower() != 'required'
            or config.get(f'{tls}.validate_hostname', True) is not True):
        raise ConfigurationError(field, '管理连接目标需要 LDAPS，并验证证书和主机名。')
    login_user = config.get('ldap.login_user')
    if not isinstance(login_user, str) or not login_user.strip():
        raise ConfigurationError(field, '请先在部署配置中填写服务账号。')

    approved = []
    for item in values:
        if not isinstance(item, dict) or 'host' not in item or set(item) - {'host', 'port', 'read_hosts'}:
            raise ConfigurationError(field, '每组需填写 host，可另填 port 和 read_hosts。')
        target = _target(item['host'], item.get('port', 636), item.get('read_hosts', []), field=field)
        if target in approved:
            raise ConfigurationError(field, '部署批准的目录连接组合不能重复。')
        approved.append(target)
    baseline = _configured_target(config, field=field)
    return (baseline, *(target for target in approved if target != baseline))


def _realm_prefix(config, realm):
    return f'realms.{realm}.' if config.has_realms else ''


@sensitive_variables()
def validate_managed_directory_targets(baseline, effective, overrides):
    """Check a complete revision before saving or activating it."""
    for realm in baseline.realm_names():
        prefix = _realm_prefix(baseline, realm)
        with use_realm(realm, config=baseline):
            approved = managed_targets(baseline, prefix=prefix)
            if approved or any(prefix + key in overrides for key in (_HOST, _PORT, _REPLICAS)):
                candidate = _configured_target(effective, field=prefix + _HOST)
                if approved and candidate not in approved:
                    raise ConfigurationError(prefix + _TARGETS, '请选择部署批准的主目录、端口和只读副本组合。')
    validate_directory_target_transition(baseline, {}, overrides)


def _binding(config, overrides, prefix):
    """Read only connection identity and trust settings, never the password."""
    def value(key, default=None):
        return overrides.get(prefix + key, config.get(key, default))

    kind = value('ldap.type', 'ad')
    adapter = f'ldap.{kind}'
    return (
        value(_HOST), value(_PORT, 636), value(_REPLICAS, []),
        kind, value('ldap.login_user'), value('ldap.domain'), value(f'{adapter}.authentication'),
        value('ldap.use_ssl', True), value(f'{adapter}.tls.validate', 'required'),
        value(f'{adapter}.tls.validate_hostname', True),
        value(f'{adapter}.tls.ca_certs_file', ''), value(f'{adapter}.tls.ca_certs_path', ''),
    )


@sensitive_variables()
def validate_directory_target_transition(baseline, previous, next_overrides):
    """Never forward the deployed or previously managed password to a changed destination."""
    for realm in baseline.realm_names():
        prefix = _realm_prefix(baseline, realm)
        with use_realm(realm, config=baseline):
            if _binding(baseline, previous, prefix) == _binding(baseline, next_overrides, prefix):
                continue
            path = prefix + _PASSWORD
            old_password = previous.get(path, baseline.get(_PASSWORD))
            new_password = next_overrides.get(path)
            if not isinstance(new_password, str) or not new_password.strip() or new_password == old_password:
                raise ConfigurationError(path, '切换目录连接目标时，请同时替换服务账号密码。')
