import csv
from datetime import UTC, datetime, time
from urllib.parse import urlencode

from django import forms
from django.core.paginator import Paginator
from django.http import HttpResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from apps.control.audit_models import AuditEvent
from apps.control.permissions import console_access
from utils.audit_logger import (
    AUDIT_EVENT_TYPES, AUDIT_STATUSES, AuditPersistenceError, get_audit_logger,
)


_COLUMNS = (
    "created_at", "realm", "event", "event_id", "actor_id", "target_id", "reviewer_id",
    "operation", "status", "reason", "provider", "method", "exception_type", "count",
)
_DIGEST_PATTERN = r"\A[0-9A-Fa-f]{64}\Z"
_EVENT_LABELS = {
    "account_unlock": "解锁账号",
    "account_unlock_rate_limit": "触发解锁限流",
    "admin": "控制台管理",
    "approval": "操作审批",
    "auth_failure": "身份验证失败",
    "csrf_attack": "拦截跨站请求",
    "exception": "系统异常",
    "ldap_operation": "目录操作",
    "ldap_user_not_found": "未找到目录账号",
    "mfa": "多因素验证",
    "oauth_failure": "OAuth 登录失败",
    "oauth_success": "OAuth 登录成功",
    "password_change_attempt": "尝试修改密码",
    "password_change_rate_limit": "触发改密限流",
    "password_reset": "重置密码",
    "password_reset_rate_limit": "触发重置限流",
    "rate_limit_hit": "触发限流",
    "security_event": "安全事件",
    "session_hijack": "检测到会话异常",
    "sms_mobile_resolve_failed": "未取得短信接收号码",
    "sms_send_failed": "短信发送失败",
    "sms_send_success": "短信发送成功",
    "sms_verify_failed": "短信验证失败",
    "sms_verify_success": "短信验证成功",
    "unauthorized_password_reset_attempt": "拦截未授权密码重置",
    "unauthorized_unlock_attempt": "拦截未授权解锁",
    "validation_error": "参数校验失败",
}
_ACTION_LABELS = {
    "approval_purge": "清理审批记录",
    "audit_export": "导出审计记录",
    "audit_purge": "清理审计记录",
    "authenticate": "验证目录账号",
    "change_password": "修改密码",
    "console_identity_remove": "解除审批身份绑定",
    "console_identity_set": "绑定审批身份",
    "console_login": "登录控制台",
    "console_logout": "退出控制台",
    "console_password_change": "修改控制台登录密码",
    "console_role_grant": "授予控制台角色",
    "console_role_revoke": "撤回控制台角色",
    "ding": "钉钉",
    "direct": "直接验证",
    "email": "邮件验证码",
    "feishu": "飞书",
    "lockout_import": "导入锁定事件",
    "lockout_lookup": "查询锁定原始记录",
    "lockout_purge": "清理锁定记录",
    "mock_code_reveal": "查看模拟验证码",
    "notice_purge": "清理通知记录",
    "notice_retry": "申请补发通知",
    "notice_test": "发送测试通知",
    "office_link_revoke": "撤销办公身份绑定",
    "account_diagnostics": "诊断目录账号",
    "console_mfa_issue_activation": "签发管理员激活码",
    "console_mfa_use_activation": "使用管理员激活码",
    "console_mfa_enroll": "绑定管理员动态口令",
    "console_mfa_verify": "验证管理员身份",
    "console_mfa_reverify": "重新验证管理员身份",
    "console_mfa_reset": "重置管理员验证方式",
    "console_mfa_revoke_sessions": "撤销管理员会话",
    "console_mfa_replace_recovery_codes": "替换管理员恢复码",
    "console_passkey_register": "绑定管理员通行密钥",
    "console_passkey_remove": "移除管理员通行密钥",
    "console_passkey_login": "验证管理员通行密钥",
    "console_directory_lookup": "查询目录授权对象",
    "console_directory_grant": "授予目录管理员角色",
    "console_directory_revoke": "撤回目录管理员角色",
    "console_directory_activation": "签发目录管理员激活码",
    "console_directory_reset": "重置目录管理员多因素验证",
    "console_directory_revoke_sessions": "撤销目录管理员会话",
    "app_integration_check": "检测平台应用令牌",
    "oauth": "OAuth 验证",
    "oidc": "OIDC 登录",
    "reset": "重置密码",
    "reset_password": "重置密码",
    "sms": "短信验证码",
    "totp": "动态口令",
    "unknown": "未知操作",
    "unlock": "解锁账号",
    "unlock_account": "解锁账号",
    "webhook_purge": "清理 Webhook 投递记录",
    "wework": "企业微信",
}
_STATUS_LABELS = {
    "approved": "已批准",
    "consumed": "已使用",
    "denied": "已拒绝",
    "disabled": "已停用",
    "disabling": "正在停用",
    "enrolled": "已启用",
    "failure": "失败",
    "not_locked": "未锁定",
    "rejected": "验证未通过",
    "requested": "已提交",
    "required": "待验证",
    "revoked": "已撤销",
    "success": "成功",
    "unknown": "结果未知",
    "verified": "已验证",
}


class AuditFilters(forms.Form):
    kind = forms.ChoiceField(
        label="事件", required=False,
        choices=[("", "全部")] + [(kind, _EVENT_LABELS.get(kind, kind)) for kind in sorted(AUDIT_EVENT_TYPES)],
    )
    status = forms.ChoiceField(
        label="结果", required=False,
        choices=[("", "全部")] + [(status, _STATUS_LABELS.get(status, status)) for status in sorted(AUDIT_STATUSES)],
    )
    since = forms.DateField(label="起始日期（UTC）", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    until = forms.DateField(label="结束日期（UTC）", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    actor_id = forms.RegexField(label="账号摘要", required=False, regex=_DIGEST_PATTERN, max_length=64)
    target_id = forms.RegexField(label="目标摘要", required=False, regex=_DIGEST_PATTERN, max_length=64)

    def clean(self):
        values = super().clean()
        since, until = values.get("since"), values.get("until")
        if since and until and since > until:
            self.add_error("until", "结束日期应晚于或等于起始日期。")
        return values


def _filtered_events(realm, filters):
    events = AuditEvent.objects.filter(realm=realm)
    if filters["kind"]:
        events = events.filter(kind=filters["kind"])
    if filters["status"]:
        events = events.filter(data__status=filters["status"])
    if filters["since"]:
        start = datetime.combine(filters["since"], time.min, tzinfo=UTC)
        events = events.filter(created_at__gte=start)
    if filters["until"]:
        end = datetime.combine(filters["until"], time.max, tzinfo=UTC)
        events = events.filter(created_at__lte=end)
    for field in ("actor_id", "target_id"):
        if filters[field]:
            events = events.filter(**{field: filters[field].lower()})
    return events


def _detail_value(event, key):
    if not isinstance(event.data, dict):
        return ""
    value = event.data.get(key)
    return value if type(value) in (str, int) else ""


def _display_row(event):
    action = next((value for key in ("operation", "provider", "method")
                   if (value := _detail_value(event, key))), "")
    status = _detail_value(event, "status")
    return {
        "event": event,
        "event_label": _EVENT_LABELS.get(event.kind, event.kind),
        "action": action,
        "action_label": _ACTION_LABELS.get(action, action),
        "status": status,
        "status_label": _STATUS_LABELS.get(status, status),
    }


def _csv_value(value):
    value = str(value)
    if value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


class _CsvBuffer:
    def write(self, value):
        return value


def _csv_rows(events):
    writer = csv.writer(_CsvBuffer(), quoting=csv.QUOTE_ALL)
    yield writer.writerow(_COLUMNS)
    for event in events.iterator(chunk_size=1000):
        yield writer.writerow([
            _csv_value(value) for value in (
                event.created_at.isoformat(), event.realm, event.kind, event.event_id.hex, event.actor_id,
                event.target_id, *(_detail_value(event, key) for key in _COLUMNS[6:]),
            )
        ])


@console_access("auditor")
@require_GET
def audit_index(request):
    filters = AuditFilters(request.GET)
    form_valid = filters.is_valid()
    filter_values = {}
    page = None
    if form_valid:
        events = _filtered_events(request.console_realm, filters.cleaned_data)
        page = Paginator(events, 50).get_page(request.GET.get("page"))
        filter_values = {key: value for key, value in filters.cleaned_data.items() if value}
    return render(request, "control/audit_index.html", {
        "filters": filters,
        "filter_values": {key: str(value) for key, value in filter_values.items()},
        "filter_query": urlencode(filter_values),
        "page": page,
        "rows": [_display_row(event) for event in page] if page is not None else [],
    }, status=200 if form_valid else 400)


@console_access("auditor", recent=True)
@require_POST
def audit_export(request):
    filters = AuditFilters(request.POST)
    if not filters.is_valid():
        return HttpResponse("筛选条件无效。", status=400, content_type="text/plain; charset=utf-8")
    events = _filtered_events(request.console_realm, filters.cleaned_data).filter(created_at__lt=timezone.now())
    try:
        get_audit_logger().log_admin_event(
            "audit_export", "success", realm=request.console_realm, username=request.user.get_username(),
            require_persistence=True,
        )
    except AuditPersistenceError:
        return HttpResponse("无法记录导出审计，请稍后重试。", status=503, content_type="text/plain; charset=utf-8")

    response = StreamingHttpResponse(_csv_rows(events), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="audit-events.csv"'
    return response
