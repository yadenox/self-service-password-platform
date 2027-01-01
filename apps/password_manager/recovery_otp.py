"""Deliver and consume codes bound to one browser recovery challenge."""

import json
import re
from math import isfinite
from time import time

from django.utils.translation import gettext
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.utils.crypto import constant_time_compare

from apps.password_manager.mock_scope import mock_identity_allowed
from utils.config import get_config
from utils.config.mock import mock_channel, mock_enabled
from utils.config.realms import current_realm
from utils.graph_mail import GRAPH_BACKEND
from utils.config.recovery import recovery_policy
from utils.config.sms_provider_contracts import sms_provider_extension, sms_uses_e164
from utils.ldap.adapter import LDAPAdapter
from utils.ldap.errors import LDAPException
from utils.ldap.factory import LDAPFactory
from utils.logger_factory import get_logger
from utils.rate_limiter import cache_supports_atomic_operations
from utils.sms import MobileResolver, SMSFactory
from utils.sms.code_manager import DeliveryCodeManager
from utils.sms.errors import SMSException
from utils.sms.phone_numbers import directory_e164_mobile, normalize_e164_mobile


logger = get_logger(__name__)


class _RecoveryCodes(DeliveryCodeManager):
    def __init__(self, method, *, simulated=False):
        self.realm = current_realm()
        self.namespace = f'mock-recovery-{method}' if simulated else f'recovery-{method}'
        self.address_kind = 'email' if method == 'email' else 'phone'
        self.code_type = 'numeric'
        self.code_length = 6
        self.code_expire_seconds = 300
        self.send_interval = 60
        self.daily_limit = 10
        self.verify_max_attempts = 5


def normalize_email(value):
    if not isinstance(value, str) or any(ord(char) < 32 or ord(char) == 127 for char in value):
        return None
    address = value.strip()
    try:
        validate_email(address)
    except ValidationError:
        return None
    return address


def normalize_mobile(value):
    if not isinstance(value, str) or not re.fullmatch(r'\+?[0-9 -]{8,26}', value.strip()):
        return None
    number = MobileResolver.format_mobile(value)
    return number if re.fullmatch(r'1[0-9]{10}', number) else None


def _directory_email(value):
    address = normalize_email(value)
    return address, (value, address)


def _directory_mobile(value):
    number = normalize_mobile(value)
    return number, (value, number, f'+86{number}', f'86{number}')


def configured_sms_provider(capability='recovery'):
    provider_name = get_config().get('sms.provider', 'mock')
    if sms_provider_extension(provider_name, capability) is None:
        return None
    provider = SMSFactory.get_current_provider(capability=capability)
    return provider if provider.provider_type == provider_name else None


def send_otp(method, recipient, code):
    """Use the configured delivery channel without logging message contents."""
    try:
        if method == 'email' and (address := normalize_email(recipient)):
            if settings.EMAIL_BACKEND not in (
                'django.core.mail.backends.smtp.EmailBackend',
                'django.core.mail.backends.locmem.EmailBackend',
                GRAPH_BACKEND,
            ):
                return False
            return send_mail(
                gettext('账号自助服务验证码'),
                gettext('您的验证码为 %(code)s。请在有效期内完成验证。') % {'code': code},
                None, [address],
            ) == 1
        if method == 'sms':
            normalize = normalize_e164_mobile if sms_uses_e164(get_config(), 'recovery') else normalize_mobile
            if not (number := normalize(recipient)):
                return False
            provider = configured_sms_provider()
            if provider is not None:
                accepted, _ = provider.send_verification_code(mobile=number, code=code)
                return accepted is True
    except Exception:
        logger.warning('恢复验证码投递失败')
    return False


def _bound_contact(identity, method):
    config = get_config()
    attribute = config.get(f'recovery.directory.{method}_attribute', '')
    if method == 'email':
        canonicalize = _directory_email
    else:
        canonicalize = directory_e164_mobile if sms_uses_e164(config, 'recovery') else _directory_mobile
    with LDAPFactory.create_adapter() as adapter:
        resolved = adapter.resolve_identity(identity['username'])
        if (resolved['stable_id'] != identity['stable_id']
                or LDAPAdapter._dn_key(resolved['dn']) != LDAPAdapter._dn_key(identity['dn'])):
            return None
        if attribute:
            options = {'phone': True} if method == 'sms' else {}
            recipient = adapter.get_unique_recovery_contact(resolved['username'], attribute, canonicalize, **options)
            if recipient:
                return 'directory', recipient

    if config.get('recovery.allow_personal_contacts', False):
        from apps.password_manager.contacts import personal_recovery_contact

        personal = personal_recovery_contact(current_realm(), identity['stable_id'], method)
        if recipient := canonicalize(personal)[0]:
            return 'personal', recipient
    return None


def _challenge_scope(request, method, identity, challenge_id, operation, expires_at):
    if (method not in ('email', 'sms') or operation not in ('reset', 'unlock') or not identity
            or not isinstance(challenge_id, str) or not challenge_id
            or type(expires_at) not in (int, float) or not isfinite(expires_at) or expires_at <= time()
            or not cache_supports_atomic_operations() or not request.session.session_key):
        return None
    if not any(method in combination for combination in recovery_policy(operation)):
        return None
    if identity.get('realm') != current_realm() or not all(
        isinstance(identity.get(key), str) and identity[key] for key in ('username', 'dn', 'stable_id')
    ):
        return None
    context = json.dumps([operation, challenge_id, request.session.session_key], separators=(',', ':'))
    return identity['username'].casefold(), identity['stable_id'], context, expires_at


def begin_recovery_otp(request, *, method, identity, challenge_id, operation, expires_at):
    """Send a code only when the selected recovery channel has a trusted recipient."""
    try:
        scope = _challenge_scope(request, method, identity, challenge_id, operation, expires_at)
        if scope is None:
            return False
        simulated = mock_enabled()
        manager = _RecoveryCodes(method, simulated=simulated)
        if simulated:
            if not mock_channel(method, realm=manager.realm):
                return False
            from apps.control.mock_inbox import deliver_mock_code

            synthetic_destination = manager._digest('mock-scope', identity['stable_id'])
            if manager.reserve_send(synthetic_destination):
                return False
            return deliver_mock_code(
                manager, identity=identity, channel=method, purpose=operation,
                username=scope[0], authorization_code=scope[2], expires_at=expires_at,
            )
        contact = _bound_contact(identity, method)
        if not contact:
            return False
        _, recipient = contact
        if manager.reserve_send(recipient.casefold()):
            return False
        challenge = manager.start_challenge(*scope)
        code = manager.generate_code()
        if not send_otp(method, recipient, code):
            return False
        manager.record_delivery(challenge, manager._digest('recipient', contact), code, expires_at)
        return True
    except (LDAPException, SMSException):
        return False
    except Exception:
        logger.warning('恢复验证码服务暂时不可用')
        return False


def verify_recovery_otp(request, *, method, identity, challenge_id, operation, response, expires_at):
    """Consume the code once and recheck that its delivery channel is still bound."""
    try:
        scope = _challenge_scope(request, method, identity, challenge_id, operation, expires_at)
        if scope is None or not isinstance(response, str):
            return False
        simulated = mock_enabled()
        manager = _RecoveryCodes(method, simulated=simulated)
        if simulated:
            if not mock_channel(method, realm=manager.realm) or not mock_identity_allowed(identity):
                return False
            from apps.control.mock_inbox import forget_mock_code, verify_active_mock_code

            authorization_key = manager._authorization_key(*scope[:3])
            challenge_key = cache.get(authorization_key)
            if not challenge_key or not verify_active_mock_code(identity, method, operation, challenge_key):
                return False
            if manager.verify_code(*scope, response.strip()) != 'mock-inbox':
                return False
            forget_mock_code(challenge_key)
            return True
        recipient_digest = manager.verify_code(*scope, response.strip())
        contact = _bound_contact(identity, method)
        return bool(contact and constant_time_compare(recipient_digest, manager._digest('recipient', contact)))
    except (LDAPException, SMSException):
        return False
    except Exception:
        logger.warning('恢复验证码服务暂时不可用')
        return False
