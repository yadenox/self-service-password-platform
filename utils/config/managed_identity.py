import re
from functools import partial
from types import SimpleNamespace
from urllib.parse import urlsplit

from ldap3.core.exceptions import LDAPInvalidDnError
from ldap3.utils.dn import parse_dn

from utils.config.config_manager import ConfigurationError
from utils.config.directory_targets import managed_targets
from utils.config.extensions import LoginCredentials, extension_fields, provider_extensions
from utils.config.managed import ManagedField
from utils.config.realms import use_realm
from utils.config.recovery import recovery_policy
from utils.oauth import OAuthFactory


def _public_endpoint(value):
    try:
        url = urlsplit(value if '://' in value else f'//{value}')
    except ValueError:
        return False
    return url.username is None and url.password is None and not url.query and not url.fragment


def deployment_provider_pinned(baseline, provider):
    """Return whether the active realm has deployed this provider's identifiers."""
    login = OAuthFactory.login_for(provider)
    if login is None:
        return False
    prefix = f'oauth_providers.{provider}'
    identifiers = [field for field in login.required if field.application_id]
    return bool(identifiers) and all(
        field.configured(baseline.get(f'{prefix}.{field.name}')) for field in identifiers
    )


def provider_registered(baseline, provider):
    return provider in provider_extensions('oauth') or deployment_provider_pinned(baseline, provider)


def _provider_selection(values, *, allowed, legacy_provider):
    return set(values).issubset(allowed) and (bool(values) or not legacy_provider)


def _recovery_selection(value):
    try:
        recovery_policy('reset', config=SimpleNamespace(get=lambda _field, _default: value))
    except ConfigurationError:
        return False
    return True


def _protect_deployed_entries(values, *, protected, validate_dn=False):
    if not set(protected).issubset(values):
        return False
    if validate_dn:
        try:
            for value in values:
                parse_dn(value, strip=True)
        except LDAPInvalidDnError:
            return False
    return True


def _scope_allowed(value, *, field, deployed):
    from utils.config.ldap_scope import dn_is_within

    # The base DN and directory type may change in this same draft.
    if field == 'excluded_ous':
        return set(value).issuperset(deployed)
    if not deployed:
        return True
    if field == 'allowed_groups':
        return bool(value) and set(value).issubset(deployed)
    return bool(value) and all(any(dn_is_within(ou, parent) for parent in deployed) for ou in value)


def _search_filter(value):
    from ldap3.operation.search import parse_filter

    if value:
        sample = value.replace('{}', 'sample').replace('{0}', 'sample').replace('{username}', 'sample')
        parse_filter(sample, None, False, True, None, False)
    return True


def _directory_fields(baseline, prefix, group):
    from utils.ldap.factory import LDAPFactory

    supported = LDAPFactory.get_supported_types()
    approved = managed_targets(baseline, prefix=prefix)
    directory_fields = [
        ('type', '目录类型', 'choice', 'ad'),
        ('host', '主目录地址', 'text', ''),
        ('port', '目录端口', 'integer', 636),
        ('read_hosts', '只读副本', 'string_list', []),
        ('base_dn', '员工查询及操作基准 DN', 'text', ''),
        ('scope.allowed_ous', '允许的员工 OU', 'string_list', []),
        ('scope.excluded_ous', '排除的员工 OU', 'string_list', []),
        ('scope.allowed_groups', '允许的员工组', 'string_list', []),
        ('search_filter', '员工查询过滤器', 'text', ''),
        ('user_dn_template', '员工 DN 核对模板', 'text', ''),
        ('login_user', '服务账号', 'text', ''),
        ('use_ssl', '使用 LDAPS', 'boolean', True),
        ('security.validate_permissions_on_startup', '启动时验证服务账号权限', 'boolean', True),
        ('security.validation_mode', '启动权限验证模式', 'text', None),
        ('security.service_account_base_dn', '服务账号查询基准 DN', 'text', ''),
    ]
    if any(LDAPFactory.adapter_type(name).requires_domain for name in supported):
        directory_fields.append(('domain', '目录域名', 'text', ''))
    if 'openldap' in supported:
        directory_fields.append(('groups_base_dn', '组查询基准 DN', 'text', ''))
    for ldap_type in supported:
        adapter = LDAPFactory.adapter_type(ldap_type)
        if ldap_type == 'ad':
            directory_fields.append(('ad.channel_binding', 'NTLM 通道绑定', 'text', 'auto'))
        directory_fields.extend((
            (f'{ldap_type}.authentication', '目录绑定方式', 'text', adapter.authentication_methods[-1]),
            (f'{ldap_type}.tls.validate', '目录证书验证', 'text', 'required'),
            (f'{ldap_type}.tls.validate_hostname', '验证目录主机名', 'boolean', True),
            (f'{ldap_type}.tls.ca_certs_file', '目录 CA 文件', 'text', ''),
            (f'{ldap_type}.tls.ca_certs_path', '目录 CA 目录', 'text', ''),
            (f'{ldap_type}.tls.version', '目录 TLS 版本', 'text', ''),
        ))
    hints = {
        'host': '仅填主机名或 IP。' + ('连接组合须符合下方白名单。' if approved else ''),
        'login_user': '切换目录或服务账号时，请在下方更新密码。',
        'security.validation_mode': 'strict、warning 或 disabled，生产环境须使用 strict。',
        'ad.channel_binding': 'auto、required 或 disabled。',
        'user_dn_template': '使用 {username} 代表登录名，留空不校对。',
    }
    for field, label, kind, default in directory_fields:
        validator = _public_endpoint if field == 'host' else None
        help_text = hints.get(field, '')
        if field.startswith('scope.'):
            deployed = tuple(baseline.get(f'ldap.{field}', []))
            validator = partial(_scope_allowed, field=field.split('.')[1], deployed=deployed)
            if deployed:
                help_text = '保留部署时的范围限制。'
        if field in ('base_dn', 'groups_base_dn'):
            validator = lambda value: not value or bool(parse_dn(value, strip=True))
        if field == 'search_filter':
            validator = _search_filter
        if field == 'user_dn_template':
            validator = lambda value: not value or (
                '{username}' in value and bool(parse_dn(value.replace('{username}', 'sample'), strip=True))
            )
        if field.endswith('.tls.version'):
            validator = lambda value: value.upper() in ('', 'TLSV1', 'TLSV1.1', 'TLSV1.2')
        bounds = {'min_value': 1, 'max_value': 65535} if field == 'port' else {}
        choices = tuple((name, name) for name in supported) if field == 'type' else ()
        yield ManagedField(f'{prefix}ldap.{field}', label, kind=kind, group=group, default=default, choices=choices,
                           validator=validator, help_text=help_text, **bounds)
    if approved:
        yield ManagedField(f'{prefix}ldap.managed_targets', '部署批准的目录连接组合', kind='json', group=group,
                           default=[], read_only=True, validator=lambda value: isinstance(value, list),
                           help_text='原部署目标也可使用。按部署配置填写只读副本的顺序。')

    yield ManagedField(
        f'{prefix}ldap.login_password', '替换服务账号密码', group=group, secret=True, max_length=4096,
        help_text='切换连接目标时请填写新目标的服务账号密码。',
    )
    for field, label, default in (
        ('connection_timeout', '连接超时（秒）', 10), ('response_timeout', '响应超时（秒）', 30),
    ):
        yield ManagedField(
            f'{prefix}ldap.{field}', label, kind='integer', group=group,
            default=default, min_value=1, max_value=300,
        )
    for field, label in (('protected_users', '受保护用户'), ('protected_groups', '受保护组 DN')):
        path = f'ldap.security.{field}'
        yield ManagedField(
            f'{prefix}{path}', label, kind='string_list', group=group, default=[],
            preserve_whitespace=True,
            validator=partial(_protect_deployed_entries, protected=tuple(baseline.get(path, [])),
                              validate_dn=field == 'protected_groups'),
            help_text='可补充保护项。部署配置中已有的条目需要保留。',
        )


def _provider_fields(baseline, prefix, label):
    extensions = provider_extensions('oauth')
    allowed = tuple(provider for provider in OAuthFactory.login_providers()
                    if provider in extensions or deployment_provider_pinned(baseline, provider))
    legacy_provider = baseline.to_dict().get('auth', {}).get('provider') if not prefix else None
    group = f'{label} · 认证入口'
    auth_prefix = prefix or 'auth.'
    yield ManagedField(
        f'{auth_prefix}directory_login', '使用目录账号登录', kind='boolean', group=group,
        default=baseline.directory_login_enabled(),
    )
    yield ManagedField(
        f'{auth_prefix}providers', '外部认证入口', kind='choices', group=group,
        default=baseline.enabled_providers(),
        choices=tuple((provider, OAuthFactory.login_label(provider, admin=True)) for provider in allowed),
        validator=partial(_provider_selection, allowed=allowed, legacy_provider=legacy_provider),
        help_text=('先补齐平台配置和凭据，再启用入口。移除旧 auth.provider 配置后可选空列表。'
                   if legacy_provider else '先补齐平台配置和凭据，再启用入口。'),
    )

    for provider, extension in extensions.items():
        login = OAuthFactory.login_for(provider)
        if login is None or not isinstance(extension, LoginCredentials):
            continue
        provider_key = f'oauth_providers.{provider}'
        group = f'{label} · {extension.label}'
        for field in login.required:
            if not field.application_id:
                continue
            path = f'{provider_key}.{field.name}'
            kind = 'integer' if type(baseline.get(path)) is int else 'text'
            yield ManagedField(f'{prefix}{path}', field.label, kind=kind, group=group,
                               help_text='更换应用时须同时填写新密钥。', validator=field.configured)
        yield from extension_fields(prefix + provider_key, extension, extension.realm_fields, group_label=group)
        if login.mapping_label:
            # This adapter has its own verified identity source and ignores generic mappings.
            continue
        mapping = f'oauth.user_identifier_mapping.{provider}'
        yield ManagedField(f'{prefix}{mapping}.primary', '目录身份匹配字段', group=group,
                           default=baseline.get(f'{mapping}.primary', 'email'), validator=_mapping_key)
        yield ManagedField(f'{prefix}{mapping}.fallback', '目录身份备用字段', kind='string_list', group=group,
                           default=baseline.get(f'{mapping}.fallback', []),
                           validator=lambda keys: len(set(keys)) == len(keys) and all(map(_mapping_key, keys)))


def _mapping_key(value):
    return bool(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]{0,127}', value))


def validate_managed_providers(baseline, config, paths):
    for realm in baseline.realm_names():
        prefix = f'realms.{realm}.' if baseline.has_realms else ''
        selection = prefix + ('providers' if prefix else 'auth.providers')
        with use_realm(realm, config=config):
            for name in OAuthFactory.login_providers():
                login = OAuthFactory.login_for(name)
                section = prefix + f'oauth_providers.{name}.'
                mapping = prefix + f'oauth.user_identifier_mapping.{name}.'
                edited = any(path.startswith(section) for path in paths)
                if login.validate_managed and (edited or any(path.startswith(mapping) for path in paths)):
                    login.validate_managed(baseline, config, prefix)
                if name in config.enabled_providers() and (edited or selection in paths):
                    login.validate_config(config, name)


def _recovery_fields(baseline, prefix, group):
    for operation, label in (('reset', '密码重置验证'), ('unlock', '账号解锁验证')):
        path = f'recovery.{operation}'
        yield ManagedField(
            f'{prefix}{path}', label, kind='json', group=group,
            editor='recovery_policy',
            default=baseline.get(path, []), validator=_recovery_selection,
            help_text='同组方式需全部通过，可设置多个备选组。空列表关闭该操作的独立找回。',
        )
    for path, label, kind, default in (
        ('recovery.allow_personal_contacts', '允许已验证的个人联系方式', 'boolean', False),
        ('recovery.directory.email_attribute', '目录找回邮箱属性', 'text', ''),
        ('recovery.directory.sms_attribute', '目录找回手机属性', 'text', ''),
    ):
        yield ManagedField(f'{prefix}{path}', label, kind=kind, group=group,
                           default=baseline.get(path, default),
                           validator=(lambda v: not v or bool(re.fullmatch(r'[A-Za-z][A-Za-z0-9-]{0,63}', v)))
                           if kind == 'text' else None)


def identity_fields(baseline):
    """Expose only declared identity scopes and their managed settings."""
    yield ManagedField('oauth.home_url', '应用公开来源', group='站点地址与回调', validator=_public_endpoint)
    if baseline.get('app.allowed_hosts') is not None:
        yield ManagedField('app.allowed_hosts', '允许的站点主机名', 'string_list', '站点地址与回调',
                           help_text='须包含公开来源的主机名，不含端口。')
    yield ManagedField('oauth.redirect_url_prefix', '外部认证回调路径', 'choice', '站点地址与回调',
                       choices=(('/resetPassword', '重置密码'), ('/unlockAccount', '解锁账号')),
                       default='/resetPassword')

    for realm in baseline.realm_names():
        prefix = f'realms.{realm}.' if baseline.has_realms else ''
        label = f'目录域 {realm}' if prefix else '默认目录'
        if prefix:
            yield ManagedField(f'{prefix}label', '显示名称', group=label, max_length=80, default=realm)
        with use_realm(realm, config=baseline):
            fields = (
                *_directory_fields(baseline, prefix, f'{label} · 连接设置'),
                *_provider_fields(baseline, prefix, label),
                *_recovery_fields(baseline, prefix, f'{label} · 账号找回'),
            )
        yield from fields
