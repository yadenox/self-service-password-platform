import csv
from datetime import UTC, datetime, time

from django import forms
from django.db.models import CharField, Q, TextField, Value
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast, Coalesce, NullIf, Replace
from django.http import HttpResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_GET, require_POST

from apps.control.audit_models import AuditEvent
from apps.control.pagination import paginate
from apps.control.permissions import console_access
from utils.audit_logger import (
    AUDIT_EVENT_TYPES, AUDIT_STATUSES, AuditPersistenceError, get_audit_logger,
)
from utils.config.provider_locale import authentication_label, registered_login


_COLUMNS = (
    "created_at", "realm", "event", "event_id", "actor_id", "target_id", "reviewer_id",
    "operation", "status", "reason", "provider", "method", "exception_type", "count",
)
_DIGEST_PATTERN = r"\A[0-9A-Fa-f]{64}\Z"
_ACTION_KEYS = ("operation", "provider", "method")
_EVENT_LABELS = {
    "account_unlock": gettext_lazy("解锁账号"),
    "account_unlock_rate_limit": gettext_lazy("触发解锁限流"),
    "admin": gettext_lazy("控制台管理"),
    "approval": gettext_lazy("操作审批"),
    "auth_failure": gettext_lazy("身份验证失败"),
    "csrf_attack": gettext_lazy("拦截跨站请求"),
    "exception": gettext_lazy("系统异常"),
    "ldap_operation": gettext_lazy("目录操作"),
    "ldap_user_not_found": gettext_lazy("未找到目录账号"),
    "mfa": gettext_lazy("多因素验证"),
    "oauth_failure": gettext_lazy("OAuth 登录失败"),
    "oauth_success": gettext_lazy("OAuth 登录成功"),
    "password_change_attempt": gettext_lazy("尝试修改密码"),
    "password_change_rate_limit": gettext_lazy("触发改密限流"),
    "password_reset": gettext_lazy("重置密码"),
    "password_reset_rate_limit": gettext_lazy("触发重置限流"),
    "rate_limit_hit": gettext_lazy("触发限流"),
    "security_event": gettext_lazy("安全事件"),
    "session_hijack": gettext_lazy("检测到会话异常"),
    "sms_mobile_resolve_failed": gettext_lazy("未取得短信接收号码"),
    "sms_send_failed": gettext_lazy("短信发送失败"),
    "sms_send_success": gettext_lazy("短信发送成功"),
    "sms_verify_failed": gettext_lazy("短信验证失败"),
    "sms_verify_success": gettext_lazy("短信验证成功"),
    "unauthorized_password_reset_attempt": gettext_lazy("拦截未授权密码重置"),
    "unauthorized_unlock_attempt": gettext_lazy("拦截未授权解锁"),
    "validation_error": gettext_lazy("参数校验失败"),
}
_ACTION_LABELS = {
    "approval_purge": gettext_lazy("清理审批记录"),
    "audit_export": gettext_lazy("导出审计记录"),
    "audit_purge": gettext_lazy("清理审计记录"),
    "authenticate": gettext_lazy("验证目录账号"),
    "change_password": gettext_lazy("修改密码"),
    "console_identity_remove": gettext_lazy("解除审批身份绑定"),
    "console_identity_set": gettext_lazy("绑定审批身份"),
    "console_login": gettext_lazy("登录控制台"),
    "console_logout": gettext_lazy("退出控制台"),
    "console_password_change": gettext_lazy("修改控制台登录密码"),
    "console_role_grant": gettext_lazy("授予控制台角色"),
    "console_role_revoke": gettext_lazy("撤回控制台角色"),
    "direct": gettext_lazy("直接验证"),
    "email": gettext_lazy("邮件验证码"),
    "lockout_import": gettext_lazy("导入锁定事件"),
    "lockout_lookup": gettext_lazy("查询锁定原始记录"),
    "lockout_purge": gettext_lazy("清理锁定记录"),
    "mock_code_reveal": gettext_lazy("查看模拟验证码"),
    "notice_purge": gettext_lazy("清理通知记录"),
    "notice_retry": gettext_lazy("申请补发通知"),
    "notice_test": gettext_lazy("发送测试通知"),
    "office_link_revoke": gettext_lazy("撤销办公身份绑定"),
    "account_diagnostics": gettext_lazy("诊断目录账号"),
    "console_mfa_issue_activation": gettext_lazy("签发管理员激活码"),
    "console_mfa_use_activation": gettext_lazy("使用管理员激活码"),
    "console_mfa_enroll": gettext_lazy("绑定管理员动态口令"),
    "console_mfa_verify": gettext_lazy("验证管理员身份"),
    "console_mfa_reverify": gettext_lazy("重新验证管理员身份"),
    "console_mfa_reset": gettext_lazy("重置管理员验证方式"),
    "console_mfa_revoke_sessions": gettext_lazy("撤销管理员会话"),
    "console_mfa_replace_recovery_codes": gettext_lazy("替换管理员恢复码"),
    "console_passkey_register": gettext_lazy("绑定管理员通行密钥"),
    "console_passkey_remove": gettext_lazy("移除管理员通行密钥"),
    "console_passkey_login": gettext_lazy("验证管理员通行密钥"),
    "console_directory_lookup": gettext_lazy("查询目录授权对象"),
    "console_directory_grant": gettext_lazy("授予目录管理员角色"),
    "console_directory_revoke": gettext_lazy("撤回目录管理员角色"),
    "console_directory_activation": gettext_lazy("签发目录管理员激活码"),
    "console_directory_reset": gettext_lazy("重置目录管理员多因素验证"),
    "console_directory_revoke_sessions": gettext_lazy("撤销目录管理员会话"),
    "app_integration_check": gettext_lazy("检测平台应用令牌"),
    "oauth": gettext_lazy("OAuth 验证"),
    "radius": "RADIUS",
    "reset": gettext_lazy("重置密码"),
    "reset_password": gettext_lazy("重置密码"),
    "sms": gettext_lazy("短信验证码"),
    "totp": gettext_lazy("动态口令"),
    "unknown": gettext_lazy("未知操作"),
    "unlock": gettext_lazy("解锁账号"),
    "unlock_account": gettext_lazy("解锁账号"),
    "webhook_purge": gettext_lazy("清理 Webhook 投递记录"),
}
# Stored rows still need their original captions after a plugin is removed.
_HISTORICAL_PROVIDER_LABELS = {
    "ding": gettext_lazy("钉钉"),
    "entra": "Microsoft Entra ID",
    "feishu": gettext_lazy("飞书"),
    "larksuite": "Lark",
    "lineworks": "LINE WORKS",
    "oidc": gettext_lazy("OIDC 登录"),
    "saml": "SAML 2.0",
    "slack": "Slack",
    "wework": gettext_lazy("企业微信"),
}
_STATUS_LABELS = {
    "approved": gettext_lazy("已批准"),
    "consumed": gettext_lazy("已使用"),
    "denied": gettext_lazy("已拒绝"),
    "disabled": gettext_lazy("已停用"),
    "disabling": gettext_lazy("正在停用"),
    "enrolled": gettext_lazy("已启用"),
    "failure": gettext_lazy("失败"),
    "not_locked": gettext_lazy("未锁定"),
    "rejected": gettext_lazy("验证未通过"),
    "requested": gettext_lazy("已提交"),
    "required": gettext_lazy("待验证"),
    "revoked": gettext_lazy("已撤销"),
    "success": gettext_lazy("成功"),
    "unknown": gettext_lazy("结果未知"),
    "verified": gettext_lazy("已验证"),
}


class AuditFilters(forms.Form):
    q = forms.CharField(
        label=gettext_lazy("关键词"), required=False, max_length=120,
        widget=forms.TextInput(attrs={"type": "search", "placeholder": gettext_lazy("搜索事件 ID、操作或结果")}),
    )
    kind = forms.ChoiceField(
        label=gettext_lazy("事件"), required=False,
        choices=[("", gettext_lazy("全部"))] + [(kind, _EVENT_LABELS.get(kind, kind)) for kind in sorted(AUDIT_EVENT_TYPES)],
    )
    status = forms.ChoiceField(
        label=gettext_lazy("结果"), required=False,
        choices=[("", gettext_lazy("全部"))] + [(status, _STATUS_LABELS.get(status, status)) for status in sorted(AUDIT_STATUSES)],
    )
    since = forms.DateField(label=gettext_lazy("起始日期（UTC）"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    until = forms.DateField(label=gettext_lazy("结束日期（UTC）"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    actor_id = forms.RegexField(label=gettext_lazy("账号摘要"), required=False, regex=_DIGEST_PATTERN, max_length=64)
    target_id = forms.RegexField(label=gettext_lazy("目标摘要"), required=False, regex=_DIGEST_PATTERN, max_length=64)

    def clean(self):
        values = super().clean()
        since, until = values.get("since"), values.get("until")
        if since and until and since > until:
            self.add_error("until", gettext("结束日期应晚于或等于起始日期。"))
        return values


def _search_events(events, keyword):
    needle = keyword.casefold()
    displayed_action = Coalesce(*(
        NullIf(KeyTextTransform(key, "data"), Value("", output_field=TextField())) for key in _ACTION_KEYS
    ))
    events = events.alias(
        public_event_id=Replace(Cast("event_id", CharField()), Value("-"), Value("")),
        public_action=displayed_action,
    )
    matches = (Q(kind__icontains=keyword) | Q(public_action__icontains=keyword) | Q(data__status__icontains=keyword)
               | Q(data__reason__icontains=keyword) | Q(actor_id__icontains=keyword) | Q(target_id__icontains=keyword))
    event_id = keyword.replace("-", "")
    if event_id:
        matches |= Q(public_event_id__icontains=event_id)
    for path, labels in (("kind", _EVENT_LABELS), ("public_action", _ACTION_LABELS | _HISTORICAL_PROVIDER_LABELS),
                         ("data__status", _STATUS_LABELS)):
        keys = [key for key, label in labels.items() if needle in str(label).casefold()]
        if keys:
            matches |= Q(**{path + "__in": keys})
    return events.filter(matches)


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
    if filters["q"]:
        events = _search_events(events, filters["q"])
    return events


def _detail_value(event, key):
    if not isinstance(event.data, dict):
        return ""
    value = event.data.get(key)
    return value if type(value) in (str, int) else ""


def _display_row(event):
    source, action = next(((key, value) for key in _ACTION_KEYS
                           if (value := _detail_value(event, key))), ("", ""))
    status = _detail_value(event, "status")
    event_label = _EVENT_LABELS.get(event.kind, event.kind)
    action_label = _ACTION_LABELS.get(action, action)
    login = registered_login(action) if source == "provider" else None
    if source == "provider":
        if login is not None and action != "oidc":
            action_label = authentication_label(action, login.admin_label or login.label)
        else:
            action_label = _HISTORICAL_PROVIDER_LABELS.get(action, action)
    if source == "provider" and (action == "saml" or (login is not None and login.protocol == "saml")):
        if event.kind == "oauth_success":
            event_label = gettext("SAML 登录成功")
        elif event.kind == "oauth_failure":
            event_label = gettext("SAML 登录失败")
    return {
        "event": event,
        "event_label": event_label,
        "action": action,
        "action_label": action_label,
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
        filter_values = {key: value for key, value in filters.cleaned_data.items() if value}
        page = paginate(request, events, query=filter_values)
    return render(request, "control/audit_index.html", {
        "filters": filters,
        "filter_values": {key: str(value) for key, value in filter_values.items()},
        "page": page,
        "rows": [_display_row(event) for event in page] if page is not None else [],
    }, status=200 if form_valid else 400)


@console_access("auditor", recent=True)
@require_POST
def audit_export(request):
    filters = AuditFilters(request.POST)
    if not filters.is_valid():
        return HttpResponse(gettext("筛选条件无效。"), status=400, content_type="text/plain; charset=utf-8")
    events = _filtered_events(request.console_realm, filters.cleaned_data).filter(created_at__lt=timezone.now())
    try:
        get_audit_logger().log_admin_event(
            "audit_export", "success", realm=request.console_realm, username=request.user.get_username(),
            require_persistence=True,
        )
    except AuditPersistenceError:
        return HttpResponse(gettext("无法记录导出审计，请稍后重试。"), status=503, content_type="text/plain; charset=utf-8")

    response = StreamingHttpResponse(_csv_rows(events), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="audit-events.csv"'
    return response
