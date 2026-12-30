import http.client
import inspect
import json
import re
from abc import ABC, abstractmethod
from contextlib import closing
from dataclasses import dataclass, field, replace
from functools import lru_cache
from logging import getLogger
from time import monotonic
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.extensions import _valid_field, discover_provider_classes, is_deferred_callback
from utils.config.realms import current_realm, use_realm

if TYPE_CHECKING:
    from utils.config.managed import ManagedField


_ATTR_NAME = re.compile(r'[A-Za-z][A-Za-z0-9-]{0,63}\Z')
_MEMBER_ID = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.@-]{0,127}\Z')
_FEISHU_OPEN_ID = re.compile(r'ou_[A-Za-z0-9_-]{1,125}\Z')
_ACCESS_TOKEN = re.compile(r'[\x21-\x7e]{1,4096}\Z')
_FORBIDDEN_ATTRIBUTES = {
    'cn', 'displayname', 'uid', 'samaccountname', 'userprincipalname', 'mail', 'mobile',
    'telephonenumber', 'userpassword', 'unicodepwd', 'sambantpassword', 'sambalmpassword',
}
_BUILTINS = {
    'wework': ('企业微信', ('corp_id', 'agent_secret', 'agent_id')),
    'ding': ('钉钉', ('app_key', 'app_secret', 'app_id')),
    'feishu': ('飞书', ('app_id', 'app_secret')),
}
_FLAGS = {'operation': 'notifications.office.operations.enabled', 'expiry': 'notifications.office.expiry.enabled'}
_BUILTIN_SCOPE_FIELDS = ('corp_id', 'agent_id', 'tenant_key', 'app_id', 'app_key')
_API_TIMEOUT = 5
_MAX_RESPONSE_BYTES = 64 * 1024
logger = getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class OfficeMessageExtension:
    label: str
    capabilities: frozenset[str]
    recipient_pattern: re.Pattern
    credential_fields: tuple['ManagedField', ...]
    scope_fields: tuple[str, ...]


class OfficeMessageAdapter(ABC):
    def __init__(self, credentials):
        self.credentials = credentials

    @abstractmethod
    def deliver(self, recipient, message):
        """Return (accepted, delivered, failed or unknown, normalized result code)."""


@lru_cache(maxsize=1)
def _office_registry():
    from utils.config.managed import ManagedField

    found = {}
    rejected = {}

    def failed(name):
        rejected[name] = '无法导入模块或未找到唯一的实现类'

    for name, adapter in discover_provider_classes('apps.password_manager.office_message_providers',
                                                   OfficeMessageAdapter, on_error=failed):
        try:
            inspect.signature(adapter).bind({})
            inspect.signature(adapter.deliver).bind(None, '', '')
            if is_deferred_callback(adapter.__init__) or is_deferred_callback(adapter.deliver):
                raise TypeError
        except (AttributeError, ValueError, TypeError):
            rejected[name] = '构造函数或消息发送方法不符合接口约定'
            continue
        extension = vars(adapter).get('message_extension')
        if (name in {*_BUILTINS, 'email', 'sms', 'operations', 'expiry'} or len(name) > 32
                or not isinstance(extension, OfficeMessageExtension) or not isinstance(extension.label, str)
                or not extension.label.strip() or not extension.label.isprintable()
                or not isinstance(extension.capabilities, frozenset) or not extension.capabilities
                or extension.capabilities - _FLAGS.keys() or not isinstance(extension.recipient_pattern, re.Pattern)
                or not isinstance(extension.recipient_pattern.pattern, str)
                or not isinstance(extension.credential_fields, tuple) or not extension.credential_fields
                or not all(_valid_field(item, ManagedField, category='notifications') and '.' not in item.path
                           and item.path != 'recipient_attribute' for item in extension.credential_fields)
                or not isinstance(extension.scope_fields, tuple) or not extension.scope_fields):
            rejected[name] = '模块名称、能力或字段声明无效'
            logger.warning('Invalid office message adapter declaration for %s', name)
            continue
        fields = {item.path for item in extension.credential_fields}
        public = {item.path for item in extension.credential_fields
                  if not item.secret and item.kind in ('text', 'choice', 'integer')}
        if (len(fields) != len(extension.credential_fields)
                or not all(isinstance(path, str) and path in public for path in extension.scope_fields)
                or len(set(extension.scope_fields)) != len(extension.scope_fields)):
            rejected[name] = '凭据绑定范围或字段名称无效'
            logger.warning('Invalid office message credential scope for %s', name)
            continue
        found[name] = adapter
    return found, rejected


def office_message_adapters():
    return _office_registry()[0]


def office_message_rejections():
    return dict(_office_registry()[1])


office_message_adapters.cache_clear = _office_registry.cache_clear


def notice_channel_labels(kind=None):
    labels = {'email': '邮件', 'sms': '短信'}
    labels.update({name: label for name, (label, _) in _BUILTINS.items()})
    labels.update({name: adapter.message_extension.label for name, adapter in office_message_adapters().items()
                   if kind is None or kind in adapter.message_extension.capabilities})
    return labels


def managed_office_message_fields(config):
    from utils.config.managed import ManagedField

    prefixes = (f'realms.{realm}.' for realm in config.realm_names()) if config.has_realms else ('',)
    for prefix in prefixes:
        for name, adapter in office_message_adapters().items():
            section = f'{prefix}notifications.office.{name}'
            extension = adapter.message_extension
            group = f'办公消息 · {extension.label} ({name})'
            yield ManagedField(f'{section}.recipient_attribute', '目录收件人属性', group=group, default='',
                               max_length=64, validator=_valid_recipient_attribute)
            for item in extension.credential_fields:
                targets = tuple(f'{section}.{path}' for path in extension.scope_fields) if item.secret else ()
                yield replace(item, path=f'{section}.{item.path}', group=group, credential_targets=targets, yaml_first=True)


def _valid_recipient_attribute(value):
    return (isinstance(value, str) and (value == '' or _ATTR_NAME.fullmatch(value) is not None)
            and value.casefold() not in _FORBIDDEN_ATTRIBUTES)


def _custom_credentials(config, section, extension):
    from utils.config.managed import _valid

    credentials = {}
    for item in extension.credential_fields:
        path = f'{section}.{item.path}'
        value = config.get(path, item.default)
        if not _valid(item, value) or value in ('', None):
            raise ConfigurationError(path, '请填写办公消息渠道配置。')
        credentials[item.path] = value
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
        for name in configured.keys() - _BUILTINS.keys() - adapters.keys() - {'operations', 'expiry'}:
            item = configured[name]
            if isinstance(item, dict) and item.get('recipient_attribute'):
                raise ConfigurationError(f'{section_path}.{name}', '未安装该办公消息渠道。')
    with use_realm(realm, config=config):
        for provider in (*_BUILTINS, *adapters):
            attr_path = f'notifications.office.{provider}.recipient_attribute'
            attribute = config.get(prefix + attr_path, '')
            can_use_link = (provider in _BUILTINS and flags['expiry'] and config.get('office_links.enabled', False) is True
                            and provider in config.enabled_providers())
            if attribute == '' and not can_use_link:
                continue
            if not _valid_recipient_attribute(attribute):
                raise ConfigurationError(attr_path, '请使用由目录管理员维护的专用属性')
            if not any(flags.values()):
                continue
            if provider in adapters:
                adapter = adapters[provider]
                extension = adapter.message_extension
                if any(flags[kind] for kind in extension.capabilities):
                    section = f'{prefix}notifications.office.{provider}'
                    channels.append(OfficeChannel(provider, attribute, _custom_credentials(config, section, extension),
                                                  adapter=adapter))
                continue
            credentials = {}
            for name in _BUILTINS[provider][1]:
                path = f'oauth_providers.{provider}.{name}'
                value = config.get(path)
                if provider in {'wework', 'ding'} and name in {'agent_id', 'app_id'}:
                    if not re.fullmatch(r'[0-9]{1,20}', str(value)) or int(value) <= 0:
                        raise ConfigurationError(path, '应用 AgentId 必须为正整数')
                    credentials[name] = int(value)
                elif not isinstance(value, str) or not value.strip():
                    raise ConfigurationError(path, '办公平台应用凭据缺失')
                else:
                    credentials[name] = value
            for name in ('corp_id', 'tenant_key'):
                if name not in credentials and (value := config.get(f'oauth_providers.{provider}.{name}')):
                    credentials[name] = value
            channels.append(OfficeChannel(provider, attribute, credentials))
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


@dataclass
class OfficeChannel:
    provider: str
    recipient_attribute: str
    credentials: dict = field(repr=False)
    adapter: type[OfficeMessageAdapter] | None = field(default=None, repr=False)
    _token: str = field(default='', init=False, repr=False)
    _token_expiry: float = field(default=0, init=False)

    @property
    def capabilities(self):
        return self.adapter.message_extension.capabilities if self.adapter else _FLAGS.keys()

    @property
    def supports_office_links(self):
        return self.adapter is None and self.provider in _BUILTINS

    def delivery_identity(self, address):
        if self.adapter is not None:
            scope = self.adapter.message_extension.scope_fields
            return tuple(f'{name}={self.credentials[name]}' for name in scope) + (address,)
        return tuple(f'{name}={self.credentials[name]}' for name in _BUILTIN_SCOPE_FIELDS
                     if self.credentials.get(name)) + (address,)

    def recipient(self, attributes):
        value = attributes.get(self.recipient_attribute)
        if isinstance(value, (list, tuple)) and len(value) == 1:
            value = value[0]
        return value if self._valid_recipient(value) else None

    def _valid_recipient(self, value):
        pattern = (self.adapter.message_extension.recipient_pattern if self.adapter
                   else _FEISHU_OPEN_ID if self.provider == 'feishu' else _MEMBER_ID)
        return isinstance(value, str) and len(value) <= 128 and pattern.fullmatch(value) is not None

    def _access_token(self):
        now = monotonic()
        if self._token and now < self._token_expiry:
            return self._token

        if self.provider == 'wework':
            result = _api_json('qyapi.weixin.qq.com', '/cgi-bin/gettoken', query={
                'corpid': self.credentials['corp_id'], 'corpsecret': self.credentials['agent_secret'],
            })
            code, token, expiry = result.get('errcode'), result.get('access_token'), result.get('expires_in')
        elif self.provider == 'ding':
            result = _api_json('oapi.dingtalk.com', '/gettoken', query={
                'appkey': self.credentials['app_key'], 'appsecret': self.credentials['app_secret'],
            })
            code, token, expiry = result.get('errcode'), result.get('access_token'), result.get('expires_in')
        else:
            result = _api_json('open.feishu.cn', '/open-apis/auth/v3/tenant_access_token/internal', data={
                'app_id': self.credentials['app_id'], 'app_secret': self.credentials['app_secret'],
            })
            code, token, expiry = result.get('code'), result.get('tenant_access_token'), result.get('expire')

        if not _is_success(code) or not isinstance(token, str) or not _ACCESS_TOKEN.fullmatch(token):
            raise OSError('Office notification token unavailable')
        self._token = token
        self._token_expiry = now + max(0, expiry - 60) if type(expiry) is int else now
        return token

    def send(self, recipient, message):
        if self.adapter is not None:
            return self.deliver(recipient, message)[0] in ('accepted', 'delivered')
        if not self._valid_recipient(recipient):
            return False
        return self._deliver(recipient, message, self._access_token())[0] == 'accepted'

    def deliver(self, recipient, message):
        if not self._valid_recipient(recipient):
            return 'failed', 'configuration'

        if self.adapter is not None:
            try:
                result = self.adapter(dict(self.credentials)).deliver(recipient, message)
            except Exception:
                return 'unknown', 'transport'
            if (not isinstance(result, tuple) or len(result) != 2 or not isinstance(result[0], str)
                    or result[0] not in ('accepted', 'delivered', 'failed', 'unknown')):
                return 'unknown', 'invalid_response'
            return result

        try:
            token = self._access_token()
        except (OSError, ValueError, http.client.HTTPException):
            return 'failed', 'transport'

        try:
            return self._deliver(recipient, message, token)
        except (OSError, ValueError, http.client.HTTPException):
            return 'unknown', 'transport'

    def _deliver(self, recipient, message, token):
        if self.provider == 'wework':
            result = _api_json('qyapi.weixin.qq.com', '/cgi-bin/message/send', query={'access_token': token}, data={
                'touser': recipient, 'agentid': self.credentials['agent_id'], 'msgtype': 'text',
                'text': {'content': message},
            })
            code = result.get('errcode')
            if type(code) is not int:
                return 'unknown', 'invalid_response'
            if code != 0 or result.get('invaliduser') or result.get('unlicenseduser'):
                return 'failed', 'rejected'
            return 'accepted', ''
        if self.provider == 'ding':
            result = _api_json(
                'oapi.dingtalk.com', '/topapi/message/corpconversation/asyncsend_v2', query={'access_token': token},
                data={
                    'agent_id': self.credentials['app_id'], 'userid_list': recipient, 'to_all_user': False,
                    'msg': {'msgtype': 'text', 'text': {'content': message}},
                },
            )
            task_id = result.get('task_id')
            return self._response_outcome(result.get('errcode'), type(task_id) is int and task_id > 0)

        result = _api_json('open.feishu.cn', '/open-apis/im/v1/messages', query={'receive_id_type': 'open_id'},
                           access_token=token, data={
                               'receive_id': recipient, 'msg_type': 'text',
                               'content': json.dumps({'text': message}, ensure_ascii=False),
                           })
        data = result.get('data')
        message_id = data.get('message_id') if isinstance(data, dict) else None
        return self._response_outcome(result.get('code'), isinstance(message_id, str) and bool(message_id.strip()))

    @staticmethod
    def _response_outcome(code, has_message_id):
        if type(code) is int and code != 0:
            return 'failed', 'rejected'
        if _is_success(code) and has_message_id:
            return 'accepted', ''
        return 'unknown', 'invalid_response'
