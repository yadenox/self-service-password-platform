import json
from copy import copy
from dataclasses import dataclass

from django.conf import settings
from django.db import DatabaseError
from django.http import HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST
from redis.exceptions import RedisError

from apps.password_manager.response_handler import SessionManager
from utils.config.realms import use_realm
from utils.ldap.errors import LDAPException

from .forms import ConsoleLoginForm
from .permissions import console_session


DIRECTORY_SESSION_KEY = 'console_directory_binding'
_TRUSTED_PROVIDERS = frozenset(('directory', 'wework', 'ding', 'feishu'))


@dataclass(frozen=True, repr=False)
class EmployeeConsoleIdentity:
    realm: str
    username: str
    stable_id: str
    proof: str


def _trusted_grant(grant):
    from .mfa import console_mfa_required

    if not (getattr(settings, 'CONTROL_ENABLED', False) and console_mfa_required()
            and isinstance(grant, dict) and 'write_scope' not in grant and isinstance(grant.get('provider'), str)
            and all(isinstance(grant.get(key), str) and grant[key] for key in ('realm', 'username', 'stable_id'))):
        return False
    if grant['provider'] == 'oidc':
        from utils.config import get_config
        from utils.config.login import oidc_console_scope

        config = get_config()
        if grant['realm'] not in config.realm_names():
            return False
        with use_realm(grant['realm']):
            current = oidc_console_scope(config)
            return current is not None and grant.get('oidc_console') == current
    return grant['provider'] in _TRUSTED_PROVIDERS


def directory_console_available(grant):
    from .directory_roles import has_access

    if not _trusted_grant(grant):
        return False
    try:
        return has_access(grant['realm'], grant['username'], grant['stable_id'])
    except (DatabaseError, LDAPException):
        return False


@sensitive_variables()
def employee_console_identity(request):
    grant, _ = SessionManager.get_authorization_with_reason(request)
    if not _trusted_grant(grant):
        return None
    realm, username, stable_id = (grant[key] for key in ('realm', 'username', 'stable_id'))
    values = [realm, username, stable_id, grant['provider'], grant['code'], request.session.session_key]
    proof = salted_hmac('sspp.console.directory.employee', json.dumps(values), algorithm='sha256').hexdigest()
    return EmployeeConsoleIdentity(realm, username, stable_id, proof)


def employee_binding_matches(request, binding, *, recheck=False):
    employee = getattr(request, 'console_employee_identity', None)
    if not isinstance(binding, dict) or employee is None:
        return False
    if recheck:
        original = copy(request)
        original.session = request.console_employee_session
        with use_realm(employee.realm):
            employee = employee_console_identity(original)
    proof = binding.get('employee_proof')
    return employee is not None and isinstance(proof, str) and constant_time_compare(proof, employee.proof)


def directory_console_roles(request, user):
    """Check both the employee login and the directory grant behind this console session."""
    from .directory_roles import is_directory_user, session_roles

    binding = request.session.get(DIRECTORY_SESSION_KEY)
    if not employee_binding_matches(request, binding) or not is_directory_user(user):
        return None
    employee = request.console_employee_identity
    principal = user.directory_console_principal
    if principal.realm != employee.realm or principal.stable_id != employee.stable_id:
        return None
    try:
        system, realms, token = session_roles(user)
    except (DatabaseError, LDAPException):
        return None
    expected = binding.get('authorization')
    if (not (system or realms) or not isinstance(expected, str) or not isinstance(token, str)
            or not constant_time_compare(expected, token) or not employee_binding_matches(request, binding, recheck=True)):
        return None
    return system, realms


@sensitive_post_parameters()
@console_session(employee_entry=True)
@require_POST
@csrf_protect
@sensitive_variables()
def console_employee(request):
    from .directory_roles import resolve_principal, session_roles
    from .mfa import ConsoleMFAError, begin_pending_console_login, console_mfa_session_valid
    from .views import _credential_attempt_allowed

    if request.GET or request.FILES or set(request.POST) - {'csrfmiddlewaretoken'}:
        return HttpResponseBadRequest('请使用员工账号中的管理台入口。')
    employee = request.console_employee_identity
    if employee is None:
        return HttpResponseForbidden('请使用已授权的员工账号登录。')

    try:
        allowed, wait = _credential_attempt_allowed(
            request, 'directory-login', f'{employee.realm}:{employee.stable_id}',
        )
        if not allowed:
            response = render(request, 'control/login.html', {
                'form': ConsoleLoginForm(), 'employee_error': '尝试次数过多，请稍后再试。',
            }, status=429)
            response['Retry-After'] = str(wait)
            return response

        if (request.user.is_authenticated and directory_console_roles(request, request.user) is not None
                and console_mfa_session_valid(request)):
            return redirect('console_home')
        principal = resolve_principal(employee.realm, employee.username, employee.stable_id, create=True)
        if principal is None:
            return HttpResponseForbidden('请使用已授权的员工账号登录。')
        system, realms, token = session_roles(principal)
        if not isinstance(token, str) or not token or not (system or realms):
            return HttpResponseForbidden('请使用已授权的员工账号登录。')
        enrolled = begin_pending_console_login(request, principal, directory_binding={
            'employee_proof': employee.proof, 'authorization': token,
        })
    except (ConsoleMFAError, DatabaseError, LDAPException, OSError, RedisError, RuntimeError, ValueError):
        return render(request, 'control/login.html', {
            'form': ConsoleLoginForm(), 'employee_error': '员工账号暂时无法进入管理台，请稍后再试。',
        }, status=503)
    return redirect('console_mfa_challenge' if enrolled else 'console_mfa_activate')
