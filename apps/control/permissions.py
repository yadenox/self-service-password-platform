from functools import partial, wraps

from django.conf import settings
from django.contrib.auth import get_user, logout
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.backends.db import SessionStore
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers, patch_vary_headers
from django.utils.translation import gettext, gettext_lazy

from apps.control.models import ControlIdentity
from utils.config.realms import realm_label, realm_names, use_realm


ROLE_PERMISSIONS = {
    'system': 'manage_console_users',
    'approver': 'review_approval',
    'auditor': 'view_audit',
    'analyst': 'analyze_lockouts',
    'operator': 'view_diagnostics',
    'tester': 'view_mock_inbox',
}
ROLE_LABELS = {
    'system': gettext_lazy('系统管理员'),
    'approver': gettext_lazy('审批员'),
    'auditor': gettext_lazy('审计员'),
    'analyst': gettext_lazy('账号锁定分析员'),
    'operator': gettext_lazy('部署运维员'),
    'tester': gettext_lazy('Mock 测试员'),
}
REALM_ROLES = tuple(role for role in ROLE_PERMISSIONS if role != 'system')
WEB_REALM_ROLES = tuple(role for role in REALM_ROLES if role != 'tester')
GROUP_PREFIX = 'sspp:console:'
SESSION_COOKIE = 'sspp_console_session'
SESSION_SALT = 'sspp.console.session.v1'
SESSION_AGE = 30 * 60
SESSION_REALM = 'console_realm'


def mock_console_enabled(realm=None):
    from utils.config.mock import mock_channel, mock_enabled

    return mock_enabled() and any(
        mock_channel(channel, name)
        for name in (realm_names() if realm is None else (realm,))
        for channel in ('email', 'sms')
    )


def role_group_name(role, realm=None):
    if role == 'system' and realm is None:
        return f'{GROUP_PREFIX}system'
    if role not in REALM_ROLES or realm not in realm_names():
        raise ValueError('角色或目录域无效。')
    return f'{GROUP_PREFIX}{realm}:{role}'


def bootstrap_roles():
    assignments = [('system', None)] + [(role, realm) for realm in realm_names() for role in WEB_REALM_ROLES]
    permissions = Permission.objects.filter(content_type__app_label='control', content_type__model='controlidentity')
    by_code = {permission.codename: permission for permission in permissions}
    if not {ROLE_PERMISSIONS[role] for role in ('system', *WEB_REALM_ROLES)} <= by_code.keys():
        raise RuntimeError('需要先运行 Django 数据库迁移。')
    testing_realms = [realm for realm in realm_names() if mock_console_enabled(realm)]
    if testing_realms:
        code = ROLE_PERMISSIONS['tester']
        by_code[code], _ = Permission.objects.get_or_create(
            content_type=ContentType.objects.get_for_model(ControlIdentity),
            codename=code,
            defaults={'name': 'Can view the isolated mock inbox'},
        )
        assignments.extend(('tester', realm) for realm in testing_realms)
    for role, realm in assignments:
        group, _ = Group.objects.get_or_create(name=role_group_name(role, realm))
        group.permissions.set([by_code[ROLE_PERMISSIONS[role]]])


def grant_role(user, role, realm=None):
    from .directory_roles import is_directory_user

    if is_directory_user(user):
        raise ValueError('目录管理员需要通过目录用户或组授权。')
    group_name = role_group_name(role, realm)
    if role == 'tester' and not mock_console_enabled(realm):
        raise ValueError('此目录域未启用 Mock 测试收件箱。')
    group = Group.objects.get(name=group_name)
    user.groups.add(group)


def revoke_role(user, role, realm=None):
    from .directory_roles import is_directory_user

    if is_directory_user(user):
        raise ValueError('目录管理员需要通过目录用户或组撤销授权。')
    group = Group.objects.get(name=role_group_name(role, realm))
    user.groups.remove(group)


def roles_for(user):
    if not user.is_authenticated or not user.is_active:
        return False, {}
    from .directory_roles import is_directory_user, session_roles

    if is_directory_user(user):
        system, realms, _ = session_roles(user)
        return system, realms
    memberships = set(user.groups.filter(
        name__startswith=GROUP_PREFIX,
        permissions__content_type__app_label='control',
        permissions__content_type__model='controlidentity',
    ).values_list('name', 'permissions__codename'))
    system = (role_group_name('system'), ROLE_PERMISSIONS['system']) in memberships
    realms = {}
    for realm in realm_names():
        roles = frozenset(
            role for role in REALM_ROLES
            if (role_group_name(role, realm), ROLE_PERMISSIONS[role]) in memberships
            and (role != 'tester' or mock_console_enabled(realm))
        )
        if roles:
            realms[realm] = roles
    return system, realms


def approver_identity(user, realm):
    from .directory_role_models import DirectoryConsolePrincipal
    from .directory_roles import is_directory_user

    model = DirectoryConsolePrincipal if is_directory_user(user) else ControlIdentity
    return model.objects.filter(user=user, realm=realm).values_list('stable_id', flat=True).first()


def console_session(view=None, *, employee_entry=False):
    if view is None:
        return partial(console_session, employee_entry=employee_entry)

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        from .directory_login import DIRECTORY_SESSION_KEY, employee_binding_matches, employee_console_identity

        if not getattr(settings, 'CONTROL_ENABLED', False):
            raise Http404

        original_session, original_user = request.session, request.user
        session_key = request.get_signed_cookie(SESSION_COOKIE, default=None, salt=SESSION_SALT, max_age=SESSION_AGE)
        session = SessionStore(session_key)
        binding = session.get(DIRECTORY_SESSION_KEY)
        request.console_is_directory = False
        if employee_entry or binding is not None:
            request.console_employee_session = original_session
            request.console_employee_identity = employee_console_identity(request)
        request.session = session
        try:
            request.user = get_user(request)
            if binding is not None:
                if employee_binding_matches(request, binding):
                    request.console_is_directory = True
                    request.console_display_name = request.console_employee_identity.username
                else:
                    logout(request)
            response = view(request, *args, **kwargs)
            if hasattr(response, 'render'):
                response = response.render()

            cookie_path = reverse('console_home')
            if request.session.is_empty() and SESSION_COOKIE in request.COOKIES:
                response.delete_cookie(SESSION_COOKIE, path=cookie_path, samesite='Strict')
            elif request.session.modified and not request.session.is_empty() and response.status_code < 500:
                try:
                    request.session.save()
                except UpdateError:
                    response = HttpResponseForbidden(gettext('控制台会话已失效，请重新登录。'))
                    response.delete_cookie(SESSION_COOKIE, path=cookie_path, samesite='Strict')
                else:
                    response.set_signed_cookie(
                        SESSION_COOKIE, request.session.session_key, salt=SESSION_SALT,
                        max_age=request.session.get_expiry_age(), path=cookie_path,
                        secure=settings.SESSION_COOKIE_SECURE, httponly=True, samesite='Strict',
                    )
            add_never_cache_headers(response)
            patch_vary_headers(response, ['Cookie'])
            response['Referrer-Policy'] = 'same-origin'
            return response
        finally:
            request.session, request.user = original_session, original_user

    return wrapped


def require_recent_console_mfa(request):
    from . import mfa

    if not mfa.recent_console_mfa(request):
        return render(request, 'control/mfa_reauth_required.html', {
            'fresh_age_minutes': mfa._FRESH_AGE // 60,
        }, status=403)
    return None


def console_access(role=None, *, recent=False):
    if role is not None and role not in ROLE_PERMISSIONS:
        raise ValueError('控制台角色无效。')

    def decorate(view):
        @console_session
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            from .directory_login import directory_console_roles
            from .directory_roles import is_directory_user
            from .mfa import console_mfa_required, console_mfa_session_valid

            selected = request.session.get(SESSION_REALM)
            if role == 'tester' and not mock_console_enabled(selected):
                raise Http404
            if not request.user.is_authenticated:
                return redirect('console_login')
            if not console_mfa_session_valid(request):
                request.session.flush()
                return redirect('console_login')

            directory_user = is_directory_user(request.user)
            if request.console_is_directory or directory_user:
                current_roles = directory_console_roles(request, request.user)
                system, realms = current_roles if current_roles is not None else (False, {})
            else:
                system, realms = roles_for(request.user)
            if not system and not realms:
                request.session.flush()
                return HttpResponseForbidden(gettext('控制台访问权限已撤销。'))

            if selected not in realms and role != 'tester':
                selected = next(iter(realms), None)
            if role == 'system' and not system:
                return HttpResponseForbidden(gettext('当前账号没有系统管理权限。'))
            if role in REALM_ROLES and role not in realms.get(selected, ()):
                return HttpResponseForbidden(gettext('当前账号没有此目录域的操作权限。'))

            request.console_is_system = system
            request.console_mfa_required = console_mfa_required()
            request.console_file_config = system and getattr(settings, 'SSPP_FILE_CONFIG', False)
            request.console_managed_config = False
            if system:
                from utils.config.managed_runtime import managed_config_enabled

                request.console_managed_config = request.console_file_config or managed_config_enabled()
            request.console_realm = selected
            request.console_realms = [(name, realm_label(name)) for name in realms]
            request.console_roles = realms.get(selected, frozenset())
            request.console_can_view_integrations = system or 'operator' in request.console_roles
            request.console_stable_id = None
            if role == 'approver':
                request.console_stable_id = approver_identity(request.user, selected)
                if not request.console_stable_id:
                    return HttpResponseForbidden(gettext('该账号尚未绑定当前目录域的审核员身份。'))

            if recent == 'always' or (recent and request.method not in ('GET', 'HEAD', 'OPTIONS')):
                response = require_recent_console_mfa(request)
                if response is not None:
                    return response
            if selected is not None:
                with use_realm(selected):
                    return view(request, *args, **kwargs)
            return view(request, *args, **kwargs)

        return wrapped

    return decorate
