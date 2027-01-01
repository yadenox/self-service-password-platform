import json
import re
import secrets
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.db import DatabaseError, IntegrityError, transaction
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_POST
from redis.exceptions import RedisError
from webauthn import generate_authentication_options, generate_registration_options, options_to_json
from webauthn import verify_authentication_response, verify_registration_response
from webauthn.helpers import parse_authentication_credential_json, parse_client_data_json, parse_registration_credential_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor
from webauthn.helpers.structs import UserVerificationRequirement

from apps.password_manager.response_handler import ResponseBuilder, SessionManager
from utils.audit_logger import AuditPersistenceError, get_audit_logger
from utils.config.recovery import passkey_rp_id
from utils.rate_limiter import RateLimiter

from . import mfa
from .admin_passkey_models import AdminPasskeyChallenge, AdminPasskeyCredential
from .mfa_models import ConsoleMFA
from .permissions import console_access, console_session


CHALLENGE_LIFETIME = timedelta(minutes=2)
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}\Z')
MAX_CREDENTIAL_ID = 1023
MAX_RESPONSE_SIZE = 64 * 1024


class PasskeyError(Exception):
    def __init__(self, message, code, status=400, *, retry_after=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retry_after = retry_after


def _relying_party():
    origin = getattr(settings, 'PUBLIC_ORIGIN', '')
    return passkey_rp_id(origin), origin


def admin_passkeys_enabled():
    if not getattr(settings, 'CONTROL_ENABLED', False) or not mfa.console_mfa_required():
        return False
    try:
        _relying_party()
    except ValueError:
        return False
    return True


def _credentials(user, rp_id, enrollment_id):
    return AdminPasskeyCredential.objects.filter(user=user, rp_id=rp_id, enrollment_id=enrollment_id)


def _lock_enrollment(user, enrollment, epoch):
    if not ConsoleMFA.objects.select_for_update().filter(
        user=user, user__password=user.password, user__is_active=True,
        factor_epoch=enrollment, session_epoch=epoch,
    ).exclude(encrypted_secret='').exists():
        raise _challenge_error()


def has_admin_passkey(user):
    if not admin_passkeys_enabled() or not user.is_active:
        return False
    enrollment = mfa.console_mfa_enrollment_id(user)
    return bool(enrollment and _credentials(user, _relying_party()[0], enrollment).exists())


def _digest(purpose, *values):
    return salted_hmac(f'control.admin-passkey.{purpose}', json.dumps(values), algorithm='sha256')


def _challenge_error():
    return PasskeyError(gettext('验证请求无效或已过期，请重新开始。'), 'PASSKEY_CHALLENGE_INVALID')


def _challenge_key(request, token, kind, user, origin, *scope):
    session_key = request.session.session_key
    if not session_key or not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise _challenge_error()
    return _digest('challenge', token, kind, session_key, str(user.pk), origin, *map(str, scope)).hexdigest()


def _issue_challenge(request, kind, user, origin, *scope):
    token = secrets.token_urlsafe(32)
    now = timezone.now()
    AdminPasskeyChallenge.objects.filter(expires_at__lte=now).delete()
    challenge = AdminPasskeyChallenge.objects.create(
        pk=_challenge_key(request, token, kind, user, origin, *scope),
        challenge=secrets.token_bytes(32), expires_at=now + CHALLENGE_LIFETIME,
    )
    return token, bytes(challenge.challenge)


def _take_challenge(request, kind, user, origin, *scope):
    key = _challenge_key(request, request.POST.get('challenge_id'), kind, user, origin, *scope)
    rows = AdminPasskeyChallenge.objects.filter(pk=key, expires_at__gt=timezone.now())
    challenge = rows.values_list('challenge', flat=True).first()
    if challenge and rows.filter(challenge=challenge).delete()[0] == 1:
        return bytes(challenge)
    raise _challenge_error()


@sensitive_variables('response', 'credential')
def _parse_credential(request, parser):
    response = request.POST.get('response', '')
    if not response or len(response) > MAX_RESPONSE_SIZE:
        raise ValueError('Invalid response length')
    credential = parser(response)
    if (not 0 < len(credential.raw_id) <= MAX_CREDENTIAL_ID
            or parse_client_data_json(credential.response.client_data_json).cross_origin):
        raise ValueError('Invalid credential')
    return credential


def _options(token, options):
    return ResponseBuilder.json_success(data={'challenge_id': token, 'public_key': json.loads(options_to_json(options))})


def _audit(operation, status, user, *, require_persistence=False):
    get_audit_logger().log_admin_event(
        operation, status, username=user.get_username() if user else '', require_persistence=require_persistence,
    )


def _post(operation, *, login=False):
    access = console_session if login else console_access()

    def decorate(view):
        @sensitive_post_parameters()
        @access
        @require_POST
        @csrf_protect
        @wraps(view)
        def dispatch(request, *args, **kwargs):
            if not admin_passkeys_enabled():
                raise Http404
            user = None
            try:
                pending = mfa.get_pending_console_login(request) if login else None
                if login and pending is None:
                    raise PasskeyError(gettext('请先验证控制台登录密码。'), 'PASSKEY_LOGIN_REQUIRED', 403)
                user = pending.user if login else request.user
                enrollment = mfa.console_mfa_enrollment_id(user)
                if not enrollment:
                    raise PasskeyError(gettext('请先绑定验证器，再使用通行密钥。'), 'PASSKEY_TOTP_REQUIRED', 403)
                return view(request, user, str(enrollment), pending, *args, **kwargs)
            except PasskeyError as error:
                _audit(operation, 'denied', user)
                response = ResponseBuilder.json_error(str(error), error.code)
                response.status_code = error.status
                if error.retry_after is not None:
                    response['Retry-After'] = str(error.retry_after)
                return response
            except (AuditPersistenceError, DatabaseError, OSError, RedisError, RuntimeError):
                _audit(operation, 'failure', user)
                response = ResponseBuilder.json_error(gettext('暂时无法使用通行密钥，请稍后重试。'), 'PASSKEY_UNAVAILABLE')
                response.status_code = 503
                return response
        return dispatch
    return decorate


def _limit_attempts(request, user, kind):
    limiter = RateLimiter()
    limiter.enabled = True
    prefix = f'console:passkey:{kind}'
    for key, limit in ((f'ip:{SessionManager.get_client_ip(request)}', 20), (f'account:{user.pk}', 5)):
        allowed, _, wait = limiter.check_rate_limit(f'{prefix}:{key}', limit, 300)
        if not allowed:
            raise PasskeyError(gettext('操作次数过多，请稍后重试。'), 'PASSKEY_RATE_LIMITED', 429, retry_after=wait)


def _confirm_totp(request, user):
    _limit_attempts(request, user, 'management')
    epoch = mfa.console_mfa_epoch(user)
    if not epoch or not mfa.verify_console_totp(user, request.POST.get('code', ''), expected_epoch=epoch):
        raise PasskeyError(gettext('请输入验证器当前显示的有效验证码。'), 'PASSKEY_TOTP_INVALID', 403)
    return epoch


@console_access()
@require_GET
def manage(request):
    if not admin_passkeys_enabled():
        raise Http404
    enrollment = mfa.console_mfa_enrollment_id(request.user)
    rp_id, _ = _relying_party()
    return render(request, 'control/admin_passkey_manage.html', {
        'enrolled': bool(enrollment),
        'passkeys': _credentials(request.user, rp_id, enrollment).order_by('-created_at') if enrollment else (),
    })


@_post('console_passkey_register')
def registration_begin(request, user, enrollment, pending):
    epoch = _confirm_totp(request, user)
    rp_id, origin = _relying_party()
    token, challenge = _issue_challenge(request, 'register', user, origin, enrollment, epoch)
    records = _credentials(user, rp_id, enrollment)
    display_name = getattr(request, 'console_display_name', user.get_username())
    options = generate_registration_options(
        rp_id=rp_id, rp_name=gettext('管理控制台'),
        user_id=_digest('user', str(user.pk), rp_id, enrollment).digest(),
        user_name=display_name, user_display_name=display_name,
        challenge=challenge, timeout=int(CHALLENGE_LIFETIME.total_seconds() * 1000),
        authenticator_selection=AuthenticatorSelectionCriteria(user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=bytes(value))
                             for value in records.values_list('credential_id', flat=True)],
    )
    return _options(token, options)


@_post('console_passkey_register')
@sensitive_variables('credential', 'verified')
def registration_finish(request, user, enrollment, pending):
    rp_id, origin = _relying_party()
    epoch = mfa.console_mfa_epoch(user)
    challenge = _take_challenge(request, 'register', user, origin, enrollment, epoch)
    try:
        credential = _parse_credential(request, parse_registration_credential_json)
        verified = verify_registration_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=rp_id,
            expected_origin=origin, require_user_verification=True,
        )
    except (WebAuthnException, AttributeError, KeyError, TypeError, ValueError):
        raise PasskeyError(gettext('未能添加通行密钥，请重新开始。'), 'PASSKEY_REGISTRATION_FAILED') from None
    try:
        with transaction.atomic():
            _lock_enrollment(user, enrollment, epoch)
            AdminPasskeyCredential.objects.create(
                user=user, rp_id=rp_id, enrollment_id=enrollment, credential_id=verified.credential_id,
                public_key=verified.credential_public_key, sign_count=verified.sign_count,
                user_handle=_digest('user', str(user.pk), rp_id, enrollment).digest(),
            )
            _audit('console_passkey_register', 'success', user, require_persistence=True)
    except IntegrityError:
        raise PasskeyError(gettext('此通行密钥已添加。'), 'PASSKEY_ALREADY_REGISTERED', 409) from None
    return ResponseBuilder.json_success(gettext('通行密钥已添加。'))


@_post('console_passkey_remove')
def remove(request, user, enrollment, pending, credential_id):
    epoch = _confirm_totp(request, user)
    with transaction.atomic():
        _lock_enrollment(user, enrollment, epoch)
        removed, _ = _credentials(user, _relying_party()[0], enrollment).filter(pk=credential_id).delete()
        if not removed:
            raise PasskeyError(gettext('找不到此通行密钥。'), 'PASSKEY_NOT_FOUND', 404)
        _audit('console_passkey_remove', 'success', user, require_persistence=True)
    return ResponseBuilder.json_success(gettext('通行密钥已移除。'))


@_post('console_passkey_login', login=True)
def login_begin(request, user, enrollment, pending):
    rp_id, origin = _relying_party()
    records = _credentials(user, rp_id, enrollment).values_list('credential_id', flat=True)
    credentials = [PublicKeyCredentialDescriptor(id=bytes(value)) for value in records]
    if not credentials:
        raise PasskeyError(gettext('该账号暂无可用的通行密钥。'), 'PASSKEY_NOT_FOUND', 404)
    _limit_attempts(request, user, 'login')
    token, challenge = _issue_challenge(request, 'login', user, origin, enrollment, pending.epoch, pending.nonce)
    options = generate_authentication_options(
        rp_id=rp_id, challenge=challenge, timeout=int(CHALLENGE_LIFETIME.total_seconds() * 1000),
        allow_credentials=credentials, user_verification=UserVerificationRequirement.REQUIRED,
    )
    return _options(token, options)


@_post('console_passkey_login', login=True)
@sensitive_variables('credential', 'verified')
def login_finish(request, user, enrollment, pending):
    rp_id, origin = _relying_party()
    challenge = _take_challenge(request, 'login', user, origin, enrollment, pending.epoch, pending.nonce)
    try:
        credential = _parse_credential(request, parse_authentication_credential_json)
        with transaction.atomic():
            _lock_enrollment(user, enrollment, pending.epoch)
            records = _credentials(user, rp_id, enrollment)
            record = records.select_for_update().filter(credential_id=credential.raw_id).first()
            handle = credential.response.user_handle
            if record is None or handle is not None and not secrets.compare_digest(bytes(record.user_handle), handle):
                raise ValueError('Invalid credential owner')
            verified = verify_authentication_response(
                credential=credential, expected_challenge=challenge, expected_rp_id=rp_id,
                expected_origin=origin, credential_public_key=bytes(record.public_key),
                credential_current_sign_count=record.sign_count, require_user_verification=True,
            )
            if records.filter(pk=record.pk, sign_count=record.sign_count).update(
                sign_count=verified.new_sign_count, last_used_at=timezone.now(),
            ) != 1:
                raise ValueError('Credential changed')
            _audit('console_passkey_login', 'success', user, require_persistence=True)
            if not mfa.complete_pending_console_login(request, pending, method='passkey'):
                raise _challenge_error()
    except (WebAuthnException, AttributeError, KeyError, TypeError, ValueError):
        raise PasskeyError(gettext('通行密钥未通过验证，请重试或使用验证器。'), 'PASSKEY_LOGIN_FAILED', 403) from None
    return ResponseBuilder.json_success(data={'redirect': reverse('console_home')})
