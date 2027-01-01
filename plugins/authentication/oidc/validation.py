import re
import ssl
from pathlib import Path
from urllib.parse import urlsplit

from utils.config.config_manager import ConfigurationError
from utils.config.django_defaults import BASE_DIR
from utils.config.schema_runtime import canonical_host, read_strings, read_text
from utils.oauth.oidc_protocol import parse_oidc_backchannel_origin


def validate_oidc(config):
    prefix = "oauth_providers.oidc"
    issuer = read_text(config, f"{prefix}.issuer", required=True)
    try:
        url = urlsplit(issuer)
        if (
            url.scheme != "https" or not url.hostname or url.port == 0
            or url.username is not None or url.password is not None
            or "?" in issuer or "#" in issuer or any(character.isspace() for character in issuer)
        ):
            raise ValueError
        canonical_host(url.hostname)
    except ValueError:
        raise ConfigurationError(f"{prefix}.issuer", "此项必须为 HTTPS URL，且不得包含凭据、查询参数或片段") from None

    backchannel_field = f"{prefix}.backchannel_origin"
    backchannel = read_text(config, backchannel_field)
    if backchannel:
        try:
            parse_oidc_backchannel_origin(backchannel)
        except ValueError:
            raise ConfigurationError(backchannel_field, "此项必须为 HTTPS 来源，只包含主机名和可选端口") from None

    ca_field = f"{prefix}.ca_certs_file"
    ca_file = read_text(config, ca_field)
    if ca_file:
        try:
            path = Path(BASE_DIR) / ca_file
            if not path.is_file():
                raise ValueError
            ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cafile=str(path))
        except (OSError, ValueError):
            raise ConfigurationError(ca_field, "无法读取 PEM 格式的 OIDC CA 证书") from None

    domains_field = f"{prefix}.allowed_email_domains"
    domains = read_strings(config, domains_field, [])
    if not domains or any(not re.fullmatch(r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", domain) for domain in domains):
        raise ConfigurationError(domains_field, "请填写至少一个完整邮箱域名")
    tenant_claim = read_text(config, f"{prefix}.tenant_claim")
    tenant_value = read_text(config, f"{prefix}.tenant_value")
    if bool(tenant_claim) != bool(tenant_value):
        raise ConfigurationError(f"{prefix}.tenant_claim", "tenant_claim 和 tenant_value 必须同时填写")
    method = read_text(config, f"{prefix}.token_endpoint_auth_method", "client_secret_basic")
    if method not in ("client_secret_basic", "client_secret_post"):
        raise ConfigurationError(f"{prefix}.token_endpoint_auth_method", "请选择 client_secret_basic 或 client_secret_post")
