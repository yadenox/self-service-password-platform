from django.db import DatabaseError
from django.shortcuts import render
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST
from redis.exceptions import RedisError

from utils.audit_logger import AuditPersistenceError
from utils.config.config_manager import ConfigurationError
from utils.config.realms import realm_label
from utils.ldap.errors import LDAPException
from utils.ldap.factory import LDAPFactory

from .forms import AccountDiagnosticsForm
from .permissions import console_access
from .views import _admin_audit, _credential_attempt_allowed


_OPERATION = 'account_diagnostics'
_UNAVAILABLE = gettext_lazy('暂时无法完成账号诊断，请稍后重试。')
_UNKNOWN = (gettext_lazy('无法确认'), 'unknown')
_SUMMARIES = {
    'eligible': gettext_lazy('该账号符合当前目录的自助准入条件。'),
    'not_found': gettext_lazy('当前目录搜索范围内没有找到匹配账号。'),
    'ambiguous': gettext_lazy('当前目录搜索范围内有多个匹配账号，无法确认唯一对象。'),
    'outside_ou': gettext_lazy('该账号超出允许的目录范围，请核对 OU 和账号 DN 模板。'),
    'excluded_ou': gettext_lazy('该账号位于自助服务的排除 OU 范围内。'),
    'group_required': gettext_lazy('该账号未满足自助服务的安全组准入要求。'),
    'disabled': gettext_lazy('该账号已禁用。'),
    'expired': gettext_lazy('该账号已过期。'),
    'locked': gettext_lazy('该账号当前已锁定。'),
    'protected': gettext_lazy('该账号受保护。'),
    'directory_error': gettext_lazy('无法确认该账号的目录状态。'),
}
_MATCHES = {
    'unique': (gettext_lazy('唯一匹配'), 'ok'), 'none': (gettext_lazy('当前范围无匹配'), 'warning'),
    'ambiguous': (gettext_lazy('多个匹配'), 'warning'),
}
_OUS = {
    'allowed': (gettext_lazy('在允许范围内'), 'ok'), 'excluded': (gettext_lazy('在排除范围内'), 'warning'),
    'outside': (gettext_lazy('超出允许范围'), 'warning'), 'unrestricted': (gettext_lazy('未配置 OU 限制'), 'ok'),
}
_GROUPS = {
    'allowed': (gettext_lazy('符合安全组要求'), 'ok'), 'required': (gettext_lazy('未满足安全组要求'), 'warning'),
    'unrestricted': (gettext_lazy('未配置安全组限制'), 'ok'),
}
_ACCOUNT_STATES = (
    ('disabled', gettext_lazy('账号启用状态'), gettext_lazy('未标记禁用'), gettext_lazy('已禁用')),
    ('expired', gettext_lazy('账号有效期'), gettext_lazy('未标记过期'), gettext_lazy('已过期')),
    ('locked', gettext_lazy('锁定状态'), gettext_lazy('未锁定'), gettext_lazy('已锁定')),
    ('protected', gettext_lazy('账号保护'), gettext_lazy('无已知保护限制'), gettext_lazy('受保护')),
)


def _render(request, *, status=200, result=None, error='', wait=0):
    response = render(request, 'control/account_diagnostics.html', {
        'account_form': AccountDiagnosticsForm(), 'realm_label': realm_label(request.console_realm),
        'result': result, 'error': error,
    }, status=status)
    if wait:
        response['Retry-After'] = str(wait)
    return response


def _row(label, observation):
    value, status = observation
    return {'label': label, 'value': value, 'status': status}


def _diagnose(username):
    readable = False
    details = {}
    try:
        with LDAPFactory.create_adapter(read_only=True) as adapter:
            readable = adapter.probe_base() is True
            if readable:
                details = adapter.diagnose_scope(username)
    except (LDAPException, ConfigurationError, OSError):
        pass

    reason = details.get('reason')
    if reason not in _SUMMARIES:
        reason = 'directory_error'
    rows = [
        _row(gettext('目录读取'), (gettext('当前目录查询基准可读'), 'ok') if readable else (gettext('无法读取当前目录查询基准'), 'warning')),
        _row(gettext('账号匹配'), _MATCHES.get(details.get('match'), _UNKNOWN)),
    ]
    if details.get('match') == 'unique':
        for name, label, ok, warning in _ACCOUNT_STATES:
            value = details.get(name)
            state = _UNKNOWN
            if isinstance(value, bool):
                state = (warning, 'warning') if value else (ok, 'ok')
            rows.append(_row(label, state))
        rows.append(_row(gettext('OU 范围'), _OUS.get(details.get('ou'), _UNKNOWN)))
        rows.append(_row(gettext('安全组准入'), _GROUPS.get(details.get('group'), _UNKNOWN)))
    result = {'summary': _SUMMARIES[reason], 'eligible': reason == 'eligible', 'rows': rows}
    return result, reason == 'directory_error'


@sensitive_post_parameters()
@console_access('operator')
@require_POST
@csrf_protect
def diagnose_account(request):
    audit_context = {'request': request, 'realm': request.console_realm}
    try:
        try:
            allowed, wait = _credential_attempt_allowed(request, 'account-diagnostics', request.user.pk)
        except (ValueError, RuntimeError, OSError, RedisError):
            _admin_audit(_OPERATION, 'failure', **audit_context)
            return _render(request, status=503, error=_UNAVAILABLE)

        if not allowed:
            _admin_audit(_OPERATION, 'denied', **audit_context)
            return _render(request, status=429, error=gettext('诊断请求过于频繁，请稍后重试。'), wait=wait)

        form = AccountDiagnosticsForm(request.POST)
        if (request.GET or request.FILES or set(request.POST) - {'username', 'csrfmiddlewaretoken'}
                or len(request.POST.getlist('username')) != 1 or not form.is_valid()):
            _admin_audit(_OPERATION, 'denied', **audit_context)
            return _render(request, status=400, error=gettext('请填写单个目录用户名。'))

        username = form.cleaned_data['username']
        result, failed = _diagnose(username)
        _admin_audit(_OPERATION, 'failure' if failed else 'success', object_id=username.casefold(),
                     require_persistence=True, **audit_context)
    except (AuditPersistenceError, DatabaseError):
        return _render(request, status=503, error=_UNAVAILABLE)
    return _render(request, status=503 if failed else 200, result=result)
