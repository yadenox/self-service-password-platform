from datetime import timedelta
from uuid import UUID

from django.utils.translation import gettext
from django.apps import apps
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.password_manager.directory_policy import OPERATION_UNSUPPORTED, UNSUPPORTED_MESSAGE, operation_supported
from apps.password_manager.identity_scope import authorization_in_directory_scope
from apps.password_manager.response_handler import ResponseBuilder, SessionManager
from utils.audit_logger import get_audit_logger
from utils.config.realms import current_realm
from utils.logger_factory import get_logger


logger = get_logger(__name__)
audit_logger = get_audit_logger()
_OPERATIONS = ('reset', 'unlock')


class ApprovalUnavailable(RuntimeError):
    """审批存储或事务不可用。"""


def approval_realm_enabled():
    realm = current_realm()
    allowed = getattr(settings, 'APPROVAL_REALMS', None)
    return allowed is None or realm in allowed


def approval_required(operation):
    return (
        getattr(settings, 'APPROVALS_ENABLED', False)
        and operation in _OPERATIONS
        and operation in getattr(settings, 'APPROVAL_OPERATIONS', _OPERATIONS)
        and approval_realm_enabled()
        and operation_supported(operation)
    )


def _approval_model():
    if not getattr(settings, 'CONTROL_ENABLED', False):
        raise ApprovalUnavailable
    try:
        return apps.get_model('control', 'ApprovalRequest')
    except LookupError:
        raise ApprovalUnavailable from None


def _scope(realm, stable_id, operation):
    if not realm or realm != current_realm() or not stable_id or not approval_required(operation):
        raise PermissionDenied
    return _approval_model().objects.filter(realm=realm, stable_id=stable_id, operation=operation)


def _approval_uuid(value):
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _record_approval(operation, status, *, username, stable_id, realm, reviewer=''):
    try:
        audit_logger.log_approval_event(
            operation, status, username=username, stable_id=stable_id, realm=realm, reviewer=reviewer,
        )
    except Exception:
        logger.warning('无法记录审批审计，operation=%s', operation)


def list_approvals(realm):
    """返回当前目录域的审批记录，供已验证审批员的控制台使用。"""
    if not realm or realm != current_realm():
        raise PermissionDenied
    return _approval_model().objects.filter(realm=realm).select_related('reviewer')


def decide_approval(approval_id, decision, *, realm, reviewer, reviewer_stable_id):
    """复核当前角色和本人身份后更新仍有效的审批。"""
    model = _approval_model()
    from apps.control.permissions import approver_identity, roles_for

    if not realm or realm != current_realm() or 'approver' not in roles_for(reviewer)[1].get(realm, ()):
        raise PermissionDenied
    if not reviewer_stable_id or reviewer_stable_id != approver_identity(reviewer, realm):
        raise PermissionDenied

    status = model.Status
    transition = {
        'approve': ((status.PENDING,), status.APPROVED),
        'deny': ((status.PENDING,), status.DENIED),
        'revoke': ((status.PENDING, status.APPROVED), status.REVOKED),
    }.get(decision)
    approval_id = _approval_uuid(approval_id)
    if transition is None or approval_id is None:
        return False
    matching = model.objects.filter(id=approval_id, realm=realm).exclude(stable_id=reviewer_stable_id)
    approval = matching.first()
    if approval is None or (decision == 'approve' and not approval_required(approval.operation)):
        return False
    previous, updated = transition
    now = timezone.now()
    if not matching.filter(status__in=previous, expires_at__gt=now).update(
        status=updated, reviewer=reviewer, decided_at=now,
    ):
        return False

    _record_approval(
        approval.operation, updated, username=approval.requester, stable_id=approval.stable_id,
        realm=realm, reviewer=reviewer.get_username(),
    )
    return True


def _approved_rows(approval_id, *, realm, stable_id, operation, now):
    scoped = _scope(realm, stable_id, operation)
    return scoped.filter(id=_approval_uuid(approval_id), status='approved', expires_at__gt=now)


def approval_ready(approval_id, *, realm, stable_id, operation):
    try:
        return _approved_rows(
            approval_id, realm=realm, stable_id=stable_id, operation=operation, now=timezone.now(),
        ).exists()
    except DatabaseError:
        raise ApprovalUnavailable from None


def consume_approval(approval_id, *, realm, stable_id, operation, username):
    try:
        with transaction.atomic(durable=True):
            now = timezone.now()
            consumed = _approved_rows(
                approval_id, realm=realm, stable_id=stable_id, operation=operation, now=now,
            ).update(status='consumed', consumed_at=now)
    except (DatabaseError, RuntimeError):
        raise ApprovalUnavailable from None
    if consumed:
        _record_approval(operation, 'consumed', username=username, stable_id=stable_id, realm=realm)
    return bool(consumed)


def _request_approval(realm, stable_id, operation, username):
    model = _approval_model()
    scoped = _scope(realm, stable_id, operation)
    now = timezone.now()
    active = (model.Status.PENDING, model.Status.APPROVED)
    with transaction.atomic():
        scoped.filter(status__in=active, expires_at__lte=now).update(status=model.Status.EXPIRED)
        approval, created = model.objects.get_or_create(
            realm=realm, stable_id=stable_id, operation=operation, status__in=active,
            defaults={
                'requester': username,
                'expires_at': now + timedelta(seconds=getattr(settings, 'APPROVAL_TTL_SECONDS', 900)),
            },
        )
    if created:
        _record_approval(operation, 'requested', username=username, stable_id=stable_id, realm=realm)
        from apps.control.approval_notices import notify_new_approval

        notify_new_approval(realm, approval.id)
    return approval


def _receipt(approval):
    if approval is None:
        return None
    return {
        'id': str(approval.id),
        'status': approval.current_status,
        'operation': approval.operation,
        'expires_at': approval.expires_at.isoformat(),
    }


@never_cache
@require_http_methods(['GET', 'POST'])
def api_approvals(request):
    params = request.POST if request.method == 'POST' else request.GET
    operation = params.get('operation', '')
    if operation not in _OPERATIONS:
        return ResponseBuilder.json_error(gettext('请选择重置密码或解锁账号。'), 'INVALID_PARAMS')

    grant = SessionManager.get_authorization(request)
    realm = current_realm()
    if not grant or grant.get('realm') != realm or not grant.get('stable_id'):
        return ResponseBuilder.json_error(gettext('请重新验证身份。'), 'AUTH_EXPIRED')
    if not SessionManager.can_operate(grant, operation):
        return ResponseBuilder.json_error(gettext('请重新验证身份，再申请此操作的审批。'), 'UNAUTHORIZED')
    if not operation_supported(operation):
        return ResponseBuilder.json_error(UNSUPPORTED_MESSAGE, OPERATION_UNSUPPORTED)
    if not approval_required(operation):
        return ResponseBuilder.json_error(gettext('此操作无需审批。'), 'APPROVAL_NOT_REQUIRED')

    stable_id = grant['stable_id']
    username = grant['username']
    if request.method == 'POST':
        if set(params) - {'username', 'code', 'operation', 'csrfmiddlewaretoken'}:
            return ResponseBuilder.json_error(gettext('申请未提交，请刷新页面后重试。'), 'INVALID_PARAMS')
        if not SessionManager.verify_auth_code(request, params.get('username', ''), params.get('code', '')):
            return ResponseBuilder.json_error(gettext('请重新验证身份。'), 'AUTH_EXPIRED')
    if not authorization_in_directory_scope(username, stable_id):
        return ResponseBuilder.json_error(gettext('请重新验证身份。'), 'AUTH_EXPIRED')
    try:
        if request.method == 'POST':
            approval = _request_approval(realm, stable_id, operation, username)
        else:
            approval = _scope(realm, stable_id, operation).first()
    except (ApprovalUnavailable, DatabaseError):
        logger.warning('审批存储不可用')
        return ResponseBuilder.json_error(gettext('暂时无法查看审批进度，请稍后重试。'), 'APPROVAL_UNAVAILABLE')

    return ResponseBuilder.json_success(gettext('已查询审批状态。'), data={'approval': _receipt(approval)})
