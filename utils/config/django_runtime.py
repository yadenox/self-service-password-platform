import re
import ssl
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from django.http.request import split_domain_port, validate_host
from ldap3.core.exceptions import LDAPInvalidDnError
from ldap3.utils.dn import parse_dn

from apps.password_manager.expiry_scheduler import schedule_config
from apps.password_manager.expiry_sms import validate_expiry_sms
from utils.config.branding import validate_branding
from utils.config.config_manager import ConfigurationError
from utils.config.django_defaults import BASE_DIR
from utils.config.ldap_scope import read_ldap_scope
from utils.config.managed_notifications import expiry_policy
from utils.config.mock import configured_mock_channel, mock_cache_namespace
from utils.config.realms import use_realm
from utils.config.recovery import passkey_rp_id, recovery_policy
from utils.config.sms_provider_contracts import is_legacy_sms_provider, validate_sms_provider
from utils.config.wework import validate_wework_configuration
from utils.password_validator import PasswordPolicy, PasswordValidator


def config_path(environ):
    if environ.get("APP_CONFIG_FILE"):
        return Path(environ["APP_CONFIG_FILE"])
    environment = environ.get("APP_ENV", "")
    if environment and not re.fullmatch(r"[a-zA-Z0-9_-]+", environment):
        raise ConfigurationError("APP_ENV", "此项只接受字母、数字、下划线和连字符")
    filename = f"config.{environment}.yaml" if environment else "config.yaml"
    return Path(BASE_DIR) / "conf" / filename


def _bool(config, field, default, *, from_env=False):
    value = config.get(field, default)
    if from_env and isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    if type(value) is not bool:
        raise ConfigurationError(field, "此项必须为布尔值")
    return value


def _int(config, field, default, minimum=1):
    value = config.get(field, default)
    if type(value) is not int or value < minimum:
        raise ConfigurationError(field, f"此项必须为不小于 {minimum} 的整数")
    return value


def _text(config, field, default="", *, required=False):
    value = config.get(field, default)
    if not isinstance(value, str) or (required and not value.strip()):
        raise ConfigurationError(field, "此项必须为非空字符串" if required else "此项必须为字符串")
    return value


def _strings(config, field, default):
    value = config.get(field, default)
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise ConfigurationError(field, "此项必须为非空字符串的列表")
    return value


def _public_origin(config, production):
    field = "oauth.home_url"
    value = _text(config, field, required=production)
    if not value:
        return ""
    if "://" not in value:
        value = ("https://" if production else "http://") + value
    try:
        url = urlsplit(value)
        port = url.port
        domain, _ = split_domain_port(url.netloc)
        if (
            url.scheme not in ("https", "http")
            or not domain
            or domain.startswith(".")
            or url.username is not None
            or url.password is not None
            or url.path not in ("", "/")
            or url.query
            or url.fragment
            or any(character.isspace() for character in value)
            or port == 0
        ):
            raise ValueError
    except ValueError:
        raise ConfigurationError(field, "此项必须为 HTTP 或 HTTPS 来源，可包含端口") from None
    if production and url.scheme != "https":
        raise ConfigurationError(field, "生产环境需要 HTTPS 来源")
    authority = url.netloc.lower()
    if port == {"https": 443, "http": 80}[url.scheme]:
        authority = authority.rsplit(":", 1)[0]
    return f"{url.scheme}://{authority}"


def _hosts(config, origin):
    host, _ = split_domain_port(urlsplit(origin).netloc)
    defaults = [host] if host else ["localhost", "127.0.0.1", "[::1]"]
    field = "app.allowed_hosts"
    selected = _strings(config, field, defaults)
    if not selected:
        raise ConfigurationError(field, "至少指定一个具体主机名或 IP 地址")
    result = []
    for item in selected:
        domain, port = split_domain_port(item)
        if not domain or port or domain.startswith("."):
            raise ConfigurationError(field, "每项必须为具体主机名或 IP 地址，且不得包含端口")
        result.append(domain)
    if host and not validate_host(host, result):
        raise ConfigurationError(field, "此项必须包含 oauth.home_url 的主机名")
    return result


def _connection_count(environ, field):
    try:
        value = int(environ.get(field, "1"))
    except (TypeError, ValueError):
        raise ConfigurationError(field, "此项必须为正整数") from None
    if value < 1:
        raise ConfigurationError(field, "此项必须为正整数")
    return value


def _cache(config, production, environ):
    field = "cache.backend"
    backend = _text(config, field, "memory").lower()
    backends = {
        "memory": "locmem.LocMemCache",
        "redis": "redis.RedisCache",
        "file": "filebased.FileBasedCache",
        "database": "db.DatabaseCache",
    }
    if backend not in backends:
        raise ConfigurationError(field, "请选择 memory、redis、file 或 database")

    database = {"default": {"ENGINE": "django.db.backends.dummy"}}
    if backend == "memory":
        if any(_connection_count(environ, key) != 1 for key in ("GUNICORN_WORKERS", "APP_REPLICAS")):
            raise ConfigurationError(field, "memory 缓存只支持单进程和单应用实例")
        location = _text(config, "cache.memory.location", "rate-limiting", required=True)
    elif backend == "redis":
        redis_field = "cache.redis.url"
        location = _text(config, redis_field, required=True)
        try:
            url = urlsplit(location)
            if (
                url.scheme not in ("redis", "rediss")
                or not url.hostname
                or url.port == 0
                or url.fragment
                or ";" in location
                or "," in location
                or any(character.isspace() for character in location)
            ):
                raise ValueError
        except ValueError:
            raise ConfigurationError(redis_field, "此项必须为单个 redis:// 或 rediss:// URL") from None
        # Query arguments override redis-py constructor options, including TLS verification.
        if url.query:
            raise ConfigurationError(redis_field, "Redis URL 不接受查询参数")
    elif production:
        raise ConfigurationError(field, "生产环境只支持 memory 或 redis")
    elif backend == "file":
        path = _text(config, "cache.file.location", "cache_files", required=True)
        location = str(Path(BASE_DIR) / path)
    else:
        path = _text(config, "cache.database.path", required=True)
        database = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": str(Path(BASE_DIR) / path)}}
        location = _text(config, "cache.database.table_name", "rate_limit_cache", required=True)
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", location):
            raise ConfigurationError("cache.database.table_name", "此项必须为 SQL 表名")

    default_cache = {
        "BACKEND": f"django.core.cache.backends.{backends[backend]}",
        "LOCATION": location,
        "KEY_PREFIX": _text(config, "cache.key_prefix", "password-platform", required=True),
    }
    if backend in ("memory", "file"):
        default_cache["OPTIONS"] = {
            "MAX_ENTRIES": _int(config, f"cache.{backend}.max_entries", 1000),
            "CULL_FREQUENCY": _int(config, f"cache.{backend}.cull_frequency", 3, minimum=0),
        }
    if backend == "redis":
        default_cache["OPTIONS"] = {"socket_connect_timeout": 5, "socket_timeout": 5}
        if url.scheme == "rediss":
            default_cache["OPTIONS"].update(ssl_check_hostname=True, ssl_cert_reqs="required")
    return {"CACHES": {"default": default_cache}, "DATABASES": database}


def _directory_host(host):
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


def validate_read_hosts(config, *, ldap_type=None):
    field = "ldap.read_hosts"
    hosts = _strings(config, field, [])
    if not hosts:
        return []

    configured_primary = _text(config, "ldap.host", required=True)
    primary_port = None
    try:
        try:
            primary = _directory_host(configured_primary)
        except ValueError:
            authority = configured_primary if "://" in configured_primary else f"//{configured_primary}"
            parsed_primary = urlsplit(authority)
            if (
                parsed_primary.scheme not in ("", "ldaps") or parsed_primary.path
                or "?" in authority or "#" in authority or parsed_primary.username is not None
                or parsed_primary.password is not None
            ):
                raise ValueError
            primary = _directory_host(parsed_primary.hostname or "")
            primary_port = parsed_primary.port
        normalized = [
            _directory_host(host[1:-1] if host.startswith("[") and host.endswith("]") and ":" in host else host)
            for host in hosts
        ]
    except ValueError:
        raise ConfigurationError(field, "备用主机必须为主机名或 IP 地址，且不得包含协议、路径或端口") from None
    if primary in normalized or len(normalized) != len(set(normalized)):
        raise ConfigurationError(field, "备用主机不能与主目录或其他备用主机重复")
    if primary_port is not None and primary_port != _int(config, "ldap.port", 636):
        raise ConfigurationError(field, "主目录地址的端口必须与 ldap.port 一致")

    prefix = f'ldap.{ldap_type or config.get("ldap.type", "ad")}.tls'
    if (
        not _bool(config, "ldap.use_ssl", True)
        or _text(config, f"{prefix}.validate", "required").lower() != "required"
        or not _bool(config, f"{prefix}.validate_hostname", True)
    ):
        raise ConfigurationError(field, "启用备用目录需要 LDAPS、证书校验和主机名校验")
    return normalized


def ldap_authentication_method(config, *, ldap_type=None):
    from utils.ldap.factory import LDAPFactory

    ldap_type = config.get("ldap.type", "ad") if ldap_type is None else ldap_type
    adapter = LDAPFactory.adapter_type(ldap_type)
    if adapter is None:
        raise ConfigurationError("ldap.type", "请选择已安装的目录类型")
    field = f"ldap.{ldap_type}.authentication"
    supported = adapter.authentication_methods
    value = config.get(field, supported[-1])
    method = value.lower() if isinstance(value, str) else None
    if method not in supported:
        raise ConfigurationError(field, "当前 LDAP 类型不支持配置中的认证方式")
    return method


def _ldap_settings(config, production):
    from utils.config.directory_targets import managed_targets
    from utils.ldap.factory import LDAPFactory

    ldap_type = config.get("ldap.type", "ad")
    authentication = ldap_authentication_method(config, ldap_type=ldap_type)
    LDAPFactory.adapter_type(ldap_type).validate_configuration(config)
    prefix = f"ldap.{ldap_type}.tls"
    tls_validation = _text(config, f"{prefix}.validate", "required").lower()
    if tls_validation not in ("required", "optional", "none"):
        raise ConfigurationError(f"{prefix}.validate", "请选择 required、optional 或 none")
    verify_host = _bool(config, f"{prefix}.validate_hostname", True)
    use_ssl = _bool(config, "ldap.use_ssl", True)
    enabled = _bool(config, "ldap.security.validate_permissions_on_startup", True)
    mode = _text(config, "ldap.security.validation_mode", "strict" if production else "warning")
    if mode not in ("strict", "warning", "disabled"):
        raise ConfigurationError("ldap.security.validation_mode", "请选择 strict、warning 或 disabled")

    for field in ("ldap.security.protected_users", "ldap.security.protected_groups"):
        _strings(config, field, [])
    validate_read_hosts(config)
    managed_targets(config)
    read_ldap_scope(config)
    service_base_field = "ldap.security.service_account_base_dn"
    service_base = _text(config, service_base_field)
    if service_base:
        try:
            parse_dn(service_base, strip=True)
        except LDAPInvalidDnError:
            raise ConfigurationError(service_base_field, "此项必须为有效的完整 DN") from None
    if production:
        host = _text(config, "ldap.host", required=True)
        try:
            _directory_host(host)
        except ValueError:
            raise ConfigurationError("ldap.host", "此项必须为主机名或 IP 地址，且不得包含协议或端口") from None
        if _int(config, "ldap.port", 636) > 65535:
            raise ConfigurationError("ldap.port", "端口必须在 1 到 65535 之间")
        if not use_ssl:
            raise ConfigurationError("ldap.use_ssl", "生产环境要求通过 LDAPS 连接")
        if tls_validation != "required":
            raise ConfigurationError(f"{prefix}.validate", "生产环境要求验证 LDAP 服务器证书")
        if not verify_host:
            raise ConfigurationError(f"{prefix}.validate_hostname", "生产环境要求验证 LDAP 服务器主机名")
        version = _text(config, f"{prefix}.version").strip().upper()
        if version not in ("", "TLSV1.2"):
            raise ConfigurationError(f"{prefix}.version", "请选择 TLSv1.2，或留空以使用系统 TLS 默认值")
        for key, path_type in (("ca_certs_file", Path.is_file), ("ca_certs_path", Path.is_dir)):
            field = f"{prefix}.{key}"
            value = _text(config, field)
            if value and not path_type(Path(BASE_DIR) / value):
                raise ConfigurationError(field, "找不到已配置的 LDAP CA 路径")
        if not enabled or mode != "strict":
            raise ConfigurationError("ldap.security.validation_mode", "生产环境要求启用 strict 权限验证")
        for field in ("ldap.login_user", "ldap.login_password", "ldap.base_dn"):
            _text(config, field, required=True)
    if ldap_type == "ad":
        from utils.ldap.channel_binding import channel_binding_enabled

        try:
            channel_binding_enabled(config, authentication=authentication)
        except ValueError as error:
            raise ConfigurationError("ldap.ad.channel_binding", str(error)) from None
    return mode if enabled else "disabled"


def parse_oidc_backchannel_origin(value):
    if not isinstance(value, str) or any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError("invalid OIDC backchannel origin")
    url = urlsplit(value)
    if (
        url.scheme != "https" or url.port == 0 or not url.hostname
        or url.username is not None or url.password is not None
        or url.path not in ("", "/") or any(char in value for char in "?#\\")
    ):
        raise ValueError("invalid OIDC backchannel origin")
    _directory_host(url.hostname)
    return url


def _validate_oidc(config):
    prefix = "oauth_providers.oidc"
    issuer = _text(config, f"{prefix}.issuer", required=True)
    try:
        url = urlsplit(issuer)
        if (
            url.scheme != "https" or not url.hostname or url.port == 0
            or url.username is not None or url.password is not None
            or "?" in issuer or "#" in issuer or any(character.isspace() for character in issuer)
        ):
            raise ValueError
        _directory_host(url.hostname)
    except ValueError:
        raise ConfigurationError(f"{prefix}.issuer", "此项必须为 HTTPS URL，且不得包含凭据、查询参数或片段") from None

    backchannel_field = f"{prefix}.backchannel_origin"
    backchannel = _text(config, backchannel_field)
    if backchannel:
        try:
            parse_oidc_backchannel_origin(backchannel)
        except ValueError:
            raise ConfigurationError(backchannel_field, "此项必须为 HTTPS 来源，只包含主机名和可选端口") from None

    ca_field = f"{prefix}.ca_certs_file"
    ca_file = _text(config, ca_field)
    if ca_file:
        try:
            path = Path(BASE_DIR) / ca_file
            if not path.is_file():
                raise ValueError
            ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cafile=str(path))
        except (OSError, ValueError):
            raise ConfigurationError(ca_field, "无法读取 PEM 格式的 OIDC CA 证书") from None

    domains_field = f"{prefix}.allowed_email_domains"
    domains = _strings(config, domains_field, [])
    if not domains or any(not re.fullmatch(r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", domain) for domain in domains):
        raise ConfigurationError(domains_field, "请填写至少一个完整邮箱域名")
    tenant_claim = _text(config, f"{prefix}.tenant_claim")
    tenant_value = _text(config, f"{prefix}.tenant_value")
    if bool(tenant_claim) != bool(tenant_value):
        raise ConfigurationError(f"{prefix}.tenant_claim", "tenant_claim 和 tenant_value 必须同时填写")
    method = _text(config, f"{prefix}.token_endpoint_auth_method", "client_secret_basic")
    if method not in ("client_secret_basic", "client_secret_post"):
        raise ConfigurationError(f"{prefix}.token_endpoint_auth_method", "请选择 client_secret_basic 或 client_secret_post")


def _validate_oauth(config, provider):
    from utils.oauth import OAuthFactory

    login = OAuthFactory.login_for(provider)
    if login is None:
        raise ConfigurationError(f"oauth_providers.{provider}", "此外部认证入口缺少登录声明。")
    login.validate_config(config, provider)


def _validate_realms(config, production):
    from utils.oauth import OAuthFactory

    modes = {}
    for name in config.realm_names():
        try:
            with use_realm(name, config=config):
                modes[name] = _ldap_settings(config, production)
                validate_wework_configuration(config)
                tenant_field = "oauth_providers.feishu.tenant_key"
                tenant = _text(config, tenant_field)
                if tenant and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", tenant):
                    raise ConfigurationError(tenant_field, "请填写飞书租户标识，或留空以跳过关联。")
                for provider in config.enabled_providers():
                    login = OAuthFactory.login_for(provider)
                    if login is None or production or config.has_realms or login.validate_in_development:
                        _validate_oauth(config, provider)
        except ConfigurationError as error:
            raise config.realm_error(name, error) from None
    return modes


def _notifications(config, *, expiry_days):
    if not isinstance(config.get("notifications.security", {}), dict):
        raise ConfigurationError("notifications.security", "此项必须为映射。")
    _bool(config, "notifications.security.enabled", False)
    use_tls = _bool(config, "notifications.email.use_tls", False)
    use_ssl = _bool(config, "notifications.email.use_ssl", False)
    if use_tls and use_ssl:
        raise ConfigurationError("notifications.email.use_ssl", "请在 use_ssl 与 use_tls 中选择一种")
    return {
        "PASSWORD_OPERATION_NOTIFICATIONS_ENABLED": _bool(config, "notifications.operations.enabled", False),
        "PASSWORD_EXPIRY_REMINDERS_ENABLED": _bool(config, "notifications.expiry.enabled", False),
        "PASSWORD_EXPIRY_REMINDER_DAYS": list(expiry_days),
        "PASSWORD_EXPIRY_REMINDER_BASE_DN": _text(config, "notifications.expiry.base_dn"),
        "EMAIL_HOST": _text(config, "notifications.email.host", "localhost", required=True),
        "EMAIL_PORT": _int(config, "notifications.email.port", 465 if use_ssl else 587 if use_tls else 25),
        "EMAIL_HOST_USER": _text(config, "notifications.email.host_user"),
        "EMAIL_HOST_PASSWORD": _text(config, "notifications.email.host_password"),
        "EMAIL_TIMEOUT": _int(config, "notifications.email.timeout", 10),
        "EMAIL_USE_TLS": use_tls,
        "EMAIL_USE_SSL": use_ssl,
        "DEFAULT_FROM_EMAIL": _text(config, "notifications.email.from_email", "webmaster@localhost", required=True),
    }


def _validate_notification_realms(config, control_enabled):
    for realm in config.realm_names():
        prefix = f"realms.{realm}." if config.has_realms else ""
        office = f"{prefix}notifications.office"
        webhooks = f"{prefix}notifications.webhooks.subscriptions"
        try:
            if config.get(office) is not None or config.get("notifications.office") is not None:
                from apps.password_manager.office_notifications import validate_office_notifications

                validate_office_notifications(config, realm)
            if config.get(webhooks) is not None:
                from apps.password_manager.webhooks import webhook_subscriptions

                if webhook_subscriptions(config, realm) and not control_enabled:
                    raise ConfigurationError(webhooks, "启用 Webhook 订阅需要 control.enabled")
        except ConfigurationError as error:
            raise config.realm_error(realm, error) from None


def _control_settings(config, environ, default_database):
    enabled = _bool(config, "control.enabled", False)
    managed = _bool(config, "control.managed_config", False)
    file_mode = environ.get("SSPP_FILE_CONFIG", "0")
    if file_mode not in ("0", "1"):
        raise ConfigurationError("SSPP_FILE_CONFIG", "请选择 0 或 1。")
    override = "0" if file_mode == "1" else environ.get("SSPP_MANAGED_CONFIG", "")
    if override not in ("", "0", "1"):
        raise ConfigurationError("SSPP_MANAGED_CONFIG", "请选择 0 或 1，留空时使用 YAML 配置。")
    if override == "1" and not enabled:
        raise ConfigurationError("SSPP_MANAGED_CONFIG", "设置为 1 时需要启用 control.enabled。")
    database = default_database
    if enabled:
        if config.get("cache.backend", "memory").lower() == "database":
            raise ConfigurationError("cache.backend", "启用管理数据库时，请使用 memory 或 redis 缓存")

        prefix = "control.database"
        engine = _text(config, f"{prefix}.engine", required=True)
        name = _text(config, f"{prefix}.name", required=True)
        if engine == "sqlite":
            if _connection_count(environ, "APP_REPLICAS") != 1:
                raise ConfigurationError(f"{prefix}.engine", "SQLite 管理数据库仅支持单应用实例")
            if name == ":memory:":
                raise ConfigurationError(f"{prefix}.name", "请填写 SQLite 数据库文件路径")
            database = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": str(Path(BASE_DIR) / name)}}
        elif engine == "postgresql":
            port = _int(config, f"{prefix}.port", 5432)
            if port > 65535:
                raise ConfigurationError(f"{prefix}.port", "端口必须在 1 到 65535 之间")
            options = {"connect_timeout": _int(config, f"{prefix}.connect_timeout", 5)}
            sslmode = _text(config, f"{prefix}.sslmode")
            if sslmode:
                if sslmode not in ("disable", "allow", "prefer", "require", "verify-ca", "verify-full"):
                    raise ConfigurationError(f"{prefix}.sslmode", "请选择 PostgreSQL 支持的 SSL 模式")
                options["sslmode"] = sslmode
            sslrootcert = _text(config, f"{prefix}.sslrootcert")
            if sslrootcert:
                ca_file = Path(BASE_DIR) / sslrootcert
                if not ca_file.is_file():
                    raise ConfigurationError(f"{prefix}.sslrootcert", "找不到 PostgreSQL CA 证书")
                options["sslrootcert"] = str(ca_file)
            database = {"default": {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": name,
                "USER": _text(config, f"{prefix}.user", required=True),
                "PASSWORD": _text(config, f"{prefix}.password"),
                "HOST": _text(config, f"{prefix}.host"),
                "PORT": port,
                "OPTIONS": options,
            }}
        else:
            raise ConfigurationError(f"{prefix}.engine", "请选择 sqlite 或 postgresql")

    retention = _int(config, "control.audit_retention_days", 90)
    if retention > 3650:
        raise ConfigurationError("control.audit_retention_days", "审计最多保留 3650 天")
    return {
        "SSPP_FILE_CONFIG": enabled and file_mode == "1",
        "CONTROL_ENABLED": enabled, "SSPP_MANAGED_CONFIG": enabled and (override == "1" if override else managed),
        "DATABASES": database, "AUDIT_RETENTION_DAYS": retention,
    }


def _validate_totp(config, control_enabled, secret_key, field):
    if not control_enabled:
        raise ConfigurationError(field, "启用 TOTP 需要 control.enabled")
    key_field = "mfa.totp.fernet_key"
    key = _text(config, key_field, required=True)
    if key == secret_key or not re.fullmatch(r"[a-zA-Z0-9_-]{42}[AEIMQUYcgkosw048]=", key):
        raise ConfigurationError(key_field, "请设置独立的 Fernet 密钥")
    _text(config, "mfa.totp.issuer", "Self-Service Password", required=True)
    for key, default in (
        ("verify_max_attempts", 5), ("rate_limit_seconds", 300), ("enrollment_expire_seconds", 300),
    ):
        _int(config, f"mfa.totp.{key}", default)


def _validate_office_links(config, control_enabled, secret_key):
    from apps.control.office_links import validate_office_links

    if not isinstance(config.get("office_links", {}), dict):
        raise ConfigurationError("office_links", "此项必须为映射。")
    validate_office_links(config, control_enabled=control_enabled)
    if not config.get("office_links.enabled", False):
        return
    key_field = "office_links.fernet_key"
    key = config.get(key_field)
    if key in (secret_key, config.get("mfa.totp.fernet_key")):
        raise ConfigurationError(key_field, "请为办公账号关联使用独立的 Fernet 密钥。")
    for realm in config.realm_names():
        with use_realm(realm, config=config):
            if key == config.get("recovery.personal_contact_fernet_key"):
                raise ConfigurationError(key_field, "请为办公账号关联使用独立的 Fernet 密钥。")


def _validate_recovery(config, control_enabled, secret_key, origin, email, mock_enabled):
    personal = _bool(config, "recovery.allow_personal_contacts", False)
    if personal:
        if not control_enabled:
            raise ConfigurationError("recovery.allow_personal_contacts", "允许个人联系方式需要 control.enabled")
        personal_key = config.get("recovery.personal_contact_fernet_key")
        if personal_key and personal_key in (secret_key, config.get("mfa.totp.fernet_key")):
            raise ConfigurationError("recovery.personal_contact_fernet_key", "请使用独立的个人联系方式加密密钥")
        from apps.password_manager.contacts import validate_personal_contact_configuration

        validate_personal_contact_configuration(config, control_enabled=control_enabled)

    for operation in ("reset", "unlock"):
        field = f"recovery.{operation}"
        methods = {method for group in recovery_policy(operation, config=config) for method in group}
        if not methods:
            continue
        if config.get("cache.backend", "memory").lower() not in ("memory", "redis"):
            raise ConfigurationError(field, "账号找回需要支持原子操作的 Redis 或单进程内存缓存")
        if "totp" in methods:
            _validate_totp(config, control_enabled, secret_key, field)
        if methods.intersection(("recovery_code", "passkey")) and not control_enabled:
            raise ConfigurationError(field, "恢复码和 Passkey 需要 control.enabled")
        if "passkey" in methods:
            passkey_rp_id(origin)

        for channel in ("email", "sms"):
            if channel not in methods:
                continue
            if mock_enabled:
                if not configured_mock_channel(config, channel, config.current_realm()):
                    raise ConfigurationError(
                        field,
                        f"启用 Mock 时，{channel} 找回需要允许本域，并启用相应的模拟渠道和收件箱",
                    )
                continue
            attr_field = f"recovery.directory.{channel}_attribute"
            attribute = _text(config, attr_field)
            if attribute and not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,63}", attribute):
                raise ConfigurationError(attr_field, "填写受管理员管理的有效 LDAP 属性名")
            if not attribute and not (personal and config.get("ldap.type", "ad") == "ad"):
                raise ConfigurationError(attr_field, "填写受管理员管理的目录属性或启用已验证的个人联系方式")
            if channel == "sms":
                validate_sms_provider(config, 'recovery')
                if personal and config.get("ldap.type", "ad") == "ad":
                    validate_sms_provider(config, 'contact_notice')
            elif email["EMAIL_PORT"] > 65535 or bool(email["EMAIL_HOST_USER"]) != bool(email["EMAIL_HOST_PASSWORD"]):
                raise ConfigurationError("notifications.email", "检查 SMTP 端口及成对配置的账号和密码")


def _feature_settings(config, control_enabled, secret_key):
    approvals_enabled = _bool(config, "approvals.enabled", False)
    operations = _strings(config, "approvals.operations", ["reset", "unlock"])
    ttl_seconds = _int(config, "approvals.ttl_seconds", 900, minimum=60)
    approval_realms = None
    if "realms" in config.get_dict("approvals"):
        configured = _strings(config, "approvals.realms", [])
        if not configured or len(set(configured)) != len(configured) or set(configured) - set(config.realm_names()):
            raise ConfigurationError("approvals.realms", "请填写至少一个已配置的目录域，且不得重复")
        approval_realms = tuple(configured)
    if approvals_enabled:
        if not control_enabled:
            raise ConfigurationError("approvals.enabled", "启用审批需要 control.enabled")
        if not operations or set(operations) - {"reset", "unlock"} or len(set(operations)) != len(operations):
            raise ConfigurationError("approvals.operations", "请选择一个或两个不同的操作 reset、unlock")
        if ttl_seconds > 3600:
            raise ConfigurationError("approvals.ttl_seconds", "审批时限必须在 60 到 3600 秒之间")

    if _bool(config, "mfa.email.enabled", False):
        length_field = "mfa.email.code.length"
        if _int(config, length_field, 6, minimum=6) > 12:
            raise ConfigurationError(length_field, "验证码位数必须在 6 到 12 之间")
        for field, default in (
            ("code.expire_seconds", 300), ("rate_limiting.same_email_interval", 60),
            ("rate_limiting.same_email_daily_limit", 10), ("rate_limiting.verify_max_attempts", 5),
        ):
            _int(config, f"mfa.email.{field}", default)

    if _bool(config, "mfa.totp.enabled", False):
        _validate_totp(config, control_enabled, secret_key, "mfa.totp.enabled")
    return {
        "APPROVALS_ENABLED": approvals_enabled,
        "APPROVAL_OPERATIONS": operations,
        "APPROVAL_TTL_SECONDS": ttl_seconds,
        "APPROVAL_REALMS": approval_realms,
    }


def _monitoring(config):
    prefix = "monitoring.metrics"
    enabled = _bool(config, f"{prefix}.enabled", False)
    token = _text(config, f"{prefix}.token")
    if enabled and (len(token) < 32 or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token)):
        raise ConfigurationError(f"{prefix}.token", "请设置至少 32 字符且符合 Bearer 格式的指标访问令牌")
    return {"METRICS_ENABLED": enabled, "METRICS_TOKEN": token}


def build_runtime_settings(config, environ):
    from utils.config.extensions import validate_config_extensions

    validate_config_extensions(config)
    validate_branding(config)
    minimum_password_length = _int(config, "password_policy.min_length", 8)
    if _int(config, "password_policy.max_length", 30) < minimum_password_length:
        raise ConfigurationError("password_policy.max_length", "最长密码长度不能小于最短密码长度")
    PasswordValidator(PasswordPolicy.from_config(config))
    mock_namespace = mock_cache_namespace(config, environ)
    production = environ.get("APP_ENV") != "dev"
    secret_key = _text(config, "app.secret_key", required=True)
    if len(secret_key) < 32 or len(set(secret_key)) < 5:
        raise ConfigurationError("app.secret_key", "Django 密钥至少需要 32 个字符和 5 种不同的字符")
    debug = _bool(config, "app.debug", not production)
    _bool(config, "app.auto_redirect_in_office_clients", True)
    if production and debug:
        raise ConfigurationError("app.debug", "生产环境必须关闭调试模式")

    origin = _public_origin(config, production)
    secure_cookies = production or origin.startswith("https://")
    trust_proxy = _bool(config, "app.trust_proxy_headers", False, from_env=True)
    ldap_modes = _validate_realms(config, production)

    session_timeout = _int(config, "auth.session_timeout", 300)
    max_lifetime = _int(config, "security.session.max_lifetime", 300)
    absolute_timeout = _int(config, "security.session.absolute_timeout", 1800)
    _int(config, "security.oauth_code.code_ttl", 600)

    if production and not _bool(config, "security.rate_limiting.enabled", True):
        raise ConfigurationError("security.rate_limiting.enabled", "生产环境必须启用限流")
    if _bool(config, "sms.enabled", False):
        # Match DeliveryCodeManager before accepting a configuration for live use.
        for key, default in (
            ("code.length", 6), ("code.expire_seconds", 300),
            ("rate_limiting.same_mobile_interval", 60), ("rate_limiting.same_mobile_daily_limit", 10),
            ("rate_limiting.verify_max_attempts", 5),
        ):
            _int(config, f"sms.{key}", default)
        if config.get("sms.code.code_type", "numeric") not in ("numeric", "alphanumeric"):
            raise ConfigurationError("sms.code.code_type", "请选择 numeric 或 alphanumeric")
        legacy_dev_provider = not production and is_legacy_sms_provider(config.get("sms.provider", "mock"))
        if not legacy_dev_provider:
            validate_sms_provider(config, 'verification')

    cached_settings = _cache(config, production, environ)
    schedule_config(config)
    if mock_namespace is not None:
        for cache_settings in cached_settings["CACHES"].values():
            cache_settings["KEY_PREFIX"] = f"{cache_settings.get('KEY_PREFIX', '')}:{mock_namespace}"
    control_settings = _control_settings(config, environ, cached_settings["DATABASES"])
    _validate_office_links(config, control_settings["CONTROL_ENABLED"], secret_key)
    expiry = expiry_policy(config)
    email_settings = _notifications(config, expiry_days=expiry["days"])
    for realm in config.realm_names():
        with use_realm(realm, config=config):
            validate_expiry_sms(config, expired_days=expiry["expired_days"])
            try:
                _validate_recovery(
                    config, control_settings["CONTROL_ENABLED"], secret_key, origin, email_settings,
                    mock_enabled=mock_namespace is not None,
                )
            except ConfigurationError as error:
                raise config.realm_error(realm, error) from None
    _validate_notification_realms(config, control_settings["CONTROL_ENABLED"])

    return {
        "DEBUG": debug,
        "SECRET_KEY": secret_key,
        "ALLOWED_HOSTS": _hosts(config, origin),
        "PUBLIC_ORIGIN": origin,
        "CSRF_TRUSTED_ORIGINS": [origin] if origin else [],
        "TRUST_PROXY_HEADERS": trust_proxy,
        "USE_X_FORWARDED_HOST": False,
        "SECURE_PROXY_SSL_HEADER": ("HTTP_X_FORWARDED_PROTO", "https") if trust_proxy else None,
        "SECURE_SSL_REDIRECT": production,
        "SECURE_REDIRECT_EXEMPT": [r"^metrics$"],
        "SECURE_REFERRER_POLICY": "same-origin",
        "SESSION_COOKIE_SECURE": secure_cookies,
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "CSRF_COOKIE_SECURE": secure_cookies,
        "CSRF_COOKIE_HTTPONLY": True,
        "CSRF_COOKIE_SAMESITE": "Lax",
        "SESSION_ENGINE": "django.contrib.sessions.backends.cache",
        "SESSION_COOKIE_AGE": min(session_timeout, max_lifetime, absolute_timeout),
        "SESSION_EXPIRE_AT_BROWSER_CLOSE": _bool(config, "auth.session_expire_at_browser_close", True),
        "SESSION_SAVE_EVERY_REQUEST": False,
        "LDAP_STARTUP_CHECK_MODE": next(iter(ldap_modes.values())),
        "LDAP_STARTUP_CHECK_MODES": ldap_modes if config.has_realms else {},
        "MOCK_ENABLED": mock_namespace is not None,
        "SMS_LEGACY_DEV_PROVIDERS": not production,
        **cached_settings,
        **control_settings,
        **_feature_settings(config, control_settings["CONTROL_ENABLED"], secret_key),
        **email_settings,
        **_monitoring(config),
    }
