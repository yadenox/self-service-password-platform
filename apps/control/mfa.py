import re
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from datetime import timedelta
from secrets import token_hex, token_urlsafe
from uuid import uuid4

import pyotp
import segno
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.core.cache import cache
from django.db import transaction
from django.middleware.csrf import rotate_token
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from utils.audit_logger import get_audit_logger
from utils.rate_limiter import cache_supports_atomic_operations

from .mfa_models import ConsoleMFA


_PENDING = 'console_mfa_pending'
_SEED = 'console_mfa_enrollment'
_SESSION_EPOCH = 'console_mfa_session_epoch'
_VERIFIED_AT = 'console_mfa_verified_at'
_PENDING_AGE = 5 * 60
_FRESH_AGE = 5 * 60
ACTIVATION_MINUTES = 30
_RECOVERY_COUNT = 10
_ACTIVATION_RE = re.compile(r'[A-Za-z0-9_-]{43}')
_TOTP_RE = re.compile(r'[0-9]{6}')
_RECOVERY_RE = re.compile(r'[0-9A-F]{20}')


class ConsoleMFAError(Exception):
    pass


@dataclass(frozen=True, repr=False)
class PendingConsoleLogin:
    user: object
    nonce: str
    epoch: str
    directory_roles: tuple | None = None


def console_mfa_required():
    return getattr(settings, 'CONSOLE_MFA_REQUIRED', True)


def _has_console_role(user):
    from .permissions import roles_for

    system, realms = roles_for(user)
    return system or bool(realms)


def _enrolled(user):
    return ConsoleMFA.objects.filter(user=user).exclude(encrypted_secret='')


def console_mfa_enrolled(user):
    return _enrolled(user).exists()


def console_mfa_epoch(user):
    value = _enrolled(user).values_list('session_epoch', flat=True).first()
    return str(value) if value is not None else None


def console_mfa_enrollment_id(user):
    value = _enrolled(user).values_list('factor_epoch', flat=True).first()
    return str(value) if value is not None else None


def console_mfa_session_valid(request):
    if not console_mfa_required():
        return True
    session_epoch = request.session.get(_SESSION_EPOCH)
    current_epoch = console_mfa_epoch(request.user)
    return current_epoch is not None and isinstance(session_epoch, str) and constant_time_compare(
        session_epoch, current_epoch,
    )


def recent_console_mfa(request):
    if not console_mfa_required():
        return True
    verified_at = request.session.get(_VERIFIED_AT)
    return (isinstance(verified_at, (int, float)) and 0 <= _now() - verified_at <= _FRESH_AGE
            and request.user.is_authenticated and console_mfa_session_valid(request))


def _now():
    return timezone.now().timestamp()


def _audit(operation, status, user, *, require_persistence=True):
    get_audit_logger().log_admin_event(
        operation, status, username=user.get_username(), require_persistence=require_persistence,
    )


def _digest(kind, state, value):
    scope = f'{state.user_id}:{state.factor_epoch}:{value}'
    return salted_hmac(f'sspp.console.mfa.{kind}', scope, algorithm='sha256').hexdigest()


def _cipher(state):
    salt = f'sspp.console.mfa.encryption.{state.factor_epoch}'
    key = salted_hmac(salt, str(state.user_id), algorithm='sha256').digest()
    return Fernet(urlsafe_b64encode(key))


@sensitive_variables()
def issue_console_activation(user, *, reset=False):
    if not user.is_active or not _has_console_role(user):
        raise ConsoleMFAError('账号没有控制台角色。')
    with transaction.atomic():
        state, _ = ConsoleMFA.objects.select_for_update().get_or_create(user=user)
        if state.encrypted_secret and not reset:
            raise ConsoleMFAError('此账号已绑定动态口令。')
        if reset:
            from .admin_passkey_models import AdminPasskeyCredential

            AdminPasskeyCredential.objects.filter(user=user).delete()
            state.factor_epoch = uuid4()
            state.encrypted_secret = ''
            state.last_time_step = -1
            state.recovery_digests = []
        token = token_urlsafe(32)
        state.session_epoch = uuid4()
        state.activation_digest = _digest('activation', state, token)
        state.activation_expires_at = timezone.now() + timedelta(minutes=ACTIVATION_MINUTES)
        state.save()
        _audit('console_mfa_reset' if reset else 'console_mfa_issue_activation', 'success', user)
    return token


def revoke_console_sessions(user):
    with transaction.atomic():
        ConsoleMFA.objects.filter(user=user).update(session_epoch=uuid4())
        _audit('console_mfa_revoke_sessions', 'success', user)


@sensitive_variables()
def begin_pending_console_login(request, user, *, directory_binding=None):
    from .directory_login import DIRECTORY_SESSION_KEY, employee_binding_matches
    from .directory_roles import is_directory_user

    if is_directory_user(user) != (directory_binding is not None):
        raise ConsoleMFAError('此账号的登录来源无效。')
    if directory_binding is not None and not employee_binding_matches(request, directory_binding, recheck=True):
        raise ConsoleMFAError('员工登录已失效。')
    state, _ = ConsoleMFA.objects.get_or_create(user=user)
    request.session.flush()
    if directory_binding is not None:
        request.session[DIRECTORY_SESSION_KEY] = directory_binding
    request.session[_PENDING] = {
        'user': str(user.pk), 'nonce': token_urlsafe(32), 'epoch': str(state.session_epoch),
        'password_proof': user.get_session_auth_hash(), 'started_at': _now(),
    }
    request.session.set_expiry(_PENDING_AGE)
    rotate_token(request)
    return bool(state.encrypted_secret)


@sensitive_variables()
def get_pending_console_login(request):
    from .directory_login import DIRECTORY_SESSION_KEY, directory_console_roles
    from .directory_roles import is_directory_user

    pending = request.session.get(_PENDING)
    if not console_mfa_required() or not isinstance(pending, dict) or request.user.is_authenticated:
        return None
    started_at = pending.get('started_at')
    if not isinstance(started_at, (int, float)) or not 0 <= _now() - started_at <= _PENDING_AGE:
        return None
    user = get_user_model()._default_manager.filter(pk=pending['user'], is_active=True).first()
    if user is None or not constant_time_compare(user.get_session_auth_hash(), pending['password_proof']):
        return None
    epoch = ConsoleMFA.objects.filter(user=user).values_list('session_epoch', flat=True).first()
    if str(epoch) != pending['epoch']:
        return None
    current_roles = None
    if request.session.get(DIRECTORY_SESSION_KEY) is not None or is_directory_user(user):
        current_roles = directory_console_roles(request, user)
        if current_roles is None:
            request.session.flush()
            return None
    elif not _has_console_role(user):
        return None
    return PendingConsoleLogin(user, pending['nonce'], pending['epoch'], current_roles)


@sensitive_variables()
def complete_pending_console_login(request, pending, *, method):
    from .directory_login import DIRECTORY_SESSION_KEY
    from .permissions import SESSION_AGE, SESSION_REALM, roles_for

    current = get_pending_console_login(request)
    if (method not in ('totp', 'recovery', 'activation', 'passkey') or current is None
            or current.nonce != pending.nonce or current.epoch != pending.epoch
            or current.user.pk != pending.user.pk or console_mfa_epoch(current.user) != current.epoch
            or not cache_supports_atomic_operations()):
        return False
    # Only one request can promote a password challenge to a logged-in session.
    key = salted_hmac('sspp.console.mfa.pending.used', current.nonce, algorithm='sha256').hexdigest()
    if not cache.add(f'console-mfa:pending-used:{key}', True, timeout=_PENDING_AGE):
        return False
    system, realms = current.directory_roles if current.directory_roles is not None else roles_for(current.user)
    if not (system or realms):
        return False
    username = current.user.get_username()
    source_realm = None
    if current.directory_roles is not None:
        employee = request.console_employee_identity
        username, source_realm = employee.username, employee.realm
    selected = source_realm if source_realm in realms else next(iter(realms), None)
    get_audit_logger().log_admin_event(
        'console_login', 'success', username=username, realm=selected or source_realm or '',
        require_persistence=True,
    )
    directory_binding = request.session.get(DIRECTORY_SESSION_KEY)
    request.session.clear()
    login(request, current.user, backend='django.contrib.auth.backends.ModelBackend')
    request.session.set_expiry(timezone.now() + timedelta(seconds=SESSION_AGE))
    request.session[_SESSION_EPOCH] = current.epoch
    request.session[_VERIFIED_AT] = _now()
    if selected is not None:
        request.session[SESSION_REALM] = selected
    if directory_binding is not None:
        request.session[DIRECTORY_SESSION_KEY] = directory_binding
    return True


def _state_for_epoch(user, epoch):
    return ConsoleMFA.objects.filter(user=user, session_epoch=epoch, user__password=user.password)


@sensitive_variables()
def begin_console_enrollment(request, pending, activation_code):
    if not isinstance(activation_code, str) or not _ACTIVATION_RE.fullmatch(activation_code):
        raise ConsoleMFAError('激活码无效或已过期。')
    matching = _state_for_epoch(pending.user, pending.epoch).filter(encrypted_secret='')
    state = matching.first()
    if state is None or not constant_time_compare(state.activation_digest, _digest('activation', state, activation_code)):
        raise ConsoleMFAError('激活码无效或已过期。')

    secret = pyotp.random_base32()
    label = pending.user.get_username()
    if pending.directory_roles is not None:
        employee = request.console_employee_identity
        label = f'{employee.username}@{employee.realm}'
    uri = pyotp.TOTP(secret).provisioning_uri(name=label, issuer_name='SSPP Console')
    qr_data_url = segno.make_qr(uri).png_data_uri(scale=6)
    ciphertext = _cipher(state).encrypt(secret.encode('ascii')).decode('ascii')
    with transaction.atomic():
        changed = matching.filter(activation_digest=state.activation_digest, activation_expires_at__gt=timezone.now(),
                                  factor_epoch=state.factor_epoch).update(activation_digest='', activation_expires_at=None)
        if changed != 1:
            raise ConsoleMFAError('激活码无效或已过期。')
        _audit('console_mfa_use_activation', 'success', pending.user)
    request.session[_SEED] = {'nonce': pending.nonce, 'epoch': pending.epoch, 'ciphertext': ciphertext}
    return {'secret': secret, 'qr_data_url': qr_data_url, 'provisioning_uri': uri}


def console_enrollment_pending(request, pending):
    seed = request.session.get(_SEED)
    return isinstance(seed, dict) and seed.get('nonce') == pending.nonce and seed.get('epoch') == pending.epoch


@sensitive_variables()
def _matched_time_step(state, ciphertext, code):
    if not isinstance(code, str) or not _TOTP_RE.fullmatch(code):
        return None
    try:
        secret = _cipher(state).decrypt(ciphertext.encode('ascii')).decode('ascii')
        totp = pyotp.TOTP(secret)
        current_step = int(_now()) // totp.interval
        for step in (current_step, current_step - 1, current_step + 1):
            if constant_time_compare(totp.generate_otp(step), code):
                return step
    except (InvalidToken, UnicodeError, ValueError, TypeError):
        pass
    return None


@sensitive_variables()
def _recovery_codes(state):
    codes = []
    digests = []
    for _ in range(_RECOVERY_COUNT):
        raw = token_hex(10).upper()
        codes.append('-'.join(raw[index:index + 4] for index in range(0, len(raw), 4)))
        digests.append(_digest('recovery', state, raw))
    return codes, digests


@sensitive_variables()
def confirm_console_enrollment(request, pending, code):
    if not console_enrollment_pending(request, pending):
        raise ConsoleMFAError('请先验证激活码。')
    matching = _state_for_epoch(pending.user, pending.epoch).filter(encrypted_secret='', activation_digest='')
    state = matching.first()
    if state is None:
        raise ConsoleMFAError('绑定请求已失效，请重新登录。')
    ciphertext = request.session[_SEED]['ciphertext']
    step = _matched_time_step(state, ciphertext, code)
    if step is None:
        raise ConsoleMFAError('动态口令验证未通过。')
    codes, digests = _recovery_codes(state)
    with transaction.atomic():
        changed = matching.filter(factor_epoch=state.factor_epoch).update(
            encrypted_secret=ciphertext, last_time_step=step, recovery_digests=digests,
        )
        if changed != 1:
            raise ConsoleMFAError('绑定请求已失效，请重新登录。')
        _audit('console_mfa_enroll', 'success', pending.user)
    return codes


@sensitive_variables()
def verify_console_totp(user, code, *, expected_epoch=None):
    state = _enrolled(user).first()
    if state is None or (expected_epoch is not None and str(state.session_epoch) != expected_epoch):
        return False
    step = _matched_time_step(state, state.encrypted_secret, code)
    if step is None:
        return False
    return _state_for_epoch(user, state.session_epoch).filter(
        factor_epoch=state.factor_epoch, last_time_step__lt=step,
    ).update(last_time_step=step) == 1


@sensitive_variables('code')
def verify_console_session_totp(request, code):
    epoch = request.session.get(_SESSION_EPOCH)
    return (request.user.is_authenticated and isinstance(epoch, str)
            and verify_console_totp(request.user, code, expected_epoch=epoch))


@sensitive_variables()
def verify_console_factor(user, code, *, expected_epoch):
    if _TOTP_RE.fullmatch(code):
        return 'totp' if verify_console_totp(user, code, expected_epoch=expected_epoch) else None
    raw = re.sub(r'[-\s]', '', code).upper()
    if not _RECOVERY_RE.fullmatch(raw):
        return None
    matching = _state_for_epoch(user, expected_epoch).exclude(encrypted_secret='')
    state = matching.first()
    if state is None:
        return None
    digest = _digest('recovery', state, raw)
    remaining = [item for item in state.recovery_digests if not constant_time_compare(item, digest)]
    if len(remaining) == len(state.recovery_digests):
        return None
    if matching.filter(factor_epoch=state.factor_epoch, recovery_digests=state.recovery_digests).update(
        recovery_digests=remaining,
    ) == 1:
        return 'recovery'
    return None


def reverify_console_session(request, code):
    epoch = request.session.get(_SESSION_EPOCH)
    if not console_mfa_session_valid(request) or not verify_console_factor(request.user, code, expected_epoch=epoch):
        return False
    _audit('console_mfa_reverify', 'success', request.user)
    request.session[_VERIFIED_AT] = _now()
    return True


@sensitive_variables()
def replace_console_recovery_codes(request):
    epoch = request.session.get(_SESSION_EPOCH)
    state = _state_for_epoch(request.user, epoch).exclude(encrypted_secret='').first()
    if state is None or not recent_console_mfa(request):
        raise ConsoleMFAError('请重新验证后继续。')
    codes, digests = _recovery_codes(state)
    with transaction.atomic():
        updated = _state_for_epoch(request.user, epoch).filter(factor_epoch=state.factor_epoch).update(
            recovery_digests=digests,
        )
        if updated != 1:
            raise ConsoleMFAError('请重新验证后继续。')
        _audit('console_mfa_replace_recovery_codes', 'success', request.user)
    return codes
