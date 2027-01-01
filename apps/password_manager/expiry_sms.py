"""Password expiry notices sent to a directory-verified mobile number."""

import re
from dataclasses import dataclass, field
from datetime import datetime
from random import random
from time import sleep
from typing import Literal

from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.sms_provider_contracts import (
    sms_provider_extension, sms_uses_builtin_notice_templates, sms_uses_e164, validate_sms_provider,
)


_CONFIG_PATH = 'notifications.expiry.sms'
_ATTRIBUTE = re.compile(r'[A-Za-z][A-Za-z0-9-]{0,63}')
_TEMPLATE_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_BUILTIN_TEMPLATES = {
    'upcoming_template_id': 'upcoming',
    'expired_template_id': 'expired',
    'test_template_id': 'test',
}
DeliveryResult = Literal['sent', 'failed', 'unknown']


@dataclass(frozen=True, slots=True)
class _Recipient:
    delivery_recipient: str = field(repr=False)
    realm: str
    simulated: bool

    @property
    def masked(self):
        from utils.sms.phone_numbers import mask_sms_number

        return mask_sms_number(self.delivery_recipient)


def _template_id(value):
    if type(value) is int and value > 0:
        return str(value)
    return value.strip() if isinstance(value, str) else ''


def _templates(config, provider, extension, *, expired_days):
    if getattr(extension, 'builtin_notice_templates', False) is True:
        return _BUILTIN_TEMPLATES
    reserved = {_template_id(config.get('recovery.personal_contact_sms_notice_template'))}
    if extension is not None and extension.verification_template_field:
        field = f'sms.{provider}.{extension.verification_template_field}'
        reserved.add(_template_id(config.get(field)))
    templates = {}
    for name in _BUILTIN_TEMPLATES:
        path = f'{_CONFIG_PATH}.{name}'
        raw = config.get(path, '')
        value = _template_id(raw)
        required = name == 'upcoming_template_id' or name == 'expired_template_id' and bool(expired_days)
        if (raw not in ('', None) or required) and not _TEMPLATE_ID.fullmatch(value):
            raise ConfigurationError(path, '填写已审核的短信模板标识')
        if value and (value in reserved or value in templates.values()):
            raise ConfigurationError(path, '请使用独立短信模板，模板标识不得重复')
        templates[name] = value
    return templates


def sms_expiry_enabled(config) -> bool:
    return config.get(f'{_CONFIG_PATH}.enabled', False) is True


def has_expiry_sms_test_template(config) -> bool:
    if sms_uses_builtin_notice_templates(config, 'expiry'):
        return True
    return _TEMPLATE_ID.fullmatch(_template_id(config.get(f'{_CONFIG_PATH}.test_template_id'))) is not None


def validate_expiry_sms(config, *, expired_days):
    """Validate notification settings without initializing an SMS client."""
    if not isinstance(config.get(_CONFIG_PATH, {}), dict):
        raise ConfigurationError(_CONFIG_PATH, '此项必须为映射')
    if type(config.get(f'{_CONFIG_PATH}.enabled', False)) is not bool:
        raise ConfigurationError(f'{_CONFIG_PATH}.enabled', '此项必须为布尔值')
    if not sms_expiry_enabled(config):
        return
    attribute = config.get(f'{_CONFIG_PATH}.mobile_attribute')
    if not isinstance(attribute, str) or not _ATTRIBUTE.fullmatch(attribute):
        raise ConfigurationError(f'{_CONFIG_PATH}.mobile_attribute', '填写由目录管理员维护的 LDAP 手机号属性')
    provider = config.get('sms.provider', 'mock')
    extension = (sms_provider_extension(provider) if config.get('mock.enabled', False) is True
                 else validate_sms_provider(config, 'expiry'))
    _templates(config, provider, extension, expired_days=expired_days)


def get_expiry_sms_recipient(adapter, identity):
    """Resolve a unique number for the same object on a primary directory connection."""
    from apps.password_manager.mock_scope import mock_identity_allowed
    from apps.password_manager.recovery_otp import _directory_mobile, normalize_mobile
    from utils.config.mock import mock_channel, mock_enabled
    from utils.config.realms import current_realm
    from utils.ldap.adapter import LDAPAdapter
    from utils.ldap.errors import LDAPException
    from utils.sms.phone_numbers import directory_e164_mobile, normalize_e164_mobile

    config = get_config()
    simulated = mock_enabled()
    if (not sms_expiry_enabled(config) or not isinstance(identity, dict)
            or config.get('mock.enabled', False) is True and not simulated):
        return None
    if not simulated and sms_provider_extension(config.get('sms.provider'), 'expiry') is None:
        return None
    attribute = config.get(f'{_CONFIG_PATH}.mobile_attribute')
    if not isinstance(attribute, str) or not _ATTRIBUTE.fullmatch(attribute):
        return None
    realm = current_realm()
    if simulated and not mock_channel('sms', realm):
        return None
    e164 = sms_uses_e164(config, 'expiry')
    canonicalize = directory_e164_mobile if e164 else _directory_mobile
    try:
        adapter._require_primary()
        resolved = adapter.resolve_identity(identity['username'])
        if (resolved['stable_id'] != identity['stable_id']
                or LDAPAdapter._dn_key(resolved['dn']) != LDAPAdapter._dn_key(identity['dn'])):
            return None
        if simulated and not mock_identity_allowed({**resolved, 'realm': realm}, adapter=adapter):
            return None
        number = adapter.get_unique_recovery_contact(resolved['username'], attribute, canonicalize, phone=True)
    except (LDAPException, KeyError, ValueError, TypeError):
        return None
    number = (normalize_e164_mobile if e164 else normalize_mobile)(number)
    return _Recipient(number, realm, simulated) if number else None


def _simulate(config):
    delay = config.get('mock.sms.delay_seconds', 0)
    failure = config.get('mock.sms.failure_rate', 0)
    if not (type(delay) in (int, float) and 0 <= delay <= 10
            and type(failure) in (int, float) and 0 <= failure <= 1):
        return 'failed'
    if delay:
        sleep(delay)
    return 'failed' if failure and random() < failure else 'sent'


def send_expiry_sms(address, expires_at, *, expired=False, test=False) -> DeliveryResult:
    """Submit one vetted notification. Unknown results must retain the delivery reservation."""
    from django.utils import timezone

    from utils.config.mock import mock_channel, mock_enabled
    from utils.config.realms import current_realm
    from utils.sms import SMSFactory

    config = get_config()
    if (not isinstance(address, _Recipient) or address.realm != current_realm()
            or not sms_expiry_enabled(config) or type(expired) is not bool or type(test) is not bool
            or not isinstance(expires_at, datetime) or timezone.is_naive(expires_at)
            or (not test and expired != (expires_at <= timezone.now()))):
        return 'failed'

    simulated = mock_enabled()
    if simulated != address.simulated or (not simulated and config.get('mock.enabled', False) is True):
        return 'failed'
    provider_name = config.get('sms.provider', 'mock')
    extension = sms_provider_extension(provider_name, None if simulated else 'expiry')
    if not simulated and extension is None:
        return 'failed'
    name = 'test_template_id' if test else 'expired_template_id' if expired else 'upcoming_template_id'
    try:
        template = _templates(config, provider_name, extension, expired_days=expired and not test)[name]
    except ConfigurationError:
        return 'failed'
    if not template:
        return 'failed'
    if simulated:
        return _simulate(config) if mock_channel('sms', address.realm) else 'failed'
    if address.delivery_recipient.startswith('+') != sms_uses_e164(config, 'expiry'):
        return 'failed'

    when = timezone.localtime(expires_at).isoformat(sep=' ', timespec='minutes')
    try:
        provider = SMSFactory.create_provider(provider_name, capability='expiry')
    except Exception:
        return 'failed'
    try:
        result = provider.send_expiry_notice(address.delivery_recipient, template_id=template, expires_at=when)
    except Exception:
        return 'unknown'
    return result if result in ('sent', 'failed') else 'unknown'
