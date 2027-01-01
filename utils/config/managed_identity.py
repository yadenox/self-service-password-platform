import re
from dataclasses import replace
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
from utils.config.schema_catalog import catalog_paths, field_from_schema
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


def _directory_dn(value):
    return not value or bool(parse_dn(value, strip=True))


def _directory_dn_template(value):
    return not value or ('{username}' in value and _directory_dn(value.replace('{username}', 'sample')))


def _directory_tls_version(value):
    return value.upper() in ('', 'TLSV1', 'TLSV1.1', 'TLSV1.2')


def _adapter_fields(supported, paths, prefix, group):
    from utils.ldap.factory import LDAPFactory

    for name in supported:
        schema_name = name if name in ('ad', 'openldap') else 'openldap'
        schema_prefix = f'ldap.{schema_name}.'
        for path in paths:
            if not path.startswith(schema_prefix):
                continue
            suffix = path.removeprefix(schema_prefix)
            if name != schema_name and suffix != 'authentication' and not suffix.startswith('tls.'):
                continue
            options = {} if name == schema_name else {'_data_schema': None, '_ui_schema': None}
            if suffix == 'authentication':
                options['default'] = LDAPFactory.adapter_type(name).authentication_methods[-1]
            elif suffix == 'tls.version':
                options['validator'] = _directory_tls_version
            yield field_from_schema(path, instance_path=f'{prefix}ldap.{name}.{suffix}', group=group, **options)
        extension = LDAPFactory.configuration_extension(name)
        if extension is not None:
            yield from extension_fields(
                f'{prefix}ldap.{name}', extension, extension.fields + extension.realm_fields,
                group_label=group, yaml_first=name not in ('ad', 'openldap'),
            )


def _directory_fields(baseline, prefix, group):
    from utils.ldap.factory import LDAPFactory

    supported = LDAPFactory.get_supported_types()
    approved = managed_targets(baseline, prefix=prefix)
    paths = catalog_paths('ldap')
    adapter_prefixes = ('ldap.ad.', 'ldap.openldap.')
    omitted = {'ldap.managed_targets'}
    if not any(LDAPFactory.adapter_type(name).requires_domain for name in supported):
        omitted.add('ldap.domain')
    if 'openldap' not in supported:
        omitted.add('ldap.groups_base_dn')
    validators = {
        'ldap.host': _public_endpoint,
        'ldap.base_dn': _directory_dn,
        'ldap.groups_base_dn': _directory_dn,
        'ldap.search_filter': _search_filter,
        'ldap.user_dn_template': _directory_dn_template,
    }
    for path in paths:
        if path in omitted or path.startswith(adapter_prefixes):
            continue
        options = {}
        validator = validators.get(path)
        if path == 'ldap.type':
            options['choices'] = tuple((name, name) for name in supported)
        elif path.startswith('ldap.scope.'):
            deployed = tuple(baseline.get(path, []))
            validator = partial(_scope_allowed, field=path.removeprefix('ldap.scope.'), deployed=deployed)
            if deployed:
                options['help_text'] = '保留部署时的范围限制。'
        elif path in ('ldap.security.protected_users', 'ldap.security.protected_groups'):
            validator = partial(_protect_deployed_entries, protected=tuple(baseline.get(path, [])),
                                validate_dn=path.endswith('protected_groups'))
        elif path == 'ldap.login_password':
            yield from _adapter_fields(supported, paths, prefix, group)
            if approved:
                yield field_from_schema('ldap.managed_targets', instance_path=f'{prefix}ldap.managed_targets',
                                        group=group, validator=lambda value: isinstance(value, list))
        field = field_from_schema(path, instance_path=prefix + path, group=group, validator=validator, **options)
        if path == 'ldap.host' and approved:
            field = replace(field, help_text=field.help_text + '连接组合须符合下方白名单。')
        yield field


def _provider_field(paths, path, prefix, label, **options):
    if path in paths:
        return field_from_schema(path, instance_path=prefix + path, **options)
    return ManagedField(prefix + path, label, **options)


def _provider_fields(baseline, prefix, label):
    extensions = provider_extensions('oauth')
    allowed = tuple(provider for provider in OAuthFactory.login_providers()
                    if provider in extensions or deployment_provider_pinned(baseline, provider))
    legacy_provider = baseline.to_dict().get('auth', {}).get('provider') if not prefix else None
    group = f'{label} · 认证入口'
    auth_prefix = prefix or 'auth.'
    yield field_from_schema(
        'auth.directory_login', instance_path=f'{auth_prefix}directory_login', group=group,
        default=baseline.directory_login_enabled(),
    )
    providers = field_from_schema(
        'auth.providers', instance_path=f'{auth_prefix}providers', group=group,
        default=baseline.enabled_providers(),
        choices=tuple((provider, OAuthFactory.login_label(provider, admin=True)) for provider in allowed),
        validator=partial(_provider_selection, allowed=allowed, legacy_provider=legacy_provider),
    )
    if legacy_provider:
        providers = replace(providers, help_text=providers.help_text + '移除旧 auth.provider 配置后可选空列表。')
    yield providers

    for provider, extension in extensions.items():
        login = OAuthFactory.login_for(provider)
        if login is None or not isinstance(extension, LoginCredentials):
            continue
        provider_key = f'oauth_providers.{provider}'
        try:
            paths = catalog_paths(provider_key)
        except KeyError:
            paths = ()
        group = f'{label} · {extension.label}'
        for field in login.required:
            if not field.application_id:
                continue
            path = f'{provider_key}.{field.name}'
            kind = 'integer' if type(baseline.get(path)) is int else 'text'
            if path in paths:
                yield field_from_schema(path, instance_path=prefix + path, kind=kind, group=group,
                                        validator=field.configured)
            else:
                yield ManagedField(prefix + path, field.label, kind=kind, group=group,
                                   help_text='更换应用时须同时填写新密钥。', validator=field.configured)
        yield from extension_fields(prefix + provider_key, extension, extension.realm_fields, group_label=group)
        if login.mapping_label:
            # This adapter has its own verified identity source and ignores generic mappings.
            continue
        mapping = f'oauth.user_identifier_mapping.{provider}'
        yield _provider_field(paths, f'{mapping}.primary', prefix, '目录身份匹配字段', group=group,
                              default=baseline.get(f'{mapping}.primary', 'email'), validator=_mapping_key)
        yield _provider_field(paths, f'{mapping}.fallback', prefix, '目录身份备用字段', kind='string_list', group=group,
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
    for path in catalog_paths('recovery'):
        if path in ('recovery.reset', 'recovery.unlock'):
            default, validator = [], _recovery_selection
        elif path.startswith('recovery.directory.'):
            default, validator = '', _recovery_directory_attribute
        else:
            default, validator = False, None
        yield field_from_schema(path, instance_path=prefix + path, group=group,
                                default=baseline.get(path, default), validator=validator)


def _recovery_directory_attribute(value):
    return not value or bool(re.fullmatch(r'[A-Za-z][A-Za-z0-9-]{0,63}', value))


def identity_fields(baseline):
    """Expose only declared identity scopes and their managed settings."""
    yield field_from_schema('oauth.home_url', validator=_public_endpoint)
    if baseline.get('app.allowed_hosts') is not None:
        yield field_from_schema('app.allowed_hosts')
    yield field_from_schema('oauth.redirect_url_prefix')

    for realm in baseline.realm_names():
        prefix = f'realms.{realm}.' if baseline.has_realms else ''
        label = f'目录域 {realm}' if prefix else '默认目录'
        if prefix:
            yield field_from_schema('label', instance_path=f'{prefix}label', group=label, default=realm)
        with use_realm(realm, config=baseline):
            fields = (
                *_directory_fields(baseline, prefix, f'{label} · 连接设置'),
                *_provider_fields(baseline, prefix, label),
                *_recovery_fields(baseline, prefix, f'{label} · 账号找回'),
            )
        yield from fields
