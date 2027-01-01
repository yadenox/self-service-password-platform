from datetime import datetime

from django.utils.translation import gettext
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.password_manager import branding
from apps.password_manager.directory_policy import OPERATION_UNSUPPORTED, UNSUPPORTED_MESSAGE
from apps.password_manager.response_handler import AuthorizationDenialReason, ResponseBuilder, SessionManager
from utils.ldap.errors import LDAPException
from utils.ldap.factory import LDAPFactory
from utils.logger_factory import get_logger


logger = get_logger(__name__)


def _status_denied(code, reason):
    logger.warning('account_status_denied reason=%s', reason.value)
    response = ResponseBuilder.json_error(gettext('请重新验证身份'), code)
    response.status_code = 403
    return response


def _display_text(value):
    if isinstance(value, str):
        value = value.strip()
        if 0 < len(value) <= 256 and value.isprintable():
            return value
    return ''


@never_cache
@require_GET
def api_account_status(request):
    authorization, reason = SessionManager.get_authorization_with_reason(request)
    if not authorization or not authorization.get('stable_id'):
        return _status_denied('AUTH_EXPIRED', reason or AuthorizationDenialReason.INVALID_GRANT)
    if not LDAPFactory.supports('query'):
        return ResponseBuilder.json_error(UNSUPPORTED_MESSAGE, OPERATION_UNSUPPORTED)

    preferences = branding.employee_account_preferences()
    show_name = preferences['display_name']
    show_upn = preferences['username_format'] == 'upn'
    status = {}
    directory_read_only = False
    try:
        with LDAPFactory.create_adapter(read_only=True) as adapter:
            identity = adapter.resolve_identity(authorization['username'])
            if identity['stable_id'] == authorization['stable_id']:
                found, details = adapter.get_account_status(
                    identity['username'], include_display_name=show_name, include_upn=show_upn,
                )
                if found:
                    status = details
                    directory_read_only = adapter.connection_info()['role'] == 'replica'
            else:
                return _status_denied('DIRECTORY_IDENTITY_CHANGED', AuthorizationDenialReason.DIRECTORY_IDENTITY_CHANGED)
    except LDAPException:
        status = {}

    locked = status.get('locked')
    expired = status.get('password_expired')
    expires_at = status.get('password_expires_at')
    expiry_known = status.get('password_expiry_known') is True
    if expires_at is not None and (
        not isinstance(expires_at, datetime) or timezone.is_naive(expires_at)
    ):
        expiry_known = False

    data = {
        'locked': locked if isinstance(locked, bool) else None,
        'password_expired': expired if isinstance(expired, bool) else None,
        'password_expiry_known': expiry_known,
        'password_expires_at': expires_at.isoformat() if expiry_known and expires_at is not None else None,
        'directory_read_only': directory_read_only,
    }
    for capability, field in (('lock_status', 'lock_status_supported'), ('unlock', 'unlock_supported')):
        if not LDAPFactory.supports(capability):
            data[field] = False
    for attribute, field in (('disabled', 'disabled'), ('expired', 'account_expired')):
        value = status.get(attribute)
        if isinstance(value, bool):
            data[field] = value
    if show_name and (display_name := _display_text(status.get('display_name'))):
        data['display_name'] = display_name
    if show_upn and (upn := _display_text(status.get('user_principal_name'))):
        local, _, suffix = upn.partition('@')
        if local and suffix and '@' not in suffix and not any(char.isspace() for char in upn):
            data['account_display'] = upn
    return ResponseBuilder.json_success(data=data)
