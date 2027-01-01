import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from inspect import signature
from urllib.parse import urlencode, urlsplit

from utils.config.config_manager import ConfigurationError
from utils.config.extensions import LoginCredentials, is_deferred_callback


# The LDAP compatibility resolver accepts unprefixed tenant GUID/object GUID pairs only for Entra.
_UNPREFIXED_DIRECTORY_BINDING_OWNER = 'entra'


def office_client_marker_map():
    from utils.oauth.factory import OAuthFactory

    return OAuthFactory.office_client_marker_map()


class _OfficeProviders(Mapping):
    """Keep the legacy mapping import live as provider declarations are registered."""

    def __getitem__(self, key):
        return office_client_marker_map()[key]

    def __iter__(self):
        return iter(office_client_marker_map())

    def __len__(self):
        return len(office_client_marker_map())

    def copy(self):
        return office_client_marker_map()


OFFICE_PROVIDERS = _OfficeProviders()


class LoginDeclarationError(ValueError):
    """Static diagnostic for the settings page."""


def validate_client_marker_declaration(markers):
    if (not isinstance(markers, tuple)
            or not all(isinstance(marker, str) and re.fullmatch(r'[a-zA-Z0-9_.-]+', marker) for marker in markers)
            or len({marker.lower() for marker in markers}) != len(markers)):
        raise LoginDeclarationError('客户端标识格式错误或重复')


@dataclass(frozen=True)
class OAuthField:
    name: str
    label: str
    environment: str = ''
    application_id: bool = False
    kind: str = 'text'
    validator: Callable | None = None

    def configured(self, value):
        if self.kind == 'string_list':
            present = isinstance(value, list) and bool(value)
        elif self.kind == 'identifier' and type(value) is int:
            present = value > 0
        else:
            present = isinstance(value, str) and bool(value.strip())
        return present and (self.validator is None or bool(self.validator(value)))


def _exchange_code(provider, code, redirect_uri, exchange, issuer):
    return provider.get_user_detail(code, redirect_uri)


def valid_directory_binding_attribute(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9-]{0,63}', value) is not None


@dataclass(frozen=True, kw_only=True)
class OAuthLogin:
    """Declare the trusted adapter's configuration, browser flow and identity checks."""

    label: str
    required: tuple[OAuthField, ...]
    active: Callable
    authorize: Callable
    prepare: Callable | None = None
    exchange: Callable = _exchange_code
    accepts_exchange: Callable | None = None
    identifier: Callable | None = None
    map_username: Callable | None = None
    mapping_label: str = ''
    validate: Callable | None = None
    validate_schema: Callable | None = None
    admin_label: str = ''
    identity_fields: tuple[str, ...] = ()
    directory_binding_field: str | None = None
    directory_binding_namespace: str | None = None
    require_callback_entry: bool = True
    validate_in_development: bool = True
    # Lower priorities are displayed first. Empty client markers allow any browser.
    priority: int = 200
    client_markers: tuple[str, ...] = ()
    icon: str = 'identity'
    validate_managed: Callable | None = None
    # Check realm options even when login is disabled or development skips credentials.
    validate_realm_config: Callable | None = None
    protocol: str = 'oauth'

    def application_credentials(self, *secrets, targets, fields=()):
        """Bind write-only fields to a registered application's identifiers."""
        from utils.config.managed import ManagedField

        labels = {field.name: field.label for field in self.required if not field.application_id and field.kind == 'text'}
        identifiers = {field.name for field in self.required if field.application_id}
        if not identifiers or not isinstance(targets, tuple) or not identifiers.issubset(targets):
            raise LoginDeclarationError('凭据使用目标必须包含应用标识')
        if not secrets or any(name not in labels for name in secrets):
            raise LoginDeclarationError('应用凭据字段声明无效')
        if not isinstance(fields, tuple) or any(
            not isinstance(item, ManagedField) or item.secret or item.path.split('.')[0] in identifiers | set(secrets)
            for item in fields
        ):
            raise LoginDeclarationError('附加字段须为独立的非凭据配置项')
        return LoginCredentials(
            self.admin_label or self.label,
            realm_fields=fields + tuple(
                ManagedField(name, '替换应用密钥' if len(secrets) == 1 else labels[name],
                             secret=True, max_length=4096, required_on_target_change=True,
                             help_text='更换应用标识时请同时更新密钥。')
                for name in secrets
            ),
            credential_targets=targets,
        )

    def validate_declaration(self):
        def identifier(value):
            return isinstance(value, str) and re.fullmatch(r'[a-z][a-z0-9_-]*', value)

        if not isinstance(self.label, str) or not self.label.strip() or not self.label.isprintable():
            raise LoginDeclarationError('登录名称无效')
        if (not all(isinstance(s, str) and (not s or s.isprintable()) for s in (self.admin_label, self.mapping_label))
                or type(self.require_callback_entry) is not bool or type(self.validate_in_development) is not bool):
            raise LoginDeclarationError('登录选项格式无效')
        if type(self.priority) is not int or self.icon not in ('identity', 'account', 'shield'):
            raise LoginDeclarationError('登录优先级或图标无效')
        if self.protocol not in ('oauth', 'saml'):
            raise LoginDeclarationError('登录协议无效')
        validate_client_marker_declaration(self.client_markers)
        if (not isinstance(self.required, tuple)
                or not all(isinstance(field, OAuthField) and identifier(field.name)
                           and field.kind in ('text', 'identifier', 'string_list')
                           and isinstance(field.label, str) and field.label.strip()
                           and type(field.application_id) is bool for field in self.required)
                or len({field.name for field in self.required}) != len(self.required)
                or not isinstance(self.identity_fields, tuple) or not all(map(identifier, self.identity_fields))):
            raise LoginDeclarationError('应用字段声明无效')
        binding = self.directory_binding_field
        if binding is not None and (
            binding not in self.identity_fields or self.identifier is not None or self.map_username is not None
            or not any(field.name == binding and field.kind == 'text' and not field.application_id
                       for field in self.required)
        ):
            raise LoginDeclarationError('目录绑定属性须声明为独立的身份配置字段。')
        namespace = self.directory_binding_namespace
        if namespace is not None and (
            binding is None or not isinstance(namespace, str) or namespace == _UNPREFIXED_DIRECTORY_BINDING_OWNER
            or re.fullmatch(r'[a-z][a-z0-9_]{0,31}', namespace) is None
        ):
            raise LoginDeclarationError('目录联合标识命名空间无效。')
        for field in self.required:
            if field.validator is None:
                continue
            try:
                if is_deferred_callback(field.validator):
                    raise TypeError
                signature(field.validator).bind(None)
            except (TypeError, ValueError):
                raise LoginDeclarationError(f'{field.name} 的校验函数必须是可接收一个位置参数的同步函数') from None
        # Bind the exact positional calls used by the synchronous login flow, without running adapter code.
        for name, count in (('active', 1), ('authorize', 5), ('exchange', 5), ('prepare', 1),
                            ('accepts_exchange', 1), ('identifier', 3), ('map_username', 2), ('validate', 1),
                            ('validate_schema', 1),
                            ('validate_managed', 3), ('validate_realm_config', 1)):
            callback = getattr(self, name)
            if callback is None and name not in ('active', 'authorize', 'exchange'):
                continue
            try:
                if is_deferred_callback(callback):
                    raise TypeError
                signature(callback).bind(*([None] * count))
            except (TypeError, ValueError):
                raise LoginDeclarationError(f'{name} 必须是可接收 {count} 个位置参数的同步函数') from None

    def validate_directory_binding_owner(self, provider):
        if self.directory_binding_field is not None:
            owner = self.directory_binding_namespace or _UNPREFIXED_DIRECTORY_BINDING_OWNER
            if owner != provider:
                raise LoginDeclarationError('目录联合标识命名空间须与提供商一致。')

    def application(self, config, provider):
        keys = tuple(field.name for field in self.required if field.application_id) + self.identity_fields
        return {name: config.get(f'oauth_providers.{provider}.{name}') for name in keys}

    def validate_config(self, config, provider):
        section = f'oauth_providers.{provider}'
        for field in self.required:
            path = f'{section}.{field.name}'
            if not field.configured(config.get(path)):
                raise ConfigurationError(path, f'请填写{field.label}。')
        if self.validate_schema is not None:
            self.validate_schema(config)
        if self.validate is not None:
            self.validate(config)


def authorization_url(endpoint, **params):
    return f'{endpoint}?{urlencode(params)}'


def public_authorization_config(login_config, *, provider, label, redirect_uri, state):
    public_fields = ('authorization_url', 'app_id', 'corp_id', 'agent_id', 'scope', 'frontend')
    values = {key: login_config[key] for key in public_fields if key in login_config}
    url = values.get('authorization_url')
    if url is None:
        if values.get('frontend') != 'ding_sdk':
            raise ValueError('OAuth authorization URL missing')
    else:
        endpoint = urlsplit(url)
        if (endpoint.scheme not in ('https', 'http') or not endpoint.hostname or endpoint.username is not None
                or any(char.isspace() or ord(char) < 32 for char in url) or '\\' in url):
            raise ValueError('Invalid authorization URL')
    return {**values, 'provider_type': provider, 'provider_name': label, 'redirect_url': redirect_uri, 'state': state}
