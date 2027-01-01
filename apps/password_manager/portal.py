"""员工目录登录和个人页面。"""

from urllib.parse import urlencode

from django import forms
from django.utils.translation import gettext, gettext_lazy
from django.conf import settings
from django.db import DatabaseError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.control.audit_models import AuditEvent
from apps.control.pagination import paginate, table_query
from apps.password_manager.directory_policy import operation_supported
from apps.password_manager.identity_scope import authorization_in_directory_scope
from apps.password_manager.response_handler import SessionManager
from apps.password_manager.service import (
    directory_login_options, employee_identity_context, employee_methods, employee_realm_options,
)
from utils.audit_logger import _identity_digest, get_audit_logger
from utils.config import get_config
from utils.config.realms import REALM_SESSION_KEY, current_realm, directory_login_enabled, realm_names, use_realm
from utils.format_username import format2username
from utils.ldap.errors import LDAPException
from utils.ldap.factory import LDAPFactory
from utils.config.recovery import recovery_policy
from utils.logger_factory import get_logger
from utils.rate_limiter import RateLimiter


logger = get_logger(__name__)
audit_logger = get_audit_logger()
LOGIN_ERROR = gettext_lazy('未能登录，请核对企业账号和密码。')
_LOGIN_DESTINATIONS = ('serviceCenter', 'security', 'history')
_HISTORY_LIMIT = 50
_HISTORY_ACTIONS = {
    ('ldap_operation', 'authenticate'): gettext_lazy('账号密码登录'),
    ('ldap_operation', 'change_password'): gettext_lazy('修改密码'),
    ('ldap_operation', 'reset_password'): gettext_lazy('重置密码'),
    ('ldap_operation', 'unlock_account'): gettext_lazy('解锁账号'),
    ('approval', 'reset'): gettext_lazy('重置密码审批'),
    ('approval', 'unlock'): gettext_lazy('解锁账号审批'),
    ('mfa', ''): gettext_lazy('身份验证'),
}
_HISTORY_STATUSES = {
    'success': gettext_lazy('成功'), 'failure': gettext_lazy('失败'), 'unknown': gettext_lazy('结果待确认'), 'not_locked': gettext_lazy('账号未锁定'),
    'requested': gettext_lazy('已提交'), 'approved': gettext_lazy('已批准'), 'denied': gettext_lazy('已拒绝'), 'revoked': gettext_lazy('已撤销'),
    'consumed': gettext_lazy('已使用'), 'required': gettext_lazy('待验证'), 'verified': gettext_lazy('已验证'), 'rejected': gettext_lazy('未通过'),
    'enrolled': gettext_lazy('已启用'), 'disabling': gettext_lazy('正在停用'), 'disabled': gettext_lazy('已停用'),
}


class DirectoryLoginForm(forms.Form):
    username = forms.CharField(max_length=100)
    password = forms.CharField(strip=False, widget=forms.PasswordInput)


def _login_rate_limit(request, username):
    limiter = RateLimiter()
    realm = current_realm()
    config = get_config()
    limits = [('ip', SessionManager.get_client_ip(request))]
    if username:
        limits.append(('user', username.casefold()))
    for scope, value in limits:
        policy = config.get_dict(f'security.rate_limiting.{scope}', {})
        allowed, _, wait = limiter.check_rate_limit(
            f'employee-login:{realm}:{scope}:{value}',
            max_attempts=policy.get('max_attempts'), window_seconds=policy.get('window_seconds'),
        )
        if not allowed:
            return wait
    return 0


def _destination(request):
    parameters = request.POST if request.method == 'POST' else request.GET
    targets = parameters.getlist('next')
    return targets[0] if len(targets) == 1 and targets[0] in _LOGIN_DESTINATIONS else 'serviceCenter'


def _sign_in(request, destination):
    query = urlencode({'next': destination})
    if directory_login_options():
        return redirect(f"{reverse('login')}?{query}")
    external = [option for option in employee_realm_options(request, destination) if option['providers']]
    if external:
        if not any(option['name'] == current_realm() for option in external):
            query = urlencode({'next': destination, 'realm': external[0]['name']})
        return redirect(f"{reverse('auth')}?{query}")
    return redirect('serviceCenter')


def _login_methods(request, options, groups, destination):
    config = get_config()
    realm = current_realm()
    multiple = len(realm_names()) > 1
    local = getattr(settings, 'CONTROL_ENABLED', False) and config.get('login.show_local_admin', True) is True

    def switch(method, target=realm):
        params = {'method': method}
        if multiple:
            params['realm'] = target
        if destination != 'serviceCenter':
            params['next'] = destination
        return reverse('login') + '?' + urlencode(params)

    requested = request.GET.get('method') if request.method == 'GET' else 'directory'
    is_local = requested == 'local' and local
    pinned = requested == 'directory' and any(option['name'] == realm for option in options)
    methods = employee_methods(groups, options=options, password_url=lambda target: switch('directory', target),
                               multiple=multiple, select_primary=not (is_local or pinned))
    if is_local:
        primary = dict(mode='local', label=gettext('本地管理员登录'))
    else:
        if pinned:
            primary = next(m for m in methods if m['mode'] == 'directory')
        elif methods:
            primary = methods[0]
        else:
            primary = dict(mode='unavailable', label=gettext('登录'))
        if primary in methods:
            methods.remove(primary)
        if local:
            methods.append(dict(mode='local', icon='shield', label=gettext('本地管理员登录'), url=switch('local')))
    return {'primary': primary, 'alternatives': methods}


def _login_page(request, options, *, status=200, error='', wait=0):
    realm = current_realm()
    destination = _destination(request)
    session_realm = request.session.get(REALM_SESSION_KEY, current_realm())
    if session_realm not in realm_names():
        session_realm = current_realm()
    with use_realm(session_realm):
        identity_context = employee_identity_context(SessionManager.get_authorization(request))
    groups = employee_realm_options(request, destination)
    assistance = []
    for option in groups:
        with use_realm(option['name']):
            # Password users also need the recovery page's help desk fallback.
            has_entry = directory_login_enabled() or bool(option['providers'])
            available = {
                action: operation_supported(action) and bool(has_entry or recovery_policy(action))
                for action in ('reset', 'unlock')
            }
        if any(available.values()):
            assistance.append({'name': option['name'], 'label': option['label'], **available})
    response = render(request, 'login.html', {
        **identity_context,
        'directory_options': options,
        'selected_realm': realm,
        'multiple_realms': len(realm_names()) > 1,
        'login_error': error,
        'login_assistance': assistance,
        'next': destination,
        **_login_methods(request, options, groups, destination),
    }, status=status)
    if wait:
        response['Retry-After'] = str(wait)
    return response


def _login_rejected(request, options, username=''):
    audit_logger.log_auth_failure(username, 'INVALID_CREDENTIALS')
    return _login_page(request, options, status=401, error=LOGIN_ERROR)


@sensitive_post_parameters('password')
@require_http_methods(('GET', 'POST'))
@never_cache
@csrf_protect
@ensure_csrf_cookie
def login(request):
    options = directory_login_options()
    if request.method == 'GET':
        return _login_page(request, options)
    if not options:
        return _sign_in(request, _destination(request))

    form = DirectoryLoginForm(request.POST)
    username = ''
    if form.is_valid():
        valid, candidate = format2username(form.cleaned_data['username'])
        if valid and candidate.isprintable():
            username = candidate
    try:
        wait = _login_rate_limit(request, username)
    except Exception:
        logger.warning('暂时无法检查员工登录限流')
        return _login_page(request, options, status=503, error=gettext('暂时无法登录，请稍后重试。'))
    if wait:
        audit_logger.log_auth_failure(username, 'RATE_LIMITED')
        return _login_page(request, options, status=429, error=gettext('登录尝试过于频繁，请稍后重试。'), wait=wait)
    if not username or not directory_login_enabled():
        return _login_rejected(request, options)

    try:
        with LDAPFactory.create_adapter() as adapter:
            identity = adapter.resolve_identity(username)
            canonical = identity['username']
            stable_id = identity['stable_id']
            if not all(isinstance(value, str) and value for value in (canonical, stable_id)):
                return _login_rejected(request, options, username)
            accepted, _ = adapter.authenticate(canonical, form.cleaned_data['password'])
            if accepted is not True:
                return _login_rejected(request, options, username)
            if adapter.resolve_identity(canonical)['stable_id'] != stable_id:
                return _login_rejected(request, options, username)
        SessionManager.bind_directory_identity(request, canonical, stable_id)
    except LDAPException:
        return _login_rejected(request, options, username)
    except Exception:
        logger.warning('暂时无法建立员工登录会话')
        return _login_rejected(request, options, username)

    audit_logger.log_ldap_operation('authenticate', canonical, 'success', stable_id=stable_id)
    return redirect(_destination(request))


@require_POST
@never_cache
@csrf_protect
def logout(request):
    SessionManager.clear_session(request)
    request.session.flush()
    return redirect('serviceCenter')


@require_GET
@never_cache
def security(request):
    authorization = SessionManager.get_authorization(request)
    if not authorization:
        return _sign_in(request, 'security')
    context = employee_identity_context(authorization)
    if 'write_scope' in authorization:
        query = urlencode({'next': 'security', 'realm': authorization['realm'], 'provider': authorization['provider']})
        return redirect(f"{reverse('auth')}?{query}")
    if not context['can_operate']['manage_factors']:
        return redirect('serviceCenter')

    from apps.password_manager.contacts import contacts_enabled
    from apps.password_manager.factors import totp_enabled
    from apps.password_manager.passkeys import passkeys_enabled
    from apps.password_manager.personal_codes import personal_codes_enabled

    context.update(
        username=authorization['username'],
        code=authorization['code'],
        totp_enabled=totp_enabled(),
        passkeys_enabled=passkeys_enabled(),
        personal_recovery_codes_enabled=personal_codes_enabled(),
        contacts_enabled=contacts_enabled(),
    )
    return render(request, 'security.html', context)


def _history_entries(authorization, query=None):
    realm = authorization['realm']
    subject = _identity_digest(realm, 'target', authorization['stable_id'])
    if not subject:
        return []

    events = AuditEvent.objects.filter(
        realm=realm, target_id=subject, kind__in=('ldap_operation', 'approval', 'mfa'),
    ).values('kind', 'created_at', 'data')[:_HISTORY_LIMIT]
    query = query or {}
    term = query.get('q', '').casefold()
    selected_action = query.get('action')
    selected_status = query.get('status')
    entries = []
    for event in events:
        data = event['data']
        if not isinstance(data, dict):
            continue
        operation = data.get('operation', '')
        status = data.get('status')
        if not isinstance(operation, str) or not isinstance(status, str):
            continue
        action = _HISTORY_ACTIONS.get((event['kind'], operation))
        label = _HISTORY_STATUSES.get(status)
        if not action or not label:
            continue
        if selected_action and selected_action != (operation or event['kind']):
            continue
        if selected_status and selected_status != status:
            continue
        if term and not any(term in str(value).casefold() for value in (action, label)):
            continue
        entries.append({'created_at': event['created_at'], 'action': action, 'status': label})
    return entries


@require_GET
@never_cache
def history(request):
    authorization = SessionManager.get_authorization(request)
    if not authorization:
        return _sign_in(request, 'history')
    context = employee_identity_context(authorization)
    if not context['can_operate']['query'] or authorization['provider'] == 'recovery':
        return redirect('serviceCenter')
    if not authorization_in_directory_scope(authorization['username'], authorization['stable_id']):
        return _sign_in(request, 'history')

    context['history_available'] = getattr(settings, 'CONTROL_ENABLED', False)
    if not context['history_available']:
        return render(request, 'history.html', context)
    try:
        actions = tuple((operation or kind, label) for (kind, operation), label in _HISTORY_ACTIONS.items())
        filters = (
            ('action', gettext('操作'), actions),
            ('status', gettext('结果'), tuple(_HISTORY_STATUSES.items())),
        )
        query = table_query(request, search_param='q', filters=filters)
        page = paginate(request, _history_entries(authorization, query), query=query, search_param='q',
                        search_placeholder=gettext('搜索操作或结果'), filters=filters)
        context.update(page=page, entries=page.object_list, history_filtered=bool(query))
    except DatabaseError:
        logger.warning('无法读取员工本人历史记录')
        context['history_error'] = gettext('暂时无法读取操作记录，请稍后重试。')
        return render(request, 'history.html', context, status=503)
    return render(request, 'history.html', context)


@require_GET
@never_cache
def help_page(request):
    return render(request, 'help.html', employee_identity_context(SessionManager.get_authorization(request)))
