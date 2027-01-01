from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model, login, logout, password_validation
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.hashers import check_password
from django.contrib.auth.models import Group
from django.db import DatabaseError, transaction
from django.db.models import Prefetch, Q
from django.http import Http404, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from redis.exceptions import RedisError

from apps.control.approval_models import ApprovalRequest
from apps.control.audit_models import AuditEvent
from apps.control.lockout_models import LockoutEvent
from apps.password_manager.response_handler import SessionManager
from utils.audit_logger import AuditPersistenceError, get_audit_logger
from utils.config import get_config
from utils.config.realms import enabled_providers, realm_label, realm_names
from utils.oauth import OAuthFactory
from utils.rate_limiter import RateLimiter, cache_supports_atomic_operations

from .directory_security import ad_channel_binding_status
from . import mfa
from .forms import (
    MAX_PASSWORD_LENGTH, AccountDiagnosticsForm, ConsoleLoginForm, ConsolePasswordChangeForm, ConsoleRoleForm,
    MockRevealForm,
)
from .pagination import paginate, table_query
from .permissions import (
    GROUP_PREFIX, REALM_ROLES, ROLE_LABELS, SESSION_AGE, SESSION_REALM, WEB_REALM_ROLES,
    console_access, console_session, grant_role, revoke_role, role_group_name, roles_for,
)
from .presentation import provider_label


NAVIGATION = {
    'approver': ('console_approvals', gettext_lazy('审批'), gettext_lazy('核对密码重置与解锁请求，批准、拒绝或撤回授权。')),
    'auditor': ('console_audit', gettext_lazy('审计'), gettext_lazy('按时间与事件筛选审计记录，导出授权范围内的结果。')),
    'analyst': ('console_lockouts', gettext_lazy('锁定分析'), gettext_lazy('查看锁定来源及趋势，协助排查反复锁定。')),
    'operator': ('console_diagnostics', gettext_lazy('配置诊断'), gettext_lazy('查看当前目录域的部署配置，或诊断单个目录账号。')),
    'tester': ('console_testing', gettext_lazy('Mock 测试中心'), gettext_lazy('查看当前目录域的模拟邮件和短信。')),
}


def _admin_audit(operation, status, *, request=None, realm='', object_id='', require_persistence=False):
    username = ''
    if request and request.user.is_authenticated:
        username = getattr(request, 'console_display_name', request.user.get_username())
    get_audit_logger().log_admin_event(
        operation, status, realm=realm, username=username, object_id=object_id, require_persistence=require_persistence,
    )


def _credential_attempt_allowed(request, operation, account):
    limiter = RateLimiter()
    limiter.enabled = True
    prefix = f'console:{operation}'
    allowed, _, wait = limiter.check_rate_limit(f'{prefix}:ip:{SessionManager.get_client_ip(request)}', 20, 300)
    if not allowed:
        return False, wait
    allowed, _, wait = limiter.check_rate_limit(f'{prefix}:account:{account}', 5, 300)
    return allowed, wait


@sensitive_variables('password')
def _authenticate_local_console_user(username, password):
    from .directory_roles import is_directory_user

    model = get_user_model()
    try:
        user = model._default_manager.get_by_natural_key(username)
    except model.DoesNotExist:
        user = None
    if user is None or is_directory_user(user):
        model().set_password(password)
        return None
    if user.check_password(password) and ModelBackend().user_can_authenticate(user):
        return user
    return None


@sensitive_post_parameters()
@console_session
@require_http_methods(['GET', 'POST'])
@csrf_protect
def login_view(request):
    from .directory_login import directory_console_roles
    from .directory_roles import is_directory_user

    if request.user.is_authenticated:
        if request.console_is_directory or is_directory_user(request.user):
            system, realms = directory_console_roles(request, request.user) or (False, {})
        else:
            system, realms = roles_for(request.user)
        if (system or realms) and mfa.console_mfa_session_valid(request):
            return redirect('console_home')
        logout(request)

    if request.method == 'GET' and mfa.console_mfa_required():
        pending = mfa.get_pending_console_login(request)
        if pending is not None:
            return redirect('console_mfa_challenge' if mfa.console_mfa_enrolled(pending.user) else 'console_mfa_activate')

    form = ConsoleLoginForm(request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        username = form.cleaned_data['username']
        try:
            allowed, wait = _credential_attempt_allowed(request, 'login', username.casefold())
        except (ValueError, RuntimeError, OSError, RedisError):
            form.add_error(None, gettext('登录暂不可用，请稍后再试。'))
            _admin_audit('console_login', 'failure')
            return render(request, 'control/login.html', {'form': form}, status=503)
        if not allowed:
            form.add_error(None, gettext('尝试次数过多，请稍后再试。'))
            _admin_audit('console_login', 'denied')
            response = render(request, 'control/login.html', {'form': form}, status=429)
            response['Retry-After'] = str(wait)
            return response

        user = _authenticate_local_console_user(username, form.cleaned_data['password'])
        if user is not None:
            system, realms = roles_for(user)
            if system or realms:
                if mfa.console_mfa_required():
                    try:
                        enrolled = mfa.begin_pending_console_login(request, user)
                    except DatabaseError:
                        form.add_error(None, gettext('登录暂不可用，请稍后再试。'))
                        return render(request, 'control/login.html', {'form': form}, status=503)
                    return redirect('console_mfa_challenge' if enrolled else 'console_mfa_activate')
                login(request, user, backend='django.contrib.auth.backends.ModelBackend')
                request.session.set_expiry(timezone.now() + timedelta(seconds=SESSION_AGE))
                selected = next(iter(realms), None)
                if selected is not None:
                    request.session[SESSION_REALM] = selected
                _admin_audit('console_login', 'success', request=request, realm=selected or '')
                return redirect('console_home')
        form.add_error(None, gettext('账号或密码不正确，或该账号尚未获得控制台权限。'))
        _admin_audit('console_login', 'denied')
        return render(request, 'control/login.html', {'form': form}, status=401)
    return render(request, 'control/login.html', {'form': form})


@console_session
@require_POST
@csrf_protect
def logout_view(request):
    if request.user.is_authenticated:
        if request.console_is_directory:
            realm = request.console_employee_identity.realm
        else:
            _, realms = roles_for(request.user)
            selected = request.session.get(SESSION_REALM)
            realm = selected if selected in realms else ''
        _admin_audit('console_logout', 'success', request=request, realm=realm)
        logout(request)
    else:
        request.session.flush()
    return redirect('console_login')


@sensitive_post_parameters()
@console_access(recent=True)
@require_http_methods(['GET', 'POST'])
@csrf_protect
@sensitive_variables('form', 'context', 'previous')
def change_console_password(request):
    if request.console_is_directory:
        return HttpResponseForbidden(gettext('员工账号通过员工入口修改密码。'))
    template = 'control/change_password.html'
    if request.method == 'GET':
        return render(request, template, {'form': ConsolePasswordChangeForm(request.user)})

    operation = 'console_password_change'
    audit_context = {'request': request, 'realm': request.console_realm or ''}
    try:
        allowed, wait = _credential_attempt_allowed(request, 'password-change', request.user.pk)
    except (ValueError, RuntimeError, OSError, RedisError):
        _admin_audit(operation, 'failure', **audit_context)
        return render(request, template, {
            'form': ConsolePasswordChangeForm(request.user), 'error': gettext('暂时无法修改密码，请稍后再试。'),
        }, status=503)
    if not allowed:
        _admin_audit(operation, 'denied', **audit_context)
        response = render(request, template, {
            'form': ConsolePasswordChangeForm(request.user), 'error': gettext('尝试次数过多，请稍后再试。'),
        }, status=429)
        response['Retry-After'] = str(wait)
        return response

    form = ConsolePasswordChangeForm(request.user, request.POST)
    context = {'form': form}
    if not form.is_valid():
        _admin_audit(operation, 'denied', **audit_context)
        return render(request, template, context, status=400)

    try:
        with transaction.atomic():
            # The encoded password is the concurrency guard for both supported databases.
            previous = request.user.password
            user = form.save(commit=False)
            updated = get_user_model()._default_manager.filter(
                pk=user.pk, password=previous, is_active=True,
            ).update(password=user.password)
            if updated:
                password_validation.password_changed(form.cleaned_data['new_password1'], user)
                _admin_audit(operation, 'success', require_persistence=True, **audit_context)
    except (AuditPersistenceError, DatabaseError):
        _admin_audit(operation, 'failure', **audit_context)
        form.add_error(None, gettext('无法保存密码变更，请稍后再试。'))
        return render(request, template, context, status=503)

    if not updated:
        _admin_audit(operation, 'denied', **audit_context)
    logout(request)
    return redirect('console_login')


@console_access()
@require_GET
def home(request):
    cards = [NAVIGATION[role] for role in REALM_ROLES if role in request.console_roles]
    if request.console_is_system:
        cards.append(('console_roles', gettext('权限管理'), gettext('为控制台账号分配或撤回指定目录域的角色。')))
    if request.console_managed_config:
        description = (
            gettext('敏感明文会脱敏，单个环境变量引用只显示变量名。绑定目标不变时，凭据留空可保留原值。')
            if request.console_file_config else gettext('编辑托管配置、预览变更和管理发布版本。')
        )
        cards.append(('console_settings', gettext('配置中心'), description))
        cards.append(('console_branding', gettext('品牌与界面'), gettext('设置员工服务名称、主题和账号展示，查看登录前后的效果。')))
    if request.console_can_view_integrations:
        cards.append(('console_integrations', gettext('应用集成'), gettext('核对办公平台和 OIDC 配置，复制员工入口与授权回调。')))
    now = timezone.now()
    realm = request.console_realm
    summaries = []
    if 'approver' in request.console_roles:
        pending = ApprovalRequest.objects.filter(realm=realm, status=ApprovalRequest.Status.PENDING, expires_at__gt=now)
        summaries.append((gettext('待审批请求'), pending.count()))
    if 'auditor' in request.console_roles:
        midnight = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
        events = AuditEvent.objects.filter(realm=realm, created_at__range=(midnight, now))
        summaries.append((gettext('今日审计事件'), events.count()))
    if 'analyst' in request.console_roles:
        lockouts = LockoutEvent.objects.filter(realm=realm, occurred_at__range=(now - timedelta(hours=24), now))
        summaries.append((gettext('近 24 小时锁定事件'), lockouts.count()))
    return render(request, 'control/home.html', {'cards': cards, 'summaries': summaries})


@console_access()
@require_POST
@csrf_protect
def switch_realm(request):
    selected = request.POST.getlist('realm')
    if len(selected) != 1 or selected[0] not in dict(request.console_realms):
        return HttpResponseForbidden(gettext('当前账号没有此目录域的访问权限。'))
    request.session[SESSION_REALM] = selected[0]
    return redirect('console_home')


@console_access('system', recent=True)
@require_http_methods(['GET', 'POST'])
@csrf_protect
def role_management(request):
    form = ConsoleRoleForm(request.POST if request.method == 'POST' else None)
    form.fields['username'].label = gettext('本地控制台账号')
    if request.method == 'POST' and form.is_valid():
        result = _apply_role(request, form)
        if result is not None:
            return result

    groups = Group.objects.filter(name__startswith=GROUP_PREFIX).exclude(name__endswith=':tester').order_by('name')
    user_model = get_user_model()
    users = user_model._default_manager.filter(
        groups__in=groups, directory_console_principal__isnull=True,
    ).distinct().order_by(user_model.USERNAME_FIELD)
    role_groups = {'system': [role_group_name('system')]}
    for role in WEB_REALM_ROLES:
        role_groups[role] = [role_group_name(role, name) for name in realm_names()]
    filters = (
        ('status', gettext('状态'), (('active', gettext('启用')), ('inactive', gettext('停用')))),
        ('role', gettext('角色'), tuple((role, ROLE_LABELS[role]) for role in role_groups)),
    )
    query = table_query(request, search_param='q', filters=filters)
    if term := query.get('q'):
        users = users.filter(**{f'{user_model.USERNAME_FIELD}__icontains': term})
    if status := query.get('status'):
        users = users.filter(is_active=status == 'active')
    if role := query.get('role'):
        users = users.filter(groups__name__in=role_groups[role])
    users = users.prefetch_related(Prefetch('groups', queryset=groups, to_attr='console_groups'))
    page = paginate(request, users, query=query, search_param='q', search_placeholder=gettext('搜索管理员账号'),
                    filters=filters)
    labels = {role_group_name('system'): ROLE_LABELS['system']}
    for name in realm_names():
        labels.update({role_group_name(role, name): f'{realm_label(name)} / {ROLE_LABELS[role]}' for role in WEB_REALM_ROLES})
    for user in page:
        user.console_assignment_labels = [labels[group.name] for group in user.console_groups if group.name in labels]
    return render(request, 'control/roles.html', {'form': form, 'page': page})


def _apply_role(request, form):
    from .directory_roles import is_directory_user

    realm, role, action, username = (form.cleaned_data[name] for name in ('realm', 'role', 'action', 'username'))
    operation = f'console_role_{action}'
    user_model = get_user_model()
    try:
        target = user_model._default_manager.get_by_natural_key(username)
    except user_model.DoesNotExist:
        form.add_error('username', gettext('找不到该本地控制台账号。'))
        _admin_audit(operation, 'denied', request=request, realm=realm)
        return None
    if is_directory_user(target):
        form.add_error('username', gettext('找不到该本地控制台账号。'))
        _admin_audit(operation, 'denied', request=request, realm=realm)
        return None
    if target.pk == request.user.pk:
        form.add_error('username', gettext('请由其他系统管理员调整你的角色。'))
        _admin_audit(operation, 'denied', request=request, realm=realm, object_id=str(target.pk))
        return None
    try:
        with transaction.atomic():
            if action == 'grant':
                grant_role(target, role, realm)
            else:
                revoke_role(target, role, realm)
            _admin_audit(operation, 'success', request=request, realm=realm, object_id=str(target.pk),
                         require_persistence=True)
    except Group.DoesNotExist:
        form.add_error(None, gettext('此目录域的角色尚未初始化。'))
        _admin_audit(operation, 'failure', request=request, realm=realm, object_id=str(target.pk))
        return None
    except AuditPersistenceError:
        form.add_error(None, gettext('无法保存审计记录，角色未变更。'))
        return None
    return redirect('console_roles')


@console_access('tester')
@require_GET
def testing(request):
    from .mock_inbox import MockInboxUnavailable, list_messages

    try:
        messages = list_messages(request.console_realm, tester=request.user)
    except (MockInboxUnavailable, DatabaseError, OSError, RedisError):
        return render(request, 'control/testing.html', {'error': gettext('暂时无法读取模拟收件箱。')}, status=503)
    filters = (
        ('channel', gettext('渠道'), (('email', gettext('邮件')), ('sms', gettext('短信')))),
        ('purpose', gettext('用途'), (('reset', gettext('重置密码')), ('unlock', gettext('解锁账号')))),
        ('status', gettext('状态'), (('delivered', gettext('已投递')), ('failed', gettext('投递失败')))),
    )
    query = table_query(request, search_param='q', filters=filters)
    term = query.get('q', '').casefold()
    selected = {field: query[field] for field, _, _ in filters if field in query}
    messages = [message for message in messages if term in message['recipient'].casefold()
                and all(message[field] == value for field, value in selected.items())]
    page = paginate(request, messages, query=query, search_param='q', search_placeholder=gettext('搜索接收账号'),
                    filters=filters)
    return render(request, 'control/testing.html', {
        'messages': page.object_list, 'page': page, 'password_max_length': MAX_PASSWORD_LENGTH,
    })


@sensitive_post_parameters()
@console_access('tester', recent=True)
@require_POST
@csrf_protect
@sensitive_variables('form', 'message')
def reveal_mock_code(request, message_id):
    from .mock_inbox import MockInboxUnavailable, get_message

    template = 'control/mock_code.html'
    operation = 'mock_code_reveal'
    realm = request.console_realm
    audit_context = {'request': request, 'realm': realm}
    try:
        allowed, wait = _credential_attempt_allowed(request, 'mock-code-reveal', request.user.pk)
    except (ValueError, RuntimeError, OSError, RedisError):
        return render(request, template, {'error': gettext('暂时无法查看模拟验证码。')}, status=503)
    if not allowed:
        _admin_audit(operation, 'denied', **audit_context)
        response = render(request, template, {'error': gettext('尝试次数过多，请稍后再试。')}, status=429)
        response['Retry-After'] = str(wait)
        return response

    form = MockRevealForm(request.POST)
    if not form.is_valid() or not check_password(form.cleaned_data['password'], request.user.password):
        _admin_audit(operation, 'denied', **audit_context)
        return render(request, template, {'error': gettext('控制台登录密码不正确。')}, status=401)

    try:
        message = get_message(realm, message_id, tester=request.user)
        if message is None:
            return render(request, template, {'error': gettext('该模拟验证码已失效或无法查看。')}, status=404)
        _admin_audit(operation, 'success', object_id=message_id, require_persistence=True, **audit_context)
    except (AuditPersistenceError, MockInboxUnavailable, DatabaseError, OSError, RedisError):
        return render(request, template, {'error': gettext('暂时无法查看模拟验证码。')}, status=503)
    return render(request, template, {'message': message})


@console_access('approver')
@require_GET
def approvals(request):
    from apps.password_manager.approvals import _approval_uuid, approval_required, list_approvals

    statuses = {
        ApprovalRequest.Status.PENDING: gettext('待审批'),
        ApprovalRequest.Status.APPROVED: gettext('已批准'),
        ApprovalRequest.Status.DENIED: gettext('已拒绝'),
        ApprovalRequest.Status.REVOKED: gettext('已撤销'),
        ApprovalRequest.Status.CONSUMED: gettext('已使用'),
        ApprovalRequest.Status.EXPIRED: gettext('已过期'),
    }
    operations = {
        ApprovalRequest.Operation.RESET: gettext('重置密码'),
        ApprovalRequest.Operation.UNLOCK: gettext('解锁账号'),
    }
    selected = request.GET.get('status', '')
    if selected and selected not in statuses:
        return HttpResponseBadRequest(gettext('请选择有效的审批状态。'))
    filters = (('status', gettext('状态'), tuple(statuses.items())),
               ('operation', gettext('操作'), tuple(operations.items())))
    query = table_query(request, search_param='q', filters=filters, preserve=('request',))
    selected = query.get('status')
    entries = list_approvals(request.console_realm).select_related('reviewer')
    ids = request.GET.getlist('request')
    if ids:
        approval_id = _approval_uuid(ids[0]) if len(ids) == 1 else None
        if approval_id is None:
            raise Http404
        entries = entries.filter(pk=approval_id)
        query['request'] = str(approval_id)
    if term := query.get('q'):
        reviewer = f'reviewer__{get_user_model().USERNAME_FIELD}__icontains'
        entries = entries.filter(Q(requester__icontains=term) | Q(**{reviewer: term}))
    if operation := query.get('operation'):
        entries = entries.filter(operation=operation)
    active = Q(status__in=(ApprovalRequest.Status.PENDING, ApprovalRequest.Status.APPROVED))
    expired = active & Q(expires_at__lte=timezone.now())
    if selected == ApprovalRequest.Status.EXPIRED:
        entries = entries.filter(expired | Q(status=ApprovalRequest.Status.EXPIRED))
    elif selected:
        entries = entries.filter(status=selected).exclude(expired)
    page = paginate(request, entries, query=query, search_param='q', search_placeholder=gettext('搜索申请人或审核人'),
                    filters=filters)
    for item in page:
        item.console_status_code = item.current_status
        item.console_status = statuses[item.console_status_code]
        item.console_operation = operations.get(item.operation, item.operation)
        item.console_can_decide = item.stable_id != request.console_stable_id
        item.console_can_approve = approval_required(item.operation)
    return render(request, 'control/approvals.html', {'page': page, 'request_filtered': bool(ids)})


@console_access('approver', recent=True)
@require_POST
@csrf_protect
def approval_decision(request, approval_id, decision):
    from apps.password_manager.approvals import decide_approval

    if decision not in ('approve', 'deny', 'revoke'):
        return HttpResponseBadRequest(gettext('请选择有效的审批操作。'))
    if not decide_approval(
        approval_id, decision, realm=request.console_realm, reviewer=request.user,
        reviewer_stable_id=request.console_stable_id,
    ):
        return HttpResponseForbidden(gettext('无法执行此审批操作。请返回列表核对状态和权限。'))
    return redirect('console_approvals')


@console_access('operator')
@require_GET
def diagnostics(request):
    from utils.ldap.factory import LDAPFactory

    config = get_config()
    ldap_type = config.get('ldap.type', 'ad')
    adapter_type = LDAPFactory.adapter_type(ldap_type)
    tls = f'ldap.{ldap_type}.tls'
    rows = [
        (gettext('目录类型'), adapter_type.label or ldap_type if adapter_type else ldap_type),
        (gettext('自助解锁'), LDAPFactory.supports('unlock', config)),
        (gettext('办公平台'), gettext('、').join(
            provider_label(name, OAuthFactory.login_label(name, admin=True)) for name in enabled_providers()
        )),
        (gettext('RADIUS 附加验证'), config.get('mfa.radius.enabled', False)),
        (gettext('LDAP 证书及主机名验证'), config.get('ldap.use_ssl', True) and
         config.get(f'{tls}.validate', 'required') == 'required' and config.get(f'{tls}.validate_hostname', True)),
        (gettext('LDAP 启动严格权限检查'), config.get('ldap.security.validate_permissions_on_startup', True) and
         config.get('ldap.security.validation_mode', 'strict') == 'strict'),
        (gettext('会话 Cookie 使用 HTTPS'), settings.SESSION_COOKIE_SECURE),
        (gettext('限流缓存支持原子操作'), cache_supports_atomic_operations()),
    ]
    return render(request, 'control/diagnostics.html', {
        'rows': rows, 'account_form': AccountDiagnosticsForm(), 'realm_label': realm_label(request.console_realm),
        'directory_channel_binding': ad_channel_binding_status(config),
    })
