# -*- coding: utf-8 -*-
from dataclasses import dataclass

from django.utils.translation import gettext, gettext_lazy
from django.http import HttpRequest, JsonResponse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from apps.password_manager.approvals import ApprovalUnavailable, approval_ready, approval_required, consume_approval
from apps.password_manager.directory_policy import OPERATION_UNSUPPORTED, UNSUPPORTED_MESSAGE, operation_supported
from apps.password_manager.form import CheckForm, NewPasswordForm
from apps.password_manager.identity_scope import authorization_in_directory_scope
from apps.password_manager.metrics import observe_write, record_account_unlock, record_directory_write
from apps.password_manager.mock_scope import mock_identity_allowed
from apps.password_manager.notifications import notify_operation
from apps.password_manager.response_handler import ResponseBuilder, SessionManager
from utils.audit_logger import get_audit_logger
from utils.config import get_config
from utils.config.realms import current_realm
from utils.format_username import format2username
from utils.ldap.adapter import ACCOUNT_NOT_LOCKED_MESSAGE
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.factory import LDAPFactory
from utils.logger_factory import get_logger
from utils.password_validator import get_password_validator
from utils.rate_limiter import RateLimiter

logger = get_logger(__name__)
audit_logger = get_audit_logger()
config = get_config()

_DIRECTORY_OPERATIONS = {
    'change': 'change_password',
    'reset': 'reset_password',
    'unlock': 'unlock_account',
}
_RATE_LIMIT_EVENTS = {
    'change': 'password_change_rate_limit',
    'reset': 'password_reset_rate_limit',
    'unlock': 'account_unlock_rate_limit',
}
_AUTH_ERRORS = {
    'UNAUTHORIZED': gettext_lazy('无法确认本次操作的身份，请重新验证。'),
    'SESSION_EXPIRED': gettext_lazy('本次验证已失效，请重新验证身份。'),
    'SMS_NOT_VERIFIED': gettext_lazy('请先完成短信验证。'),
    'FACTORS_NOT_VERIFIED': gettext_lazy('请先完成要求的身份验证。'),
    'APPROVAL_REQUIRED': gettext_lazy('请在审批通过后再提交。'),
    'APPROVAL_UNAVAILABLE': gettext_lazy('暂时无法确认审批结果，请稍后再试。'),
}
_PUBLIC_LDAP_ERRORS = {
    LDAPErrorCode.INVALID_CREDENTIALS: ('INVALID_CREDENTIALS', gettext_lazy('企业账号或当前密码不正确。')),
    LDAPErrorCode.ACCOUNT_DISABLED: ('ACCOUNT_DISABLED', gettext_lazy('账号已禁用，请联系 IT 服务台。')),
    LDAPErrorCode.ACCOUNT_LOCKED: ('ACCOUNT_LOCKED', gettext_lazy('账号已锁定，请先解锁。')),
    LDAPErrorCode.ACCOUNT_EXPIRED: ('ACCOUNT_EXPIRED', gettext_lazy('账号已过期，请联系 IT 服务台。')),
    LDAPErrorCode.PASSWORD_EXPIRED: ('PASSWORD_EXPIRED', gettext_lazy('密码已过期，请验证身份后重置密码。')),
    LDAPErrorCode.PASSWORD_MUST_CHANGE: ('PASSWORD_MUST_CHANGE', gettext_lazy('请验证身份后重置密码。')),
}
_CHANGE_IDENTITY_ERRORS = {
    *_PUBLIC_LDAP_ERRORS,
    LDAPErrorCode.ACCOUNT_NOT_FOUND,
    LDAPErrorCode.INSUFFICIENT_PERMISSION,
}
_PASSWORD_ERRORS = {
    LDAPErrorCode.PASSWORD_POLICY_VIOLATION,
    LDAPErrorCode.PASSWORD_TOO_SHORT,
    LDAPErrorCode.PASSWORD_TOO_LONG,
    LDAPErrorCode.PASSWORD_TOO_WEAK,
    LDAPErrorCode.PASSWORD_IN_HISTORY,
    LDAPErrorCode.PASSWORD_SAME_AS_OLD,
}
_UNLOCK_STATUSES = {
    'success': 'unlocked', 'failure': 'failed', 'not_locked': 'not_locked', 'unknown': 'unknown',
    'approval_required': 'approval_required', 'recovery_required': 'recovery_required',
    'not_supported': 'not_supported',
}


@dataclass(frozen=True)
class _Authorization:
    request: HttpRequest
    code: str
    stable_id: str
    realm: str
    provider: str
    mock_delivery: bool = False


@dataclass(frozen=True)
class _WriteResult:
    status: str
    error_code: int | None = None


def _form_error(form):
    errors = form.errors.as_data()
    error = next(iter(errors.values()))[0]
    code = 'PASSWORD_VALIDATION_ERROR' if error.code == 'password_policy' else 'FORM_VALIDATION_ERROR'
    return ResponseBuilder.json_error(str(error.messages[0]), code)


def _rate_limit(request, username, operation):
    try:
        limiter = RateLimiter()
        if not limiter.enabled:
            return None
        realm = current_realm()
        ip_address = SessionManager.get_client_ip(request)
        account = username.casefold()
        if operation == 'change':
            limits = (
                ('ip', f'change:{realm}:ip:{ip_address}'),
                ('user', f'change:{realm}:user:{account}'),
            )
        else:
            limits = ((None, f'{operation}:{realm}:{ip_address}:{account}'),)

        for scope, key in limits:
            policy = config.get_dict(f'security.rate_limiting.{scope}', {}) if scope else {}
            allowed, _, wait = limiter.check_rate_limit(
                key, max_attempts=policy.get('max_attempts'), window_seconds=policy.get('window_seconds')
            )
            if not allowed:
                audit_logger.log_security_event(_RATE_LIMIT_EVENTS[operation], 'RATE_LIMITED', username=account)
                return ResponseBuilder.json_error(
                    gettext('操作过于频繁，请在 %(wait)s 秒后重试。') % {'wait': wait},
                    'RATE_LIMIT_EXCEEDED', {'wait_seconds': wait},
                )
    except Exception:
        logger.warning('无法检查操作限流，operation=%s', operation)
        return ResponseBuilder.json_error(gettext('暂时无法处理请求，请稍后再试。'), 'RATE_LIMIT_UNAVAILABLE')
    return None


def _verification_error(request, username):
    from apps.password_manager.factors import check_factors, required_factors

    if config.get('sms.enabled', False) and not SessionManager.verify_sms_verification(request, username):
        return 'SMS_NOT_VERIFIED'
    if required_factors() and not check_factors(request, username):
        return 'FACTORS_NOT_VERIFIED'
    return None


def _authorization_error(code, *, consumed=False):
    data = {'authorization_consumed': True} if consumed else {}
    if code == 'FACTORS_NOT_VERIFIED':
        from apps.password_manager.factors import required_factors

        data['required_factors'] = required_factors()
    return ResponseBuilder.json_error(_AUTH_ERRORS[code], code, data)


def _authorization_status(request, username, code, *, operation=None):
    try:
        grant = SessionManager.get_authorization(request)
        realm = current_realm()
        if not grant or grant.get('realm') != realm or grant.get('username') != username:
            return None, 'UNAUTHORIZED'
        if not grant.get('code') or not constant_time_compare(grant['code'], code):
            return None, 'SESSION_EXPIRED'
        if operation is not None and not SessionManager.can_operate(grant, operation):
            return None, 'UNAUTHORIZED'
        stable_id = grant.get('stable_id')
        provider = grant.get('provider')
        if not stable_id or not provider:
            return None, 'SESSION_EXPIRED'
        if operation is not None and provider != 'recovery':
            error = _verification_error(request, username)
            if error:
                return None, error
    except Exception:
        logger.warning('无法读取操作授权状态')
        return None, 'SESSION_EXPIRED'
    return _Authorization(request, code, stable_id, realm, provider, grant.get('mock_delivery') is True), None


def _public_ldap_error(ldap_code, operation, fallback):
    if operation == 'change' and ldap_code in _CHANGE_IDENTITY_ERRORS:
        return _PUBLIC_LDAP_ERRORS[LDAPErrorCode.INVALID_CREDENTIALS]
    return _PUBLIC_LDAP_ERRORS.get(ldap_code, fallback)


def _audit_operation(operation, username, status, details='', *, stable_id=''):
    try:
        audit_logger.log_ldap_operation(
            _DIRECTORY_OPERATIONS[operation], username, status, details, stable_id=stable_id,
        )
    except Exception:
        logger.warning('无法记录目录操作审计，operation=%s', operation)


def _attempt_write(adapter, username, stable_id, operation, args=()):
    try:
        write = getattr(adapter, _DIRECTORY_OPERATIONS[operation])
        accepted, message = write(username, *args)
        if accepted is True:
            status = 'not_locked' if operation == 'unlock' and message == ACCOUNT_NOT_LOCKED_MESSAGE else 'success'
            result = _WriteResult(status)
        elif accepted is False:
            result = _WriteResult('failure')
        else:
            result = _WriteResult('unknown')
    except LDAPException as error:
        status = 'unknown' if error.code == LDAPErrorCode.WRITE_RESULT_UNKNOWN else 'failure'
        result = _WriteResult(status, error.code)
    except Exception:
        result = _WriteResult('unknown')

    details = {
        'unknown': 'WRITE_RESULT_UNKNOWN',
        'failure': 'OPERATION_REJECTED',
    }.get(result.status, '')
    if result.status == 'failure' and result.error_code in LDAPErrorCode.ERROR_MESSAGES:
        details = str(result.error_code)
    _audit_operation(operation, username, result.status, details, stable_id=stable_id)
    try:
        record_directory_write(operation, result.status, result.error_code)
        if operation == 'unlock' and result.status == 'success':
            record_account_unlock(stable_id)
    except Exception:
        logger.warning('无法记录目录操作指标，operation=%s', operation)
    return result


def _consume_write_authorization(authorization, username, operation, approval_id):
    if authorization.provider != 'recovery':
        error = _verification_error(authorization.request, username)
        if error:
            return _authorization_error(error)
    if not SessionManager.consume_authorization(authorization.request, username, authorization.code, operation=operation):
        return _authorization_error('SESSION_EXPIRED')
    if approval_required(operation):
        try:
            consumed = consume_approval(
                approval_id, realm=authorization.realm, stable_id=authorization.stable_id,
                operation=operation, username=username,
            )
        except ApprovalUnavailable:
            return _authorization_error('APPROVAL_UNAVAILABLE', consumed=True)
        if not consumed:
            return _authorization_error('APPROVAL_REQUIRED', consumed=True)
    return None


def _unlock_after_reset(adapter, username, stable_id, *, recovery=False):
    if not operation_supported('unlock'):
        return _WriteResult('not_supported')
    requires_approval = approval_required('unlock')
    if not recovery and not requires_approval:
        return _attempt_write(adapter, username, stable_id, 'unlock')
    try:
        checked, locked = adapter.is_account_locked(username)
        if checked is True and locked is False:
            return _WriteResult('not_locked')
    except Exception:
        pass
    return _WriteResult('approval_required' if requires_approval else 'recovery_required')


def _run_directory_operation(username, operation, args=(), *, authorization=None, approval_id=None, change_request=None):
    if not operation_supported(operation):
        return ResponseBuilder.json_error(UNSUPPORTED_MESSAGE, OPERATION_UNSUPPORTED)
    result = None
    unlock_result = None
    try:
        with LDAPFactory.create_adapter() as adapter:
            target = adapter.resolve_identity(username)
            target_username = target['username']
            stable_id = target['stable_id']
            if not all(isinstance(value, str) and value for value in (target_username, stable_id, target['dn'])):
                raise LDAPException(LDAPErrorCode.SEARCH_FAILED)
            if authorization is not None:
                if stable_id != authorization.stable_id:
                    _audit_operation(operation, username, 'failure', 'DIRECTORY_IDENTITY_CHANGED')
                    return ResponseBuilder.json_error(
                        gettext('账号信息有变，请重新验证身份。'), 'DIRECTORY_IDENTITY_CHANGED'
                    )
                if authorization.mock_delivery and not mock_identity_allowed(
                    {**target, 'realm': authorization.realm}, adapter=adapter,
                ):
                    _audit_operation(operation, username, 'failure', 'AUTHORIZATION_INVALID', stable_id=stable_id)
                    return _authorization_error('UNAUTHORIZED')
                if operation == 'unlock':
                    previous = authorization.request.session.get(SessionManager.OAUTH_AUTH_SESSION_KEY)
                denied = _consume_write_authorization(authorization, username, operation, approval_id)
                if denied is not None:
                    return denied

            result = _attempt_write(adapter, target_username, stable_id, operation, args)
            if operation == 'reset' and result.status == 'success':
                unlock_result = _unlock_after_reset(
                    adapter, target_username, stable_id, recovery=authorization is not None and authorization.provider == 'recovery',
                )
    except Exception as error:
        if result is None:
            ldap_code = error.code if isinstance(error, LDAPException) else None
            code, message = _public_ldap_error(
                ldap_code, operation, ('DIRECTORY_VALIDATION_FAILED', gettext('暂时无法确认账号，请联系 IT 服务台。'))
            )
            details = str(ldap_code) if ldap_code in LDAPErrorCode.ERROR_MESSAGES else code
            _audit_operation(operation, username, 'failure', details)
            return ResponseBuilder.json_error(message, code)
        logger.warning('目录操作后无法完成连接清理，operation=%s', operation)

    data = {'authorization_consumed': True} if authorization is not None else {}
    if operation == 'unlock':
        data['unlock_status'] = _UNLOCK_STATUSES[result.status]
        if (authorization is not None and result.status in ('success', 'not_locked')
                and SessionManager.retain_unlock_identity(authorization.request, previous)):
            data['identity_retained'] = True
    if result.status == 'unknown':
        return ResponseBuilder.json_error(
            gettext('无法确认操作是否已生效。请联系 IT 服务台核对结果后再试。'), 'WRITE_RESULT_UNKNOWN', data
        )
    if result.status == 'failure':
        code, message = _public_ldap_error(result.error_code, operation, ('OPERATION_REJECTED', gettext('此次操作未完成。请联系 IT 服务台。')))
        if result.error_code in _PASSWORD_ERRORS:
            code = str(result.error_code)
            message = gettext(LDAPErrorCode.ERROR_MESSAGES[result.error_code])
        return ResponseBuilder.json_error(message, code, data)
    if result.status == 'not_locked':
        return ResponseBuilder.json_success(gettext(ACCOUNT_NOT_LOCKED_MESSAGE), data)

    if operation == 'change' and hasattr(change_request, 'session'):
        try:
            SessionManager.clear_session(change_request)
        except Exception:
            logger.warning('改密成功后未能清理全部员工会话标记')
            change_request.session.flush()

    if authorization is None or not authorization.mock_delivery:
        try:
            notify_operation(target_username, operation, stable_id=stable_id)
        except Exception:
            logger.warning('无法发送操作通知，operation=%s', operation)

    if unlock_result is not None:
        data['unlock_status'] = _UNLOCK_STATUSES[unlock_result.status]
        if unlock_result.status == 'failure':
            data['unlock_failed'] = True
            return ResponseBuilder.json_success(gettext('密码已重置，账号仍未解锁。请联系 IT 服务台。'), data)
        if unlock_result.status == 'unknown':
            return ResponseBuilder.json_success(gettext('密码已重置。请联系 IT 服务台确认账号是否已解锁。'), data)
        if unlock_result.status == 'approval_required':
            return ResponseBuilder.json_success(gettext('密码已重置。需要解锁时，请单独申请审批。'), data)
        if unlock_result.status == 'recovery_required':
            return ResponseBuilder.json_success(gettext('密码已重置。如需解锁，请单独验证身份。'), data)
        if unlock_result.status == 'not_supported':
            return ResponseBuilder.json_success(gettext('密码已重置。当前目录未启用自助解锁。'), data)

    messages = {
        'change': gettext('密码已修改，请妥善保管。'),
        'reset': gettext('密码已重置，请妥善保管。'),
        'unlock': gettext('账号已解锁。'),
    }
    return ResponseBuilder.json_success(messages[operation], data)


@require_POST
@observe_write('change')
def api_change_password(request: HttpRequest) -> JsonResponse:
    form = CheckForm(request.POST)
    if not form.is_valid():
        return _form_error(form)

    ok, username = format2username(form.cleaned_data['username'])
    if not ok or not username or not username.isprintable():
        return ResponseBuilder.json_error(gettext('请核对企业账号的格式。'), 'USERNAME_FORMAT_ERROR')

    rate_limit_error = _rate_limit(request, username, 'change')
    if rate_limit_error is not None:
        return rate_limit_error

    return _run_directory_operation(
        username, 'change', (form.cleaned_data['old_password'], form.cleaned_data['new_password']), change_request=request,
    )


def _run_authorized_operation(request, operation):
    username = request.POST.get('username', '').strip()
    code = request.POST.get('code', '').strip()
    if not username or not code:
        return ResponseBuilder.json_error(gettext('请重新验证身份后再操作。'), 'INVALID_PARAMS')
    if not operation_supported(operation):
        return ResponseBuilder.json_error(UNSUPPORTED_MESSAGE, OPERATION_UNSUPPORTED)

    rate_limit_error = _rate_limit(request, username, operation)
    if rate_limit_error is not None:
        return rate_limit_error

    authorization, error = _authorization_status(request, username, code, operation=operation)
    if error:
        if error == 'UNAUTHORIZED':
            event = 'unauthorized_password_reset_attempt' if operation == 'reset' else 'unauthorized_unlock_attempt'
            audit_logger.log_security_event(event, 'AUTHORIZATION_INVALID')
        return _authorization_error(error)

    approval_id = request.POST.get('approval_id', '')
    if approval_required(operation):
        try:
            ready = approval_ready(
                approval_id, realm=authorization.realm, stable_id=authorization.stable_id, operation=operation,
            )
        except ApprovalUnavailable:
            return _authorization_error('APPROVAL_UNAVAILABLE')
        if not ready:
            return _authorization_error('APPROVAL_REQUIRED')

    args = ()
    if operation == 'reset':
        form = NewPasswordForm(request.POST)
        if not form.is_valid():
            return _form_error(form)
        args = (form.cleaned_data['new_password'],)

    return _run_directory_operation(
        username, operation, args, authorization=authorization, approval_id=approval_id,
    )


@require_POST
@observe_write('reset')
def api_reset_password(request: HttpRequest) -> JsonResponse:
    return _run_authorized_operation(request, 'reset')


@require_POST
@observe_write('unlock')
def api_unlock_account(request: HttpRequest) -> JsonResponse:
    return _run_authorized_operation(request, 'unlock')


@require_GET
def api_password_rules(request: HttpRequest) -> JsonResponse:
    policy = get_password_validator().policy
    rules = {
        'min_length': policy.min_length,
        'max_length': policy.max_length,
        'require_uppercase': policy.require_uppercase,
        'require_lowercase': policy.require_lowercase,
        'require_digits': policy.require_digits,
        'require_special_chars': policy.require_special_chars,
    }
    rules['requirements'] = [
        description for rule, description in (
            ('require_uppercase', gettext('包含大写字母')),
            ('require_lowercase', gettext('包含小写字母')),
            ('require_digits', gettext('包含数字')),
            ('require_special_chars', gettext('包含特殊字符')),
        ) if rules[rule]
    ]
    rules['length_hint'] = gettext('密码长度需在 %(minimum)s-%(maximum)s 个字符之间') % {
        'minimum': policy.min_length, 'maximum': policy.max_length,
    }
    return ResponseBuilder.json_success(gettext('已获取密码要求。'), rules)


@never_cache
@require_POST
def api_auth_status(request: HttpRequest) -> JsonResponse:
    username = request.POST.get('username', '').strip()
    code = request.POST.get('code', '').strip()
    if not username or not code:
        return ResponseBuilder.json_error(gettext('请重新验证身份。'), 'FORM_VALIDATION_ERROR')

    authorization, error = _authorization_status(request, username, code)
    if error or not authorization_in_directory_scope(username, authorization.stable_id):
        return ResponseBuilder.json_error(gettext('本次验证已失效，请重新验证身份。'), 'AUTH_EXPIRED')
    return ResponseBuilder.json_success(gettext('身份验证仍有效。'))
