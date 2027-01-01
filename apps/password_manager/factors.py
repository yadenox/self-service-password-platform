import json
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import wraps
from math import ceil
from time import time

import pyotp
import segno
from cryptography.fernet import Fernet
from django.utils.translation import gettext
from django.conf import settings
from django.core.cache import cache
from django.core.mail import send_mail
from django.db import transaction
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from apps.password_manager.notifications import directory_recipient
from apps.password_manager.recovery_methods import recovery_groups
from apps.password_manager.identity_scope import authorization_in_directory_scope
from apps.password_manager.response_handler import ResponseBuilder, SessionManager
from apps.password_manager.security_notifications import notify_security_change
from utils.audit_logger import get_audit_logger
from utils.config import get_config
from utils.config.realms import current_realm
from utils.ldap.errors import LDAPException
from utils.ldap.factory import LDAPFactory
from utils.logger_factory import get_logger
from utils.mfa_otp import verify_external_otp as verify_radius_otp
from utils.rate_limiter import RateLimiter, cache_supports_atomic_operations
from utils.sms.code_manager import DeliveryCodeManager
from utils.sms.errors import SMSException


logger = get_logger(__name__)
audit_logger = get_audit_logger()
RECOVERY_LIFETIME = timedelta(minutes=10)


class FactorError(Exception):
    def __init__(self, code, message, *, wait_seconds=None):
        super().__init__(message)
        self.code = code
        self.data = {'wait_seconds': wait_seconds} if wait_seconds is not None else {}


class EmailCodeManager(DeliveryCodeManager):
    namespace = 'email'
    address_kind = 'email'
    config_address_kind = 'email'
    config_prefix = 'mfa.email'

    def __init__(self):
        super().__init__()
        if not 6 <= self.code_length <= 12 or self.code_type != 'numeric':
            raise FactorError('EMAIL_CONFIG_ERROR', gettext('邮件验证码配置无效'))


def required_factors():
    config = get_config()
    return [factor for factor in ('email', 'totp', 'radius') if config.get(f'mfa.{factor}.enabled', False)]


def recovery_method_enabled(method):
    return any(method in group for operation in ('reset', 'unlock') for group in recovery_groups(operation))


def totp_enabled():
    return 'totp' in required_factors() or recovery_method_enabled('totp')


def _grant(request, *, form=False, permission='oauth_factors'):
    grant = SessionManager.get_authorization(request)
    if not (
        grant
        and SessionManager.can_operate(grant, permission)
        and grant.get('username')
        and grant.get('stable_id')
        and grant.get('provider')
        and grant.get('code')
        and grant.get('realm') == current_realm()
        and cache_supports_atomic_operations()
    ):
        raise FactorError('AUTH_EXPIRED', gettext('本次验证已过期，请重新验证身份。'))
    if form and (
        request.POST.get('username') != grant['username']
        or not constant_time_compare(request.POST.get('code', ''), grant['code'])
    ):
        raise FactorError('AUTH_EXPIRED', gettext('本次验证已过期，请重新验证身份。'))
    if not authorization_in_directory_scope(grant['username'], grant['stable_id']):
        raise FactorError('AUTH_EXPIRED', gettext('本次验证已过期，请重新验证身份。'))
    return grant


def _scope(grant):
    return [grant['realm'], grant['stable_id']]


def _digest(kind, values):
    payload = json.dumps(values, separators=(',', ':'))
    return salted_hmac(f'password-manager.mfa.{kind}', payload, algorithm='sha256').hexdigest()


def _key(kind, values):
    return f'mfa:{kind}:{_digest(kind, values)}'


def _grant_key(kind, grant):
    return _key(kind, [*_scope(grant), grant['username'], grant['provider'], grant['code']])


def _remaining(grant):
    seconds = ceil(grant['expires_at'] - time())
    if seconds <= 0:
        raise FactorError('AUTH_EXPIRED', gettext('本次验证已过期，请重新验证身份。'))
    return seconds


def _audit(status, factor, grant):
    audit_logger.log_mfa_event(
        status, method=factor, realm=grant['realm'], stable_id=grant['stable_id'],
        username=grant.get('username', ''),
    )


def _totp_records(grant):
    if not getattr(settings, 'CONTROL_ENABLED', False):
        raise FactorError('TOTP_UNAVAILABLE', gettext('验证器暂时不可用，请联系 IT 服务台。'))
    from apps.control.factor_models import TotpEnrollment

    return TotpEnrollment.objects.filter(realm=grant['realm'], stable_id=grant['stable_id'])


@contextmanager
def _totp_identity_lock(grant):
    from apps.control.factor_models import TotpRecoveryCode

    # An existing administrator recovery record also serializes changes to this identity.
    with transaction.atomic():
        recovery, temporary = TotpRecoveryCode.objects.select_for_update().get_or_create(
            realm=grant['realm'], stable_id=grant['stable_id'],
            defaults={'code_digest': '', 'expires_at': datetime.now(timezone.utc)},
        )
        yield recovery
        if temporary:
            recovery.delete()


def verified_factors(request, username):
    """Return the enabled factors already verified for this OAuth grant."""
    try:
        required = required_factors()
        if not required:
            return []
        grant = _grant(request)
        if grant['username'] != username:
            return []
        verified = []
        if 'email' in required and cache.get(_grant_key('email-verified', grant)) is True:
            verified.append('email')
        if 'totp' in required:
            enrollment_id = cache.get(_grant_key('totp-verified', grant))
            if enrollment_id and _totp_records(grant).filter(pk=enrollment_id).exists():
                verified.append('totp')
        if 'radius' in required and cache.get(_grant_key('radius-verified', grant)) is True:
            verified.append('radius')
        return verified
    except FactorError:
        return []
    except Exception:
        logger.warning('附加验证状态不可用')
        return []


def check_factors(request, username):
    """Check all required proofs against the active OAuth grant."""
    try:
        return set(required_factors()).issubset(verified_factors(request, username))
    except Exception:
        return False


def _factor_post(factor, *, manage=False):
    def decorate(view):
        @never_cache
        @require_POST
        @wraps(view)
        def dispatch(request):
            grant = None
            try:
                enabled = totp_enabled() if manage else factor in required_factors()
                if not enabled:
                    raise FactorError('FACTOR_DISABLED', gettext('此验证方式未启用'))
                permission = 'manage_factors' if manage else 'oauth_factors'
                grant = _grant(request, form=True, permission=permission)
                return view(request, grant)
            except SMSException as error:
                if grant:
                    _audit('rejected', factor, grant)
                code = error.error_code.value.removeprefix('SMS_')
                message = gettext(error.get_user_message().replace('短信', '邮件'))
                return ResponseBuilder.json_error(message, f'EMAIL_{code}')
            except FactorError as error:
                if grant:
                    _audit('rejected', factor, grant)
                return ResponseBuilder.json_error(str(error), error.code, data=error.data)
            except Exception:
                logger.warning('处理附加验证请求失败')
                return ResponseBuilder.json_error(gettext('验证服务暂时不可用，请稍后重试'), 'FACTOR_UNAVAILABLE')
        return dispatch
    return decorate


def _directory_value(grant, *, password=None, recipient=False):
    try:
        with LDAPFactory.create_adapter() as adapter:
            identity = adapter.resolve_identity(grant['username'])
            if identity['stable_id'] != grant['stable_id']:
                raise FactorError('DIRECTORY_IDENTITY_CHANGED', gettext('账号信息有变，请重新验证身份。'))
            if password is not None:
                valid, _ = adapter.authenticate(identity['username'], password)
                if valid and adapter.resolve_identity(identity['username'])['stable_id'] != grant['stable_id']:
                    raise FactorError('DIRECTORY_IDENTITY_CHANGED', gettext('账号信息有变，请重新验证身份。'))
                return valid
            return directory_recipient(adapter, identity['username']) if recipient else True
    except LDAPException:
        raise FactorError('DIRECTORY_VERIFICATION_FAILED', gettext('未能验证企业账号。')) from None


def _challenge_scope(grant):
    return grant['username'], grant['stable_id'], grant['code'], grant['expires_at']


@_factor_post('email')
def email_send(request, grant):
    if cache.get(_grant_key('email-verified', grant)):
        raise FactorError('EMAIL_ALREADY_VERIFIED', gettext('本次操作已完成邮件验证。'))
    address = _directory_value(grant, recipient=True)
    if not address:
        raise FactorError('EMAIL_ADDRESS_UNAVAILABLE', gettext('企业账号缺少有效邮箱，请联系 IT 服务台。'))

    manager = EmailCodeManager()
    wait_seconds = manager.reserve_send(address.casefold())
    if wait_seconds:
        raise FactorError('EMAIL_RATE_LIMITED', gettext('发送过于频繁，请稍后重试'), wait_seconds=wait_seconds)
    challenge = manager.start_challenge(*_challenge_scope(grant))
    code = manager.generate_code()
    try:
        sent = send_mail(
            gettext('账号自助服务验证码'),
            gettext('您的邮件验证码为 %(code)s。请在有效期内完成验证。') % {'code': code},
            None, [address],
        )
    except Exception:
        raise FactorError('EMAIL_SEND_FAILED', gettext('邮件发送失败，请稍后重试')) from None
    if sent != 1:
        raise FactorError('EMAIL_SEND_FAILED', gettext('邮件发送失败，请稍后重试'))
    timeout = manager.record_delivery(challenge, address, code, grant['expires_at'])
    mailbox, domain = address.rsplit('@', 1)
    return ResponseBuilder.json_success(gettext('验证码已发送，请查收邮件'), {
        'email': f'{mailbox[:1]}***@{domain}',
        'expire_seconds': timeout, 'wait_seconds': manager.send_interval, 'code_length': manager.code_length,
    })


@_factor_post('email')
def email_verify(request, grant):
    code = request.POST.get('email_code', '').strip()
    if not code:
        raise FactorError('EMAIL_CODE_REQUIRED', gettext('请输入邮件验证码'))
    address = EmailCodeManager().verify_code(*_challenge_scope(grant), code)
    if address != _directory_value(grant, recipient=True):
        raise FactorError('EMAIL_ADDRESS_CHANGED', gettext('邮箱信息有变，请重新验证身份。'))
    cache.set(_grant_key('email-verified', grant), True, _remaining(grant))
    _audit('verified', 'email', grant)
    return ResponseBuilder.json_success(gettext('邮件验证成功'), {'verified': True})


@sensitive_post_parameters('radius_code', 'code')
@_factor_post('radius')
def radius_verify(request, grant):
    codes = request.POST.getlist('radius_code')
    if (len(codes) != 1 or not 6 <= len(codes[0]) <= 12
            or not codes[0].isascii() or not codes[0].isdecimal()):
        raise FactorError('RADIUS_CODE_INVALID', gettext('请输入 6 至 12 位数字的一次性验证码。'))

    proof = _grant_key('radius-verified', grant)
    _remaining(grant)
    if cache.get(proof) is not True:
        limiter = RateLimiter()
        limiter.enabled = True
        allowed, _, wait = limiter.check_rate_limit(_key('radius-limit', _scope(grant)), 5, 300)
        if not allowed:
            raise FactorError('RADIUS_RATE_LIMITED', gettext('请求过于频繁，请稍后重试'), wait_seconds=wait)
        try:
            accepted = verify_radius_otp(get_config(), grant['realm'], grant['username'], codes[0])
        except Exception:
            raise FactorError('RADIUS_UNAVAILABLE', gettext('RADIUS 验证暂时不可用，请稍后重试。')) from None
        if not accepted:
            raise FactorError('RADIUS_REJECTED', gettext('一次性验证码未通过验证。'))
        cache.set(proof, True, _remaining(grant))
        _audit('verified', 'radius', grant)
    return ResponseBuilder.json_success(gettext('企业令牌验证成功。'), {'verified': True})


def _totp_rate_limit(grant, action):
    config = get_config()
    limiter = RateLimiter()
    limiter.enabled = True
    allowed, _, wait_seconds = limiter.check_rate_limit(
        _key(f'totp-limit-{action}', _scope(grant)),
        max_attempts=config.get('mfa.totp.verify_max_attempts', 5),
        window_seconds=config.get('mfa.totp.rate_limit_seconds', 300),
    )
    if not allowed:
        raise FactorError('TOTP_RATE_LIMITED', gettext('请求过于频繁，请稍后重试'), wait_seconds=wait_seconds)


def _totp_cipher():
    return Fernet(get_config().get('mfa.totp.fernet_key', '').encode())


def _encrypt_secret(grant, secret):
    return _totp_cipher().encrypt(json.dumps([*_scope(grant), secret]).encode()).decode()


def _decrypt_secret(grant, ciphertext):
    realm, stable_id, secret = json.loads(_totp_cipher().decrypt(ciphertext.encode()))
    if [realm, stable_id] != _scope(grant):
        raise FactorError('TOTP_UNAVAILABLE', gettext('验证器暂时不可用，请联系 IT 服务台。'))
    return secret


def _totp_time_step(grant, ciphertext, code):
    if len(code) != 6 or not code.isascii() or not code.isdecimal():
        raise FactorError('TOTP_CODE_INVALID', gettext('请输入六位验证器动态码。'))
    totp = pyotp.TOTP(_decrypt_secret(grant, ciphertext))
    now = datetime.fromtimestamp(time(), tz=timezone.utc)
    if not totp.verify(code, for_time=now):
        raise FactorError('TOTP_CODE_INVALID', gettext('动态码未通过验证，请输入验证器当前显示的动态码。'))
    return totp.timecode(now)


def _consume_recovery(grant, submitted):
    from apps.control.factor_models import TotpRecoveryCode

    return TotpRecoveryCode.objects.filter(
        realm=grant['realm'], stable_id=grant['stable_id'],
        code_digest=_digest('recovery-code', [*_scope(grant), submitted]),
        expires_at__gt=datetime.now(timezone.utc),
    ).update(code_digest='') == 1


@never_cache
@require_GET
def totp_status(request):
    from apps.password_manager.personal_codes import has_personal_codes

    try:
        grant = _grant(request, permission='manage_factors')
        enabled = totp_enabled()
        enrolled = enabled and _totp_records(grant).exists()
        remaining = 0
        if enabled and not enrolled:
            marker = cache.get(_grant_key('totp-pending', grant))
            pending = cache.get(marker) if marker else None
            if pending is not None:
                remaining = max(0, min(_remaining(grant), ceil(pending['expires_at'] - time())))
        return ResponseBuilder.json_success(data={
            'enabled': enabled, 'enrolled': enrolled,
            'recovery_code_available': enrolled and has_personal_codes(grant),
            'enrollment_pending': remaining > 0, 'enrollment_remaining_seconds': remaining,
        })
    except FactorError as error:
        return ResponseBuilder.json_error(str(error), error.code)
    except Exception:
        return ResponseBuilder.json_error(gettext('验证器暂时不可用，请稍后重试。'), 'TOTP_UNAVAILABLE')


@_factor_post('totp', manage=True)
def totp_start(request, grant):
    _totp_rate_limit(grant, 'start')
    if _totp_records(grant).exists():
        raise FactorError('TOTP_ALREADY_ENROLLED', gettext('此账号已绑定验证器。'))

    marker = _grant_key('totp-pending', grant)
    if cache.get(marker):
        raise FactorError('TOTP_ENROLLMENT_PENDING', gettext('已有一项待完成的验证器设置。'))
    password = request.POST.get('password', '')
    recovery_code = request.POST.get('recovery_code', '').strip()
    if bool(password) == bool(recovery_code):
        raise FactorError('TOTP_ENROLLMENT_AUTH_REQUIRED', gettext('请输入当前密码，或使用管理员发放的恢复码。'))
    if password:
        authorized = _directory_value(grant, password=password)
    else:
        _directory_value(grant)
        authorized = _consume_recovery(grant, recovery_code)
    if not authorized:
        raise FactorError('TOTP_ENROLLMENT_AUTH_FAILED', gettext('当前密码或管理员恢复码未通过验证。'))
    secret = pyotp.random_base32()
    config = get_config()
    label = f"{grant['username']}@{grant['realm']}"
    uri = pyotp.TOTP(secret).provisioning_uri(name=label, issuer_name=config.get(
        'mfa.totp.issuer', 'Self-Service Password',
    ))
    try:
        qr_data_url = segno.make_qr(uri).png_data_uri(scale=6)
    except segno.DataOverflowError:
        qr_data_url = None

    timeout = min(config.get('mfa.totp.enrollment_expire_seconds', 300), _remaining(grant))
    ciphertext = _encrypt_secret(grant, secret)
    pending_record = _key('totp-pending-secret', [*_scope(grant), secrets.token_urlsafe(24)])
    with _totp_identity_lock(grant):
        if _totp_records(grant).exists():
            raise FactorError('TOTP_ALREADY_ENROLLED', gettext('此账号已绑定验证器。'))
        if not cache.add(marker, pending_record, timeout):
            raise FactorError('TOTP_ENROLLMENT_PENDING', gettext('已有一项待完成的验证器设置。'))
        cache.set(pending_record, {'ciphertext': ciphertext, 'expires_at': time() + timeout}, timeout)

    return ResponseBuilder.json_success(gettext('请在验证器中添加账号，再输入当前动态码。'), {
        'secret': secret, 'provisioning_uri': uri, 'qr_data_url': qr_data_url, 'expire_seconds': timeout,
    })


@_factor_post('totp', manage=True)
def totp_confirm(request, grant):
    _totp_rate_limit(grant, 'confirm')
    records = _totp_records(grant)
    marker = _grant_key('totp-pending', grant)
    pending_record = cache.get(marker)
    pending = cache.get(pending_record) if pending_record else None
    if not pending or pending['expires_at'] <= time():
        raise FactorError('TOTP_ENROLLMENT_EXPIRED', gettext('本次设置已过期，请重新绑定验证器。'))
    ciphertext = pending['ciphertext']
    step = _totp_time_step(grant, ciphertext, request.POST.get('totp_code', '').strip())
    identity = {'realm': grant['realm'], 'stable_id': grant['stable_id']}
    with _totp_identity_lock(grant) as recovery:
        _remaining(grant)
        if (pending['expires_at'] <= time() or cache.get(marker) != pending_record
                or not cache.delete(pending_record)):
            raise FactorError('TOTP_ENROLLMENT_EXPIRED', gettext('本次设置已过期，请重新绑定验证器。'))
        _, created = records.get_or_create(
            **identity, defaults={'encrypted_secret': ciphertext, 'last_time_step': step},
        )
        if not created:
            raise FactorError('TOTP_ALREADY_ENROLLED', gettext('此账号已绑定验证器。'))
        if recovery.code_digest:
            recovery.code_digest = ''
            recovery.save(update_fields=['code_digest'])
        cache.delete(marker)
    _audit('enrolled', 'totp', grant)
    notify_security_change(grant, 'authenticator_bound')
    return ResponseBuilder.json_success(gettext('验证器已绑定。'), {'enrolled': True})


def _totp_submission(grant, code):
    _totp_rate_limit(grant, 'verify')
    records = _totp_records(grant)
    enrollment = records.first()
    if enrollment is None:
        raise FactorError('TOTP_NOT_ENROLLED', gettext('此账号尚未绑定验证器。'))
    step = _totp_time_step(grant, enrollment.encrypted_secret, code)
    return records.filter(pk=enrollment.pk, last_time_step__lt=step), enrollment.pk, step


def verify_recovery_totp(realm, stable_id, code):
    """Use an enrolled authenticator for directory recovery without creating an OAuth proof."""
    if not isinstance(code, str) or not stable_id or realm != current_realm():
        return False
    if not recovery_method_enabled('totp') or not cache_supports_atomic_operations():
        return False
    try:
        identity = {'realm': realm, 'stable_id': stable_id}
        records, _, step = _totp_submission(identity, code.strip())
        return records.update(last_time_step=step) == 1
    except FactorError:
        return False
    except Exception:
        logger.warning('找回密码的动态口令验证暂不可用')
        return False


@_factor_post('totp')
def totp_verify(request, grant):
    records, enrollment_id, step = _totp_submission(grant, request.POST.get('totp_code', '').strip())
    remaining = _remaining(grant)
    if records.update(last_time_step=step) != 1:
        raise FactorError('TOTP_CODE_REUSED', gettext('当前动态码已使用，请等待下一个。'))
    cache.set(_grant_key('totp-verified', grant), enrollment_id, remaining)
    _audit('verified', 'totp', grant)
    return ResponseBuilder.json_success(gettext('验证器动态码已通过验证。'), {'verified': True})


@sensitive_post_parameters('password', 'totp_code', 'recovery_code', 'code')
@_factor_post('totp', manage=True)
def totp_revoke(request, grant):
    from apps.password_manager.personal_codes import personal_codes_enabled, verify_personal_code

    totp_code = request.POST.get('totp_code', '').strip()
    recovery_code = request.POST.get('recovery_code', '').strip()
    if (bool(totp_code) == bool(recovery_code) or len(request.POST.getlist('totp_code')) > 1
            or len(request.POST.getlist('recovery_code')) > 1):
        raise FactorError('TOTP_REVOKE_PROOF_REQUIRED', gettext('请输入验证器动态码或备用恢复码，任选一种。'))
    if recovery_code:
        if not personal_codes_enabled():
            raise FactorError('TOTP_RECOVERY_CODE_INVALID', gettext('暂时无法使用此备用恢复码。'))
        _totp_rate_limit(grant, 'revoke')
        records = _totp_records(grant)
        enrollment_id = records.values_list('pk', flat=True).first()
        if enrollment_id is None:
            raise FactorError('TOTP_NOT_ENROLLED', gettext('此账号尚未绑定验证器。'))
        records = records.filter(pk=enrollment_id)
    else:
        records, _, _ = _totp_submission(grant, totp_code)

    password = request.POST.get('password', '')
    if not password or not _directory_value(grant, password=password):
        raise FactorError('TOTP_ENROLLMENT_AUTH_FAILED', gettext('当前密码验证失败'))
    _remaining(grant)
    with transaction.atomic():
        if records.delete()[0] != 1:
            if recovery_code:
                raise FactorError('TOTP_NOT_ENROLLED', gettext('当前绑定已变更，请刷新后重试'))
            raise FactorError('TOTP_CODE_REUSED', gettext('当前动态码已使用，请等待下一个。'))
        if recovery_code and not verify_personal_code(grant['realm'], grant['stable_id'], recovery_code):
            raise FactorError('TOTP_RECOVERY_CODE_INVALID', gettext('备用恢复码无效或已使用。'))
    cache.delete(_grant_key('totp-verified', grant))
    _audit('disabled', 'totp', grant)
    notify_security_change(grant, 'authenticator_unbound')
    return ResponseBuilder.json_success(gettext('验证器已解绑。'), {'enrolled': False})


def issue_totp_recovery(realm, stable_id):
    from apps.control.factor_models import TotpRecoveryCode

    if not totp_enabled() or not cache_supports_atomic_operations():
        raise FactorError('TOTP_UNAVAILABLE', '动态口令服务不可用')
    grant = {'realm': realm, 'stable_id': stable_id}
    records = _totp_records(grant)
    _totp_cipher()
    token = secrets.token_urlsafe(32)
    digest = _digest('recovery-code', [*_scope(grant), token])
    now = datetime.now(timezone.utc)
    with transaction.atomic():
        TotpRecoveryCode.objects.filter(realm=realm, expires_at__lte=now).delete()
        _, created = TotpRecoveryCode.objects.get_or_create(
            realm=realm, stable_id=stable_id,
            defaults={'code_digest': digest, 'expires_at': now + RECOVERY_LIFETIME},
        )
        if not created:
            raise FactorError('TOTP_RECOVERY_PENDING', '该账号已有未过期的恢复申请')
        records.delete()
    _audit('disabled', 'totp', grant)
    return token
