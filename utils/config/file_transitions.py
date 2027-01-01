"""Protect deployment secrets when a management console edit changes their destinations."""

import os
from collections import defaultdict

from django.utils.translation import gettext
from django.views.decorators.debug import sensitive_variables

from utils.config.config_manager import ConfigManager, ConfigurationError, _ENV_REFERENCE, _replace_env_vars
from utils.config.directory_targets import _binding, _configured_target, managed_targets
from utils.config.extensions import provider_extensions
from utils.config.managed import extension_target_value, managed_fields, same_config_value
from utils.config.realms import use_realm
from utils.config.sms_provider_contracts import sms_setup_references
from utils.config.yaml_input import MAX_NATIVE_YAML_BYTES, ConfigYamlError, load_yaml_mapping


_ENVIRONMENT_FIELDS = {
    'app.secret_key': 'DJANGO_SECRET_KEY',
    'app.trust_proxy_headers': 'TRUST_PROXY_HEADERS',
    'cache.redis.url': 'REDIS_URL',
    'control.database.host': 'SSPP_DB_HOST',
    'control.database.name': 'SSPP_DB_NAME',
    'control.database.password': 'SSPP_DB_PASSWORD',
    'control.database.sslmode': 'SSPP_DB_SSLMODE',
    'control.database.sslrootcert': 'SSPP_DB_SSLROOTCERT',
    'control.database.user': 'SSPP_DB_USER',
    'ldap.ad.tls.ca_certs_file': 'LDAP_CA_CERTS_FILE',
    'ldap.login_password': 'LDAP_LOGIN_PASSWORD',
    'ldap.login_user': 'LDAP_LOGIN_USER',
    'ldap.openldap.tls.ca_certs_file': 'LDAP_CA_CERTS_FILE',
    'mfa.radius.secret': 'SSPP_RADIUS_SECRET',
    'mfa.totp.fernet_key': 'SSPP_TOTP_FERNET_KEY',
    'monitoring.metrics.token': 'SSPP_METRICS_TOKEN',
    'notifications.email.from_email': 'SMTP_FROM_EMAIL',
    'notifications.email.host': 'SMTP_HOST',
    'notifications.email.host_password': 'SMTP_PASSWORD',
    'notifications.email.host_user': 'SMTP_USER',
    'oauth.home_url': 'HOME_URL',
    'oauth_providers.oidc.ca_certs_file': 'OIDC_CA_CERTS_FILE',
    'office_links.fernet_key': 'SSPP_OFFICE_LINKS_FERNET_KEY',
    'recovery.directory.email_attribute': 'SSPP_RECOVERY_EMAIL_ATTRIBUTE',
    'recovery.directory.sms_attribute': 'SSPP_RECOVERY_SMS_ATTRIBUTE',
    'recovery.personal_contact_fernet_key': 'SSPP_PERSONAL_CONTACT_FERNET_KEY',
}


def _realm_relative(path):
    parts = path.split('.', 2)
    return parts[2] if len(parts) == 3 and parts[0] == 'realms' else path


def _trusted_environment_fields():
    from utils.oauth import OAuthFactory

    fields = dict(_ENVIRONMENT_FIELDS)
    for provider, login in OAuthFactory.login_providers().items():
        for field in login.required:
            if field.environment and field.kind != 'string_list':
                fields[f'oauth_providers.{provider}.{field.name}'] = field.environment
    for provider, extension in provider_extensions('sms').items():
        for path, (variable, _) in sms_setup_references(provider, extension).items():
            fields[f'sms.{provider}.{path}'] = variable
    return fields


@sensitive_variables()
def _reference_values(value, path=()):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _reference_values(item, (*path, key))
    elif isinstance(value, list):
        for item in value:
            # Reordering a list must not invalidate references deployed in the same field.
            yield from _reference_values(item, (*path, None))
    elif isinstance(value, str) and _ENV_REFERENCE.search(value):
        yield path, value


@sensitive_variables()
def _validate_environment(before, after):
    existing = defaultdict(set)
    for path, value in _reference_values(before):
        existing[path].update(match[0] for match in _ENV_REFERENCE.finditer(value))
    trusted = _trusted_environment_fields()
    for path, value in _reference_values(after):
        if all(match[0] in existing[path] for match in _ENV_REFERENCE.finditer(value)):
            continue
        parts = path
        if path[0] == 'realms' and len(path) > 2 and path[2] in ('ldap', 'oauth_providers', 'recovery'):
            parts = path[2:]
        # Keep key boundaries intact. A literal key containing a dot does not name a nested field.
        field = '.'.join(parts) if all(part is not None and '.' not in part for part in parts) else None
        match = _ENV_REFERENCE.fullmatch(value)
        if match is None or trusted.get(field) != match[1]:
            raise ConfigYamlError(gettext('新增环境变量引用须使用相应配置项支持的部署变量。其他引用请在部署端维护。'))


def _realm_paths(config):
    return {f'realms.{name}.' if config.has_realms else '': name for name in config.realm_names()}


@sensitive_variables()
def _validate_directory_targets(before, after):
    previous = _realm_paths(before)
    candidate = _realm_paths(after)
    for prefix in previous.keys() & candidate.keys():
        with use_realm(previous[prefix], config=before):
            approved = managed_targets(before, prefix=prefix)
            if not approved:
                continue
        with use_realm(candidate[prefix], config=after):
            target = _configured_target(after, field=prefix + 'ldap.host')
        if target not in approved:
            raise ConfigYamlError(gettext('请选择部署批准的主目录、端口和只读副本组合。'))


@sensitive_variables()
def _credential_bindings(config):
    from utils.config.django_runtime import ldap_authentication_method

    data = config.to_dict()
    for prefix, realm in _realm_paths(config).items():
        with use_realm(realm, config=config):
            password = config.get('ldap.login_password')
            if isinstance(password, str) and password.strip():
                kind = config.get('ldap.type', 'ad')
                auth = {f'{prefix}ldap.{kind}.authentication': ldap_authentication_method(config, ldap_type=kind)}
                target = _configured_target(config, field=prefix + 'ldap.host')
                binding = _binding(config, auth, prefix)
                yield prefix + 'ldap.login_password', password, [
                    target.host, target.port, list(target.read_hosts), *binding[3:],
                ]

    email = 'notifications.email.'
    tls = config.get(email + 'use_tls', False)
    ssl = config.get(email + 'use_ssl', False)
    yield email + 'host_password', config.get(email + 'host_password'), [
        config.get(email + 'host', 'localhost'), config.get(email + 'port', 465 if ssl else 587 if tls else 25),
        tls, ssl, config.get(email + 'host_user', ''),
    ]
    radius_host = config.get('mfa.radius.host')
    if radius_host:
        yield 'mfa.radius.secret', config.get('mfa.radius.secret'), [radius_host, config.get('mfa.radius.port', 1812)]

    fields = {item.path: item for item in managed_fields(config)}
    for path, item in fields.items():
        if not item.secret or not item.credential_targets:
            continue
        targets = item.credential_targets
        oidc_secret = _realm_relative(path) == 'oauth_providers.oidc.client_secret'
        if oidc_secret:
            targets = (*targets, path.removesuffix('client_secret') + 'ca_certs_file')
        credential = ConfigManager._lookup(data, path.split('.'), None)
        values = []
        for target in targets:
            value = extension_target_value(data, target, fields)
            if oidc_secret and target.endswith(('.ca_certs_file', '.backchannel_origin', '.tenant_claim', '.tenant_value')):
                value = value or ''
            if oidc_secret and target.endswith('.token_endpoint_auth_method') and value is None:
                value = 'client_secret_basic'
            values.append(value)
        yield path, credential, values


@sensitive_variables()
def _validate_credentials(before, after):
    previously_approved = defaultdict(list)
    for path, value, binding in _credential_bindings(before):
        if isinstance(value, str) and value.strip():
            previously_approved[(_realm_relative(path), value)].append(binding)
    for path, value, binding in _credential_bindings(after):
        if not isinstance(value, str) or not value.strip():
            continue
        approved = previously_approved.get((_realm_relative(path), value))
        if approved and not any(same_config_value(target, binding) for target in approved):
            raise ConfigYamlError(gettext('配置项 %(path)s 的凭据使用目标已变更，请同时替换凭据。') % {'path': path})


@sensitive_variables()
def validate_file_transition(source: str, candidate: str, *, restoring: bool = False) -> None:
    """Validate one management console edit without changing deployment files or contacting services."""
    source_raw = load_yaml_mapping(source, max_bytes=MAX_NATIVE_YAML_BYTES)
    candidate_raw = load_yaml_mapping(candidate, max_bytes=MAX_NATIVE_YAML_BYTES)
    if same_config_value(source_raw, candidate_raw):
        return

    for key, default in (('provider', 'radius'), ('providers', {})):
        path = ['mfa', 'radius', key]
        if not same_config_value(ConfigManager._lookup(source_raw, path, default),
                                 ConfigManager._lookup(candidate_raw, path, default)):
            raise ConfigYamlError(gettext('外部 OTP 服务商及其公开配置只能从部署端变更。'))

    if restoring:
        # Host backups can restore previously deployed destinations and references.
        return
    _validate_environment(source_raw, candidate_raw)
    before, after = ConfigManager(), ConfigManager()
    environ = dict(os.environ)
    before._config = _replace_env_vars(source_raw, environ)
    after._config = _replace_env_vars(candidate_raw, environ)
    try:
        _validate_directory_targets(before, after)
        _validate_credentials(before, after)
    except (ConfigurationError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
        raise ConfigYamlError(gettext('请检查当前和待提交文件的配置结构。')) from None
