import http.client
import inspect
import json
import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache
from itertools import chain
from logging import getLogger
from time import monotonic
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from django.views.decorators.debug import sensitive_variables

from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.extensions import _valid_field, discover_provider_classes, is_deferred_callback
from utils.config.realms import current_realm, use_realm

if TYPE_CHECKING:
    from utils.config.managed import ManagedField


_ATTR_NAME = re.compile(r'[A-Za-z][A-Za-z0-9-]{0,63}\Z')
_ACCESS_TOKEN = re.compile(r'[\x21-\x7e]{1,4096}\Z')
_FORBIDDEN_ATTRIBUTES = {
    'cn', 'displayname', 'uid', 'samaccountname', 'userprincipalname', 'mail', 'mobile',
    'telephonenumber', 'userpassword', 'unicodepwd', 'sambantpassword', 'sambalmpassword',
}
_FLAGS = {'operation': 'notifications.office.operations.enabled', 'expiry': 'notifications.office.expiry.enabled'}
_CAPABILITIES = _FLAGS.keys() | {'approval'}
_OAUTH_SCOPE_FIELDS = ('corp_id', 'agent_id', 'tenant_key', 'app_id', 'app_key')
MEMBER_ID = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.@-]{0,127}\Z')
_API_TIMEOUT = 5
_MAX_RESPONSE_BYTES = 64 * 1024
_MISSING = object()
logger = getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class OfficeMessageExtension:
    recipient_pattern: re.Pattern
    label: str = ''
    capabilities: frozenset[str] = frozenset()
    credential_fields: tuple['ManagedField', ...] = ()
    scope_fields: tuple[str, ...] = ()
    case_insensitive_recipient: bool = False
    default_priority: int = 100
    field_validators: dict = field(default_factory=dict)
    _recipient_field: 'ManagedField | None' = field(default=None, repr=False)
    _required_fields: frozenset[str] | None = field(default=None, repr=False)
    _oauth_credentials: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    _configuration_validator: Callable | None = field(default=None, repr=False)


class OfficeMessageAdapter(ABC):
    def __init__(self, credentials):
        self.credentials = credentials

    @abstractmethod
    def deliver(self, recipient, message):
        """Return (accepted, delivered, failed or unknown, normalized result code)."""

    def deliver_notice(self, recipient, message, *, notice):
        """Deliver a notification with its application-assigned template kind."""
        return self.deliver(recipient, message)


class OAuthOfficeMessageAdapter(OfficeMessageAdapter):
    """Use the realm's existing OAuth application for notifications."""

    def __init__(self, credentials):
        super().__init__(credentials)
        self._token = ''
        self._token_expiry = 0

    @classmethod
    def load_credentials(cls, config, provider):
        credentials = {}
        extension = cls.message_extension
        fields = extension._oauth_credentials or tuple((item.path, item.kind) for item in extension.credential_fields)
        for name, kind in fields:
            path = f'oauth_providers.{provider}.{name}'
            value = config.get(path)
            if kind == 'integer':
                if not re.fullmatch(r'[0-9]{1,20}', str(value)) or int(value) <= 0:
                    raise ConfigurationError(path, '应用 AgentId 必须为正整数')
                value = int(value)
            elif not isinstance(value, str) or not value.strip():
                raise ConfigurationError(path, '办公平台应用凭据缺失')
            credentials[name] = value
        for name in ('corp_id', 'tenant_key'):
            if name not in credentials and (value := config.get(f'oauth_providers.{provider}.{name}')):
                credentials[name] = value
        return credentials

    @abstractmethod
    def _request_token(self):
        """Return the provider's result code, access token and lifetime."""

    @abstractmethod
    def _send_text(self, recipient, message, token):
        """Send to one validated recipient and normalize the acknowledgement."""

    def _access_token(self):
        now = monotonic()
        if self._token and now < self._token_expiry:
            return self._token
        code, token, expiry = self._request_token()
        if not _is_success(code) or not isinstance(token, str) or not _ACCESS_TOKEN.fullmatch(token):
            raise OSError('Office notification token unavailable')
        self._token = token
        self._token_expiry = now + max(0, expiry - 60) if type(expiry) is int else now
        return token

    def send(self, recipient, message):
        return self._send_text(recipient, message, self._access_token())[0] == 'accepted'

    def deliver(self, recipient, message):
        try:
            token = self._access_token()
        except (OSError, ValueError, http.client.HTTPException):
            return 'failed', 'transport'
        try:
            return self._send_text(recipient, message, token)
        except (OSError, ValueError, http.client.HTTPException):
            return 'unknown', 'transport'


@lru_cache(maxsize=1)
def _office_registry():
    from utils.config.managed import ManagedField
    from utils.config.office_message_schema import office_message_schema
    from utils.config.schema_manifest import rejected_plugin_schemas
    from utils.plugins import Plugin, provider_classes

    found = {}
    rejected = {}

    def failed(name):
        rejected[name] = '无法导入模块或未找到唯一的实现类'

    plugins = tuple(provider_classes('notifications', OfficeMessageAdapter, failed))
    claimed = {name for name, _ in plugins} | rejected.keys()
    invalid_schemas = frozenset(rejected_plugin_schemas()) if plugins else ()
    legacy = discover_provider_classes('apps.password_manager.office_message_providers', OfficeMessageAdapter,
                                       on_error=failed, exclude=claimed)
    for name, adapter in chain(plugins, legacy):
        extension = vars(adapter).get('message_extension')
        plugin = vars(adapter).get('__plugin__')
        try:
            inspect.signature(adapter).bind({})
            inspect.signature(adapter.deliver).bind(None, '', '')
            inspect.signature(adapter.deliver_notice).bind(None, '', '', notice='expiry')
            if any(is_deferred_callback(callback) for callback in
                   (adapter.__init__, adapter.deliver, adapter.deliver_notice)):
                raise TypeError
        except (AttributeError, ValueError, TypeError):
            rejected[name] = '构造函数或消息发送方法不符合接口约定'
            continue
        if (name in {'email', 'sms', 'operations', 'expiry'} or len(name) > 32
                or not isinstance(extension, OfficeMessageExtension)
                or not isinstance(extension.recipient_pattern, re.Pattern)
                or not isinstance(extension.recipient_pattern.pattern, str)
                or type(extension.case_insensitive_recipient) is not bool
                or type(extension.default_priority) is not int or not 0 <= extension.default_priority <= 100):
            rejected[name] = '模块名称或收件人规则无效'
            continue
        shared_oauth = issubclass(adapter, OAuthOfficeMessageAdapter)
        if plugin is not None:
            try:
                if (not isinstance(plugin, Plugin) or plugin.id != name or plugin.kind != 'notifications'
                        or extension.capabilities and extension.capabilities != frozenset(plugin.capabilities)
                        or f'notifications/{name}' in invalid_schemas):
                    raise ValueError
                extension = office_message_schema(plugin, extension, shared_oauth=shared_oauth,
                                                  recipient_validator=_valid_recipient_attribute)
            except (Exception, SystemExit):
                rejected[name] = '办公消息插件配置声明无效'
                logger.warning('Invalid office message plugin configuration for %s', name)
                continue
        if (not isinstance(extension.label, str)
                or not extension.label.strip() or not extension.label.isprintable()
                or not isinstance(extension.capabilities, frozenset) or not extension.capabilities
                or extension.capabilities - _CAPABILITIES):
            rejected[name] = '模块名称、能力或字段声明无效'
            logger.warning('Invalid office message adapter declaration for %s', name)
            continue
        if 'approval' in extension.capabilities:
            try:
                if plugin is None or shared_oauth:
                    raise TypeError
                callback = adapter.deliver_approval
                inspect.signature(callback).bind(None, '', '', '', '')
                if is_deferred_callback(callback):
                    raise TypeError
            except (AttributeError, ValueError, TypeError):
                rejected[name] = '审批通知渠道须声明插件能力并实现同步审批消息接口'
                logger.warning('Invalid approval notification adapter for %s', name)
                continue
        if plugin is not None:
            if not all(_valid_field(item, ManagedField, category='notifications', allow_schema_json=True,
                                    allow_field_targets=True)
                       for item in (extension._recipient_field, *extension.credential_fields)):
                rejected[name] = '办公消息插件字段无效'
                continue
            adapter.message_extension = extension
        elif not _valid_legacy_fields(extension, ManagedField):
            rejected[name] = '凭据绑定范围或字段名称无效'
            logger.warning('Invalid office message credential scope for %s', name)
            continue
        found[name] = adapter
    return dict(sorted(found.items(), key=lambda item: (item[1].message_extension.default_priority, item[0]))), rejected


def _valid_legacy_fields(extension, field_class):
    if (not isinstance(extension.credential_fields, tuple) or not extension.credential_fields
            or not all(_valid_field(item, field_class, category='notifications') and '.' not in item.path
                       and item.path != 'recipient_attribute' for item in extension.credential_fields)
            or not isinstance(extension.scope_fields, tuple) or not extension.scope_fields):
        return False
    fields = {item.path for item in extension.credential_fields}
    public = {item.path for item in extension.credential_fields
              if not item.secret and item.kind in ('text', 'choice', 'integer')}
    return (len(fields) == len(extension.credential_fields)
            and all(isinstance(path, str) and path in public for path in extension.scope_fields)
            and len(set(extension.scope_fields)) == len(extension.scope_fields))


def office_message_adapters():
    return _office_registry()[0]


def office_message_rejections():
    return dict(_office_registry()[1])


office_message_adapters.cache_clear = _office_registry.cache_clear
office_message_adapters.cache_info = _office_registry.cache_info


def notice_channel_labels(kind=None):
    labels = {'email': '邮件', 'sms': '短信'}
    labels.update({name: adapter.message_extension.label for name, adapter in office_message_adapters().items()
                   if adapter.message_extension.capabilities.intersection(_FLAGS if kind is None else (kind,))})
    return labels


def managed_office_message_fields(config):
    from utils.config.managed import ManagedField

    prefixes = (f'realms.{realm}.' for realm in config.realm_names()) if config.has_realms else ('',)
    for prefix in prefixes:
        for name, adapter in office_message_adapters().items():
            section = f'{prefix}notifications.office.{name}'
            extension = adapter.message_extension
            if extension._recipient_field is not None:
                for item in (extension._recipient_field, *extension.credential_fields):
                    yield replace(item, path=f'{section}.{item.path}',
                                  credential_targets=tuple(f'{section}.{path}' for path in item.credential_targets))
                continue
            group = f'办公消息 · {extension.label} ({name})'
            yield ManagedField(f'{section}.recipient_attribute', '目录收件人属性', group=group, default='',
                               max_length=64, validator=_valid_recipient_attribute)
            if not issubclass(adapter, OAuthOfficeMessageAdapter):
                for item in extension.credential_fields:
                    targets = tuple(f'{section}.{path}' for path in extension.scope_fields) if item.secret else ()
                    yield replace(item, path=f'{section}.{item.path}', group=group, credential_targets=targets,
                                  yaml_first=True)


def _valid_recipient_attribute(value):
    return (isinstance(value, str) and (value == '' or _ATTR_NAME.fullmatch(value) is not None)
            and value.casefold() not in _FORBIDDEN_ATTRIBUTES)


def valid_office_recipient_attribute(adapter, value):
    field = adapter.message_extension._recipient_field
    if field is None:
        return _valid_recipient_attribute(value)
    from utils.config.schema_catalog import validate_field

    return validate_field(field, value)


@sensitive_variables()
def _custom_credentials(config, section, extension):
    from utils.config.schema_catalog import validate_field

    credentials = {}
    for item in extension.credential_fields:
        path = f'{section}.{item.path}'
        required = extension._required_fields is None or item.path in extension._required_fields
        value = config.get(path, _MISSING)
        if value is _MISSING:
            if item.default is None and not required:
                continue
            value = item.default
        if not validate_field(item, value) or required and value in ('', None):
            raise ConfigurationError(path, '请填写办公消息渠道配置。')
        credentials[item.path] = value
    if extension._configuration_validator is not None:
        values = config.get(section, {})
        if not isinstance(values, dict) or not extension._configuration_validator({**values, **credentials}):
            raise ConfigurationError(section, '请填写办公消息渠道配置。')
    return credentials


def validate_office_notifications(config, realm):
    """Read the realm's explicit recipient mappings and verify its enabled channels."""
    flags = {kind: config.get(path, False) for kind, path in _FLAGS.items()}
    for kind, enabled in flags.items():
        if type(enabled) is not bool:
            raise ConfigurationError(_FLAGS[kind], '此项必须为布尔值')

    prefix = f'realms.{realm}.' if config.has_realms else ''
    channels = []
    adapters = office_message_adapters()
    section_path = f'{prefix}notifications.office'
    configured = config.get(section_path, {})
    if configured is None:
        configured = {}
    if not isinstance(configured, dict):
        raise ConfigurationError(section_path, '此项必须为映射。')
    if any(flags.values()):
        for name in configured.keys() - adapters.keys() - {'operations', 'expiry'}:
            item = configured[name]
            if isinstance(item, dict) and item.get('recipient_attribute'):
                raise ConfigurationError(f'{section_path}.{name}', '未安装该办公消息渠道。')
    with use_realm(realm, config=config):
        for provider, adapter in adapters.items():
            attr_path = f'notifications.office.{provider}.recipient_attribute'
            attribute = config.get(prefix + attr_path, '')
            can_use_link = (flags['expiry'] and config.get('office_links.enabled', False) is True
                            and provider in config.enabled_providers() and _supports_office_link(provider, adapter))
            if attribute == '' and not can_use_link:
                continue
            if not valid_office_recipient_attribute(adapter, attribute):
                raise ConfigurationError(attr_path, '请使用由目录管理员维护的专用属性')
            extension = adapter.message_extension
            if not any(enabled for kind, enabled in flags.items() if kind in extension.capabilities):
                continue
            section = f'{prefix}notifications.office.{provider}'
            if issubclass(adapter, OAuthOfficeMessageAdapter):
                credentials = adapter.load_credentials(config, provider)
                if extension._recipient_field is not None:
                    credentials.update(_custom_credentials(config, section, extension))
            else:
                credentials = _custom_credentials(config, section, extension)
            channels.append(OfficeChannel(provider, attribute, credentials, adapter=adapter))
    return flags, channels


def office_channels(kind):
    flags, channels = validate_office_notifications(get_config(), current_realm())
    channels = [channel for channel in channels if kind in channel.capabilities]
    if kind == 'operation':
        channels = [channel for channel in channels if channel.recipient_attribute]
    return channels if flags[kind] else []


def _api_json(host, path, *, query=None, data=None, access_token=None):
    if query:
        path += '?' + urlencode(query)
    headers = {'Accept': 'application/json'}
    body = None
    if data is not None:
        headers['Content-Type'] = 'application/json; charset=utf-8'
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
    if access_token:
        headers['Authorization'] = f'Bearer {access_token}'
    with closing(http.client.HTTPSConnection(host, timeout=_API_TIMEOUT)) as connection:
        connection.request('GET' if data is None else 'POST', path, body=body, headers=headers)
        with closing(connection.getresponse()) as response:
            if not 200 <= response.status < 300:
                raise OSError('Office notification HTTP request failed')
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise ValueError('Office notification response is too large')
    try:
        result = json.loads(raw)
    except ValueError:
        raise ValueError('Invalid office notification response') from None
    if not isinstance(result, dict):
        raise ValueError('Invalid office notification response')
    return result


def _is_success(code):
    return type(code) is int and code == 0


def _response_outcome(code, has_message_id):
    if type(code) is int and code != 0:
        return 'failed', 'rejected'
    if _is_success(code) and has_message_id:
        return 'accepted', ''
    return 'unknown', 'invalid_response'


def _supports_office_link(provider, adapter):
    if adapter is None or not issubclass(adapter, OAuthOfficeMessageAdapter):
        return False
    from apps.control.office_links import supports_office_link

    return supports_office_link(provider)


@dataclass
class OfficeChannel:
    provider: str
    recipient_attribute: str
    credentials: dict = field(repr=False)
    adapter: type[OfficeMessageAdapter] | None = field(default=None, repr=False)

    @property
    def _implementation(self):
        return self.adapter or office_message_adapters().get(self.provider)

    @property
    def _uses_oauth_credentials(self):
        implementation = self._implementation
        return implementation is not None and issubclass(implementation, OAuthOfficeMessageAdapter)

    @cached_property
    def _oauth_adapter(self):
        return self._implementation(dict(self.credentials))

    @property
    def capabilities(self):
        implementation = self._implementation
        return implementation.message_extension.capabilities if implementation else frozenset()

    @property
    def supports_office_links(self):
        return _supports_office_link(self.provider, self._implementation)

    def delivery_identity(self, address):
        implementation = self._implementation
        if self._uses_oauth_credentials:
            scope = (name for name in _OAUTH_SCOPE_FIELDS if self.credentials.get(name))
        else:
            scope = implementation.message_extension.scope_fields if implementation else ()
        return tuple(f'{name}={self.credentials[name]}' for name in scope) + (address,)

    def recipient(self, attributes):
        value = attributes.get(self.recipient_attribute)
        if isinstance(value, (list, tuple)) and len(value) == 1:
            value = value[0]
        return value if self._valid_recipient(value) else None

    def _valid_recipient(self, value):
        implementation = self._implementation
        return (implementation is not None and isinstance(value, str) and len(value) <= 128
                and implementation.message_extension.recipient_pattern.fullmatch(value) is not None)

    def approval_recipient_forms(self, value):
        if not self._valid_recipient(value):
            return None, ()
        if self._implementation.message_extension.case_insensitive_recipient:
            return value.lower(), (value, value.lower(), value.upper())
        return value, (value,)

    def send(self, recipient, message, *, notice=None):
        if self._uses_oauth_credentials:
            return self._valid_recipient(recipient) and self._oauth_adapter.send(recipient, message)
        return self.deliver(recipient, message, notice=notice)[0] in ('accepted', 'delivered')

    def deliver(self, recipient, message, *, notice=None):
        if not self._valid_recipient(recipient):
            return 'failed', 'configuration'
        try:
            if self._uses_oauth_credentials:
                adapter = self._oauth_adapter
            else:
                adapter = self._implementation(dict(self.credentials))
            result = (adapter.deliver(recipient, message) if notice is None
                      else adapter.deliver_notice(recipient, message, notice=notice))
        except Exception:
            return 'unknown', 'transport'
        if (not isinstance(result, tuple) or len(result) != 2 or not isinstance(result[0], str)
                or result[0] not in ('accepted', 'delivered', 'failed', 'unknown')):
            return 'unknown', 'invalid_response'
        return result
