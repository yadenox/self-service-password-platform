import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from functools import wraps
from uuid import UUID

from django.utils.translation import gettext
from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST
from webauthn import generate_authentication_options, generate_registration_options, options_to_json
from webauthn import verify_authentication_response, verify_registration_response
from webauthn.helpers import parse_authentication_credential_json, parse_client_data_json, parse_registration_credential_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor
from webauthn.helpers.structs import ResidentKeyRequirement, UserVerificationRequirement

from apps.password_manager.branding import employee_site_title
from apps.control.passkey_models import PasskeyChallenge, PasskeyCredential
from apps.password_manager.identity_scope import authorization_in_directory_scope
from apps.password_manager.response_handler import ResponseBuilder, SessionManager
from apps.password_manager.security_notifications import notify_security_change
from utils.audit_logger import get_audit_logger
from utils.config import get_config
from utils.config.realms import current_realm
from utils.config.recovery import passkey_rp_id, recovery_policy
from utils.ldap.errors import LDAPException
from utils.ldap.factory import LDAPFactory
from utils.logger_factory import get_logger
from utils.rate_limiter import RateLimiter


CHALLENGE_LIFETIME = timedelta(minutes=2)
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}\Z')
MAX_CREDENTIAL_ID = 1023
MAX_RESPONSE_SIZE = 64 * 1024
logger = get_logger(__name__)


class PasskeyError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _rp():
    origin = getattr(settings, 'PUBLIC_ORIGIN', '')
    return passkey_rp_id(origin), origin


def _required(operation):
    return any('passkey' in group for group in recovery_policy(operation))


def passkeys_enabled():
    if not getattr(settings, 'CONTROL_ENABLED', False):
        return False
    try:
        _rp()
        return any(_required(operation) for operation in ('reset', 'unlock'))
    except ValueError:
        return False


def _digest(kind, *values):
    return salted_hmac(f'password-manager.passkey.{kind}', json.dumps(values), algorithm='sha256')


def _owner(realm, stable_id, rp_id):
    return PasskeyCredential.objects.filter(realm=realm, stable_id=stable_id, rp_id=rp_id)


def _challenge_key(request, kind, token, realm, stable_id, origin, scope):
    session_key = request.session.session_key
    if not session_key or not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise PasskeyError('PASSKEY_CHALLENGE_INVALID', gettext('验证请求无效或已过期，请重新开始'))
    return _digest('challenge', kind, token, session_key, realm, stable_id, origin, scope).hexdigest()


def _issue_challenge(key, deadline):
    now = timezone.now()
    expires_at = now + CHALLENGE_LIFETIME
    if deadline is not None:
        expires_at = min(expires_at, datetime.fromtimestamp(deadline, tz=UTC))
    if expires_at <= now:
        raise PasskeyError('PASSKEY_CHALLENGE_INVALID', gettext('验证请求已过期，请重新开始'))
    PasskeyChallenge.objects.filter(expires_at__lte=now).delete()
    stored, _ = PasskeyChallenge.objects.get_or_create(
        pk=key, defaults={'challenge': secrets.token_bytes(32), 'expires_at': expires_at},
    )
    remaining = int((stored.expires_at - now).total_seconds() * 1000)
    return bytes(stored.challenge), max(1, remaining)


def _take_challenge(key):
    rows = PasskeyChallenge.objects.filter(pk=key, expires_at__gt=timezone.now())
    challenge = rows.values_list('challenge', flat=True).first()
    if challenge and rows.filter(challenge=challenge).delete()[0] == 1:
        return bytes(challenge)
    raise PasskeyError('PASSKEY_CHALLENGE_INVALID', gettext('验证请求无效或已过期，请重新开始'))


def _audit(status, realm, stable_id):
    get_audit_logger().log_mfa_event(status, method='passkey', realm=realm, stable_id=stable_id)


def _grant(request):
    grant = SessionManager.get_authorization(request)
    if (not SessionManager.can_operate(grant, 'manage_factors')
            or not authorization_in_directory_scope(grant['username'], grant['stable_id'])):
        raise PasskeyError('PASSKEY_AUTH_REQUIRED', gettext('请登录后在安全中心管理通行密钥。'))
    return grant


def _check_password(request, grant):
    password = request.POST.get('password', '')
    if not password or len(password) > 1024:
        raise PasskeyError('PASSKEY_PASSWORD_REQUIRED', gettext('请输入当前密码。'))
    limiter = RateLimiter()
    limiter.enabled = True
    allowed, _, _ = limiter.check_rate_limit(
        f"passkey-password:{grant['realm']}:{grant['stable_id']}", max_attempts=5, window_seconds=300,
    )
    if not allowed:
        raise PasskeyError('PASSKEY_RATE_LIMITED', gettext('验证尝试过多，请稍后重试'))
    try:
        with LDAPFactory.create_adapter() as adapter:
            identity = adapter.resolve_identity(grant['username'])
            if (identity['stable_id'] == grant['stable_id']
                    and adapter.authenticate(identity['username'], password)[0]):
                return
    except LDAPException:
        pass
    raise PasskeyError('PASSKEY_PASSWORD_INVALID', gettext('当前密码未通过验证。'))


def _same_origin(credential):
    if parse_client_data_json(credential.response.client_data_json).cross_origin:
        raise ValueError('Cross-origin ceremony')


@never_cache
@require_GET
def manage(request):
    if not passkeys_enabled():
        raise Http404
    try:
        grant = _grant(request)
    except PasskeyError:
        return redirect('security')
    credentials = _owner(grant['realm'], grant['stable_id'], _rp()[0])
    return render(request, 'passkeys.html', {
        'global_title': employee_site_title(),
        'passkeys': credentials.only('id', 'created_at', 'last_used_at').order_by('-created_at'),
    })


def _manage_post(view):
    @sensitive_post_parameters('password', 'response')
    @never_cache
    @require_POST
    @csrf_protect
    @wraps(view)
    def dispatch(request):
        if not passkeys_enabled():
            raise Http404
        try:
            return view(request, _grant(request))
        except PasskeyError as error:
            return ResponseBuilder.json_error(str(error), error.code)
        except Exception:
            logger.warning('处理 Passkey 管理请求失败')
            return ResponseBuilder.json_error(gettext('暂时无法使用通行密钥，请稍后重试。'), 'PASSKEY_UNAVAILABLE')
    return dispatch


@_manage_post
def registration_begin(request, grant):
    _check_password(request, grant)
    rp_id, origin = _rp()
    realm, stable_id = grant['realm'], grant['stable_id']
    token = secrets.token_urlsafe(32)
    key = _challenge_key(request, 'register', token, realm, stable_id, origin, grant['code'])
    challenge, timeout = _issue_challenge(key, grant['expires_at'])
    user_handle = _digest('user', realm, stable_id, rp_id).digest()
    records = _owner(realm, stable_id, rp_id)
    options = generate_registration_options(
        rp_id=rp_id, rp_name=get_config().get('app.title', '账号自助服务'),
        user_id=user_handle, user_name=f"{grant['username']} ({realm})", user_display_name=grant['username'],
        challenge=challenge, timeout=timeout,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            require_resident_key=True,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=bytes(value))
                             for value in records.values_list('credential_id', flat=True)],
    )
    public_key = json.loads(options_to_json(options))
    public_key['extensions'] = {'credProps': True}
    return ResponseBuilder.json_success(data={'challenge_id': token, 'public_key': public_key})


@_manage_post
def registration_finish(request, grant):
    rp_id, origin = _rp()
    realm, stable_id = grant['realm'], grant['stable_id']
    key = _challenge_key(request, 'register', request.POST.get('challenge_id'), realm, stable_id, origin, grant['code'])
    challenge = _take_challenge(key)
    try:
        response = request.POST.get('response', '')
        if len(response) > MAX_RESPONSE_SIZE:
            raise ValueError('Oversized response')
        payload = json.loads(response)
        attributes = payload.get('clientExtensionResults', {}).get('credProps', {}) if isinstance(payload, dict) else {}
        if isinstance(attributes, dict) and attributes.get('rk') is False:
            raise ValueError('Credential is not discoverable')
        credential = parse_registration_credential_json(payload)
        _same_origin(credential)
        if not 0 < len(credential.raw_id) <= MAX_CREDENTIAL_ID:
            raise ValueError('Invalid credential length')
        verified = verify_registration_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=rp_id,
            expected_origin=origin, require_user_verification=True,
        )
    except (WebAuthnException, AttributeError, TypeError, ValueError):
        raise PasskeyError('PASSKEY_REGISTRATION_FAILED', gettext('未能添加通行密钥，请重新开始。')) from None
    if _grant(request)['code'] != grant['code']:
        raise PasskeyError('PASSKEY_AUTH_REQUIRED', gettext('请重新登录安全中心'))
    try:
        with transaction.atomic():
            PasskeyCredential.objects.create(
                realm=realm, stable_id=stable_id, rp_id=rp_id,
                credential_id=verified.credential_id, public_key=verified.credential_public_key,
                user_handle=_digest('user', realm, stable_id, rp_id).digest(), sign_count=verified.sign_count,
            )
    except IntegrityError:
        raise PasskeyError('PASSKEY_ALREADY_REGISTERED', gettext('此通行密钥已添加。')) from None
    _audit('enrolled', realm, stable_id)
    notify_security_change(grant, 'passkey_added')
    return ResponseBuilder.json_success(gettext('通行密钥已添加。'))


@_manage_post
def remove(request, grant):
    try:
        identifier = UUID(request.POST.get('credential', ''))
    except ValueError:
        raise PasskeyError('PASSKEY_NOT_FOUND', gettext('找不到此通行密钥。')) from None
    _check_password(request, grant)
    if _grant(request)['code'] != grant['code']:
        raise PasskeyError('PASSKEY_AUTH_REQUIRED', gettext('请重新登录安全中心'))
    realm, stable_id = grant['realm'], grant['stable_id']
    removed, _ = _owner(realm, stable_id, _rp()[0]).filter(pk=identifier).delete()
    if not removed:
        raise PasskeyError('PASSKEY_NOT_FOUND', gettext('找不到此通行密钥。'))
    _audit('disabled', realm, stable_id)
    notify_security_change(grant, 'passkey_removed')
    return ResponseBuilder.json_success(gettext('通行密钥已移除。'))


def _recovery_scope(identity):
    realm = current_realm()
    if identity is None:
        return realm, ''
    stable_id = identity.get('stable_id')
    if identity.get('realm') != realm or not isinstance(stable_id, str) or not stable_id:
        raise PasskeyError('PASSKEY_CHALLENGE_INVALID', gettext('验证请求无效或已过期，请重新开始'))
    return realm, stable_id


def begin_recovery_passkey(request, *, identity, challenge_id, operation, expires_at=None):
    if not passkeys_enabled() or not _required(operation):
        return {}
    rp_id, origin = _rp()
    realm, stable_id = _recovery_scope(identity)
    key = _challenge_key(request, 'recover', challenge_id, realm, stable_id, origin, operation)
    challenge, timeout = _issue_challenge(key, expires_at)
    options = generate_authentication_options(
        rp_id=rp_id, challenge=challenge, timeout=timeout,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    public_key = json.loads(options_to_json(options))
    public_key.pop('allowCredentials', None)
    return public_key


def verify_recovery_passkey(request, *, identity, challenge_id, operation, response, expires_at=None):
    if not passkeys_enabled() or not _required(operation):
        return False
    if expires_at is not None and timezone.now().timestamp() >= expires_at:
        return False
    try:
        rp_id, origin = _rp()
        realm, stable_id = _recovery_scope(identity)
        key = _challenge_key(request, 'recover', challenge_id, realm, stable_id, origin, operation)
        challenge = _take_challenge(key)
        if not isinstance(response, str) or len(response) > MAX_RESPONSE_SIZE:
            return False
        parsed = parse_authentication_credential_json(response)
        user_handle = parsed.response.user_handle
        if not 0 < len(parsed.raw_id) <= MAX_CREDENTIAL_ID or not user_handle or len(user_handle) != 32:
            return False
        _same_origin(parsed)
        with transaction.atomic():
            records = _owner(realm, stable_id, rp_id)
            record = records.select_for_update().filter(credential_id=parsed.raw_id).first()
            if identity is None or not record or not secrets.compare_digest(bytes(record.user_handle), user_handle):
                return False
            verified = verify_authentication_response(
                credential=parsed, expected_challenge=challenge, expected_rp_id=rp_id,
                expected_origin=origin, credential_public_key=bytes(record.public_key),
                credential_current_sign_count=record.sign_count, require_user_verification=True,
            )
            updated = records.filter(pk=record.pk, sign_count=record.sign_count).update(
                sign_count=verified.new_sign_count, last_used_at=timezone.now(),
            )
            if updated != 1:
                return False
    except (PasskeyError, WebAuthnException, AttributeError, TypeError, ValueError):
        return False
    _audit('verified', realm, stable_id)
    return True
