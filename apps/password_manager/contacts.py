import json
import logging
import re
import secrets
from math import ceil
from time import time
from uuid import uuid4

from cryptography.fernet import Fernet
from django.utils.translation import gettext, gettext_lazy
from django.conf import settings
from django.core.cache import cache
from django.core.mail import send_mail
from django.db import transaction
from django.shortcuts import render
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from apps.password_manager.identity_scope import authorization_in_directory_scope
from apps.password_manager.response_handler import SessionManager
from apps.password_manager.security_notifications import notify_security_change
from utils.audit_logger import get_audit_logger
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.realms import current_realm
from utils.config.recovery import recovery_policy
from utils.config.sms_provider_contracts import sms_uses_builtin_notice_templates, sms_uses_e164
from utils.ldap.errors import LDAPException
from utils.ldap.factory import LDAPFactory
from utils.rate_limiter import RateLimiter


logger = logging.getLogger(__name__)
_CHANNELS = {'email': gettext_lazy('备用邮箱'), 'sms': gettext_lazy('备用手机号')}
_CHANGE_MESSAGES = {'contact_bind': gettext_lazy('恢复联系方式已绑定。'), 'contact_update': gettext_lazy('恢复联系方式已更新。'),
                    'contact_delete': gettext_lazy('恢复联系方式已删除。')}
_KEY_FIELD = 'recovery.personal_contact_fernet_key'
_SMS_NOTICE_FIELD = 'recovery.personal_contact_sms_notice_template'
_CODE_LIFETIME = 300
_MAX_TRIES = 5
_OTP = re.compile(r'[0-9]{6}\Z')
_CHALLENGE_ID = re.compile(r'[0-9a-f]{32}\Z')


class ContactError(Exception):
    def __init__(self, message, *, status=400):
        super().__init__(message)
        self.status = status


def _contact_channels(config):
    if config.get('ldap.type', 'ad') != 'ad':
        return ()
    methods = {
        method for operation in ('reset', 'unlock')
        for policy in recovery_policy(operation, config=config) for method in policy
    }
    return tuple(channel for channel in _CHANNELS if channel in methods)


def _cipher(config):
    key = config.get(_KEY_FIELD, '')
    try:
        return Fernet(key.encode('ascii'))
    except (AttributeError, ValueError):
        raise ConfigurationError(_KEY_FIELD, '请配置独立的有效 Fernet 密钥') from None


def _sms_notice_template(config):
    if sms_uses_builtin_notice_templates(config, 'contact_notice'):
        return 'contact_notice'
    value = config.get(_SMS_NOTICE_FIELD, '')
    if type(value) is int and value > 0:
        return str(value)
    return value.strip() if isinstance(value, str) else ''


def validate_personal_contact_configuration(config, *, control_enabled):
    enabled = config.get('recovery.allow_personal_contacts', False)
    if type(enabled) is not bool:
        raise ConfigurationError('recovery.allow_personal_contacts', '此项必须为布尔值')
    if not enabled:
        return
    if not control_enabled:
        raise ConfigurationError('recovery.allow_personal_contacts', '个人恢复联系信息需要启用控制台数据库')
    _cipher(config)
    if 'sms' in _contact_channels(config) and not _sms_notice_template(config):
        raise ConfigurationError(_SMS_NOTICE_FIELD, '请配置通过审核的手机号变更通知模板')


def contacts_enabled():
    config = get_config()
    return (
        getattr(settings, 'CONTROL_ENABLED', False)
        and config.get('recovery.allow_personal_contacts', False) is True
        and bool(_contact_channels(config))
    )


def _address_record(realm, stable_id, channel):
    from apps.control.contact_models import PersonalRecoveryContact

    return PersonalRecoveryContact.objects.filter(realm=realm, stable_id=stable_id, channel=channel)


def _protect_address(realm, stable_id, channel, address):
    if not address:
        return ''
    payload = json.dumps([realm, stable_id, channel, address], separators=(',', ':')).encode()
    return _cipher(get_config()).encrypt(payload).decode()


def _open_address(realm, stable_id, channel, encrypted):
    scope = [realm, stable_id, channel]
    payload = json.loads(_cipher(get_config()).decrypt(encrypted.encode()))
    if not isinstance(payload, list) or len(payload) != 4 or payload[:3] != scope:
        raise ValueError('Contact data does not match its scope')
    if not isinstance(payload[-1], str) or not payload[-1]:
        raise ValueError('Contact address is invalid')
    return payload[-1]


def personal_recovery_contact(realm, stable_id, channel):
    """Return a verified contact for a server-resolved identity in the active realm."""
    try:
        if (realm != current_realm() or not stable_id or not contacts_enabled()
                or channel not in _contact_channels(get_config())):
            return None
        record = _address_record(realm, stable_id, channel).first()
        if record:
            return _open_address(realm, stable_id, channel, record.encrypted_address)
    except Exception:
        logger.warning('已验证恢复联系信息暂不可用')
    return None


def _audit(action, status, grant, channel, *, required=False):
    get_audit_logger().log_recovery_event(
        action, status, realm=grant['realm'], stable_id=grant['stable_id'], method=channel,
        require_persistence=required,
    )


def _key(purpose, *scope):
    digest = salted_hmac(f'password-manager.recovery-contact.{purpose}', json.dumps(scope), algorithm='sha256')
    return f'recovery-contact:{purpose}:{digest.hexdigest()}'


def _challenge_scope(request, grant, channel):
    return _key('pending', grant['realm'], grant['stable_id'], channel, request.session.session_key, grant['code'])


def _limited(key, limit, window):
    limiter = RateLimiter()
    limiter.enabled = True
    allowed, _, _ = limiter.check_rate_limit(key, max_attempts=limit, window_seconds=window)
    if not allowed:
        raise ContactError(gettext('操作过于频繁，请稍后重试。'), status=429)


def _verify_directory(grant, password=None):
    try:
        with LDAPFactory.create_adapter('ad') as adapter:
            identity = adapter.resolve_identity(grant['username'])
            if identity['stable_id'] == grant['stable_id']:
                if password is None:
                    return
                verified, _ = adapter.authenticate(identity['username'], password)
                if verified is True:
                    return
    except LDAPException:
        pass
    raise ContactError(gettext('无法验证企业账号，请重新登录或核对当前密码。'), status=403)


def _seconds_left(deadline):
    timeout = ceil(deadline - time())
    if timeout <= 0:
        raise ContactError(gettext('验证已过期，请重新开始。'))
    return timeout


def _send_challenge(method, address, code):
    from apps.password_manager.recovery_otp import send_otp

    try:
        sent = send_otp(method, address, code)
    except Exception:
        sent = False
    if sent is not True:
        raise ContactError(gettext('验证码发送失败，请稍后重试。'), status=503)


def _new_contact_challenge(request, grant, channel):
    from apps.password_manager.recovery_otp import configured_sms_provider, normalize_email, normalize_mobile
    from utils.sms.phone_numbers import normalize_e164_mobile

    realm, stable_id = grant['realm'], grant['stable_id']
    mode = request.POST.get('operation')
    password = request.POST.get('password', '')
    if mode not in ('save', 'delete') or not 1 <= len(password) <= 1024:
        raise ContactError(gettext('请输入当前密码，再选择要办理的操作。'))

    _limited(_key('password-account', realm, stable_id), 5, 300)
    _limited(_key('password-ip', realm, SessionManager.get_client_ip(request)), 20, 300)
    _verify_directory(grant, password)

    row = _address_record(realm, stable_id, channel).first()
    old_address = _open_address(realm, stable_id, channel, row.encrypted_address) if row else None
    config = get_config()
    normalize = normalize_email
    if channel == 'sms':
        normalize = normalize_e164_mobile if sms_uses_e164(config, 'recovery') else normalize_mobile
        if old_address:
            old_address = normalize(old_address)
            if not old_address:
                raise ContactError(gettext('暂时无法发送短信，请联系 IT 服务台。'), status=503)
    new_address = None
    if mode == 'save':
        new_address = normalize(request.POST.get('address', ''))
        if not new_address:
            raise ContactError(gettext('请输入有效的新联系方式。'))
        if old_address and old_address.casefold() == new_address.casefold():
            raise ContactError(gettext('新联系方式与当前绑定相同。'))
    elif not old_address:
        raise ContactError(gettext('尚未设置此备用联系方式。'))

    if channel == 'sms' and (not _sms_notice_template(config) or configured_sms_provider() is None
                             or configured_sms_provider('contact_notice') is None):
        raise ContactError(gettext('暂时无法发送短信，请联系 IT 服务台。'), status=503)
    for address in (old_address, new_address):
        if address:
            _limited(_key('send-address', channel, address.casefold()), 1, 60)
            _limited(_key('send-address-day', channel, address.casefold()), 5, 86400)

    challenge = uuid4().hex
    marker = _challenge_scope(request, grant, channel)
    deadline = min(grant['expires_at'], time() + _CODE_LIFETIME)
    encrypted = _protect_address(realm, stable_id, channel, new_address)
    cache.set(marker, challenge, _seconds_left(deadline))

    old_code = f'{secrets.randbelow(1000000):06d}' if old_address else ''
    new_code = ''
    if new_address:
        new_code_value = secrets.randbelow(999999 if old_code else 1000000)
        if old_code and new_code_value >= int(old_code):
            new_code_value += 1
        new_code = f'{new_code_value:06d}'
    if old_address:
        _send_challenge(channel, old_address, old_code)
    if new_address:
        _send_challenge(channel, new_address, new_code)

    state_key = _key('challenge', marker, challenge)
    timeout = _seconds_left(deadline)
    if cache.get(marker) != challenge or SessionManager.get_authorization(request) != grant:
        raise ContactError(gettext('本次验证已失效，请重新开始。'))
    cache.set(f'{state_key}:attempts', 0, timeout)
    cache.set(state_key, {
        'encrypted': encrypted,
        'revision': row.revision.hex if row else '',
        'old_proof': _key('old-proof', challenge, old_code) if old_code else '',
        'new_proof': _key('new-proof', challenge, new_code) if new_code else '',
        'deadline': deadline,
    }, timeout)
    event = 'contact_delete' if mode == 'delete' else 'contact_update' if row else 'contact_bind'
    _audit(event, 'requested', grant, channel)
    return {'id': challenge, 'channel': channel, 'old_required': bool(old_code), 'new_required': bool(new_code)}


def _check_code(request, field, nonce, proof):
    if not proof:
        return True
    code = request.POST.get(field, '').strip()
    purpose = 'old-proof' if field == 'old_code' else 'new-proof'
    return bool(_OTP.fullmatch(code) and constant_time_compare(_key(purpose, nonce, code), proof))


def _send_notice(grant, channel, address, action):
    from apps.password_manager.recovery_otp import configured_sms_provider
    from utils.config.managed_notifications import notification_text

    label = '更新' if action == 'contact_update' else '删除'
    sent = False
    try:
        if channel == 'sms':
            config = get_config()
            provider = configured_sms_provider('contact_notice')
            template = _sms_notice_template(config)
            if provider and template:
                if sms_uses_builtin_notice_templates(config, 'contact_notice'):
                    operation = 'update' if action == 'contact_update' else 'delete'
                    sent = provider.send_contact_notice(address, template_id=template, operation=operation)
                else:
                    sent, _ = provider.send_verification_code(address, label, template_id=template)
        else:
            english_action = 'updated' if action == 'contact_update' else 'removed'
            sent = send_mail(
                notification_text('备用联系方式变更通知', 'Backup contact method changed'),
                notification_text(
                    f'您的备用邮箱已{label}。如非本人操作，请联系 IT 服务台。',
                    f'Your backup email address has been {english_action}. '
                    'If you did not make this change, contact the IT service desk.',
                ),
                None, [address],
            ) == 1
    except Exception:
        logger.warning('旧恢复渠道的变更通知发送失败')
    _audit('contact_notice', 'success' if sent is True else 'failure', grant, channel)


def _save_verified_contact(grant, channel, change):
    realm, stable_id = grant['realm'], grant['stable_id']
    records = _address_record(realm, stable_id, channel)
    with transaction.atomic():
        row = records.select_for_update().first()
        if change['revision'] != (row.revision.hex if row else ''):
            raise ContactError(gettext('原绑定已变化，请重新开始。'), status=409)

        old_address = _open_address(realm, stable_id, channel, row.encrypted_address) if row else None
        if change['new_proof'] and row:
            row.encrypted_address = change['encrypted']
            row.revision = uuid4()
            row.save(update_fields=('encrypted_address', 'revision', 'verified_at'))
            action = 'contact_update'
        elif change['new_proof']:
            records.create(realm=realm, stable_id=stable_id, channel=channel, encrypted_address=change['encrypted'])
            action = 'contact_bind'
        else:
            row.delete()
            action = 'contact_delete'

        _audit(action, 'success', grant, channel, required=True)
        notify_security_change(grant, action)
        if old_address:
            identity = {'realm': realm, 'stable_id': stable_id}
            transaction.on_commit(lambda: _send_notice(identity, channel, old_address, action), robust=True)
    return action


def _confirm_contact(request, grant, channel):
    nonce = request.POST.get('challenge', '')
    marker = _challenge_scope(request, grant, channel)
    if not _CHALLENGE_ID.fullmatch(nonce) or cache.get(marker) != nonce:
        raise ContactError(gettext('验证已过期，请重新开始。'))
    state_key = _key('challenge', marker, nonce)
    state = cache.get(state_key)
    if not state or state['deadline'] <= time():
        raise ContactError(gettext('验证已过期，请重新开始。'))
    challenge_context = {
        'id': nonce, 'channel': channel, 'old_required': bool(state['old_proof']), 'new_required': bool(state['new_proof']),
    }
    try:
        attempts = cache.incr(f'{state_key}:attempts')
    except ValueError:
        raise ContactError(gettext('验证已过期，请重新开始。')) from None
    if attempts > _MAX_TRIES:
        raise ContactError(gettext('验证次数已达上限，请重新开始。'), status=429)
    old_ok = _check_code(request, 'old_code', nonce, state['old_proof'])
    new_ok = _check_code(request, 'new_code', nonce, state['new_proof'])
    if not (old_ok and new_ok):
        return challenge_context, None

    _verify_directory(grant)
    if (state['deadline'] <= time() or SessionManager.get_authorization(request) != grant
            or cache.get(marker) != nonce or not cache.delete(state_key)):
        raise ContactError(gettext('验证已失效，请重新开始。'))
    return None, _save_verified_contact(grant, channel, state)


def _masked_contact(channel, address):
    if not address:
        return ''
    if channel == 'sms':
        from utils.sms.phone_numbers import mask_sms_number

        return mask_sms_number(address)
    mailbox, domain = address.rsplit('@', 1)
    return f'{mailbox[:1]}***@{domain}'


@never_cache
@csrf_protect
@sensitive_post_parameters('password', 'address', 'old_code', 'new_code')
@require_http_methods(['GET', 'POST'])
def contacts_page(request):
    if not contacts_enabled():
        return render(request, 'contacts.html', {'error': gettext('暂时无法设置备用联系方式。')}, status=404)
    grant = SessionManager.get_authorization(request)
    if not SessionManager.can_operate(grant, 'manage_factors') or grant['provider'] == 'recovery':
        return render(request, 'contacts.html', {'error': gettext('请先登录安全中心。')}, status=403)
    if not authorization_in_directory_scope(grant['username'], grant['stable_id']):
        return render(request, 'contacts.html', {'error': gettext('无法验证企业账号，请重新登录。')}, status=403)

    realm, stable_id = grant['realm'], grant['stable_id']
    channels = _contact_channels(get_config())
    context = {'available': True, 'employee_authenticated': True}
    status = 200
    if request.method == 'POST':
        channel = request.POST.get('channel', '')
        try:
            if channel not in channels:
                raise ContactError(gettext('请选择可用的备用联系方式。'))
            action = request.POST.get('action')
            if action == 'start':
                context['challenge'] = _new_contact_challenge(request, grant, channel)
                context['success'] = gettext('验证码已发送。')
            elif action == 'confirm':
                context['challenge'], change = _confirm_contact(request, grant, channel)
                if change:
                    context['success'] = _CHANGE_MESSAGES[change]
                else:
                    status = 400
                    context['error'] = gettext('验证码不正确，请重新输入。')
            else:
                raise ContactError(gettext('无效的操作。'))
        except ContactError as error:
            context['error'], status = str(error), error.status
        except Exception:
            logger.warning('个人恢复联系方式操作失败')
            context['error'], status = gettext('服务暂不可用，请稍后重试。'), 503
        if status != 200 and channel in channels:
            _audit('contact_verify' if request.POST.get('action') == 'confirm' else 'contact_start', 'failure', grant, channel)

    context['channels'] = [
        {'id': channel, 'label': _CHANNELS[channel],
         'masked': _masked_contact(channel, personal_recovery_contact(realm, stable_id, channel))}
        for channel in channels
    ]
    return render(request, 'contacts.html', context, status=status)
