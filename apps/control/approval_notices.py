"""Send opt-in approval reminders to verified individual reviewers."""

import logging
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import BoundedSemaphore
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.db import close_old_connections, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from apps.control.approval_models import ApprovalRequest
from utils.config.approval_notices import validate_approval_notices
from utils.config import get_config
from utils.config.managed_notifications import notification_text
from utils.config.realms import use_realm
from utils.ldap.factory import LDAPFactory


logger = logging.getLogger(__name__)
_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix='approval-notices')
_work_slots = BoundedSemaphore(4)


def _role_active(realm, stable_id):
    from apps.control.directory_role_models import DirectoryConsolePrincipal
    from apps.control.models import ControlIdentity
    from apps.control.permissions import approver_identity, roles_for

    for model in (DirectoryConsolePrincipal, ControlIdentity):
        binding = model.objects.select_related('user').filter(realm=realm, stable_id=stable_id).first()
        if binding is not None and (
            'approver' in roles_for(binding.user)[1].get(realm, ())
            and approver_identity(binding.user, realm) == stable_id
        ):
            return True
    return False


def _personal_recipients(realm, username, excluded_id, channels):
    with LDAPFactory.create_adapter() as directory:
        identity = directory.resolve_active_identity(username)
        stable_id = identity['stable_id']
        if (identity['username'].casefold() != username.casefold() or not stable_id
                or stable_id == excluded_id or not _role_active(realm, stable_id)):
            return []

        recipients = []
        for channel in channels:
            try:
                recipient = directory.get_unique_recovery_contact(
                    identity['username'], channel.recipient_attribute, channel.approval_recipient_forms,
                )
            except Exception:
                logger.warning('审批通知无法核对个人收件人，channel=%s', channel.provider)
                continue
            if recipient:
                recipients.append((channel, recipient))
        return recipients


def _review_url(approval_id):
    origin = getattr(settings, 'PUBLIC_ORIGIN', '')
    if not isinstance(origin, str) or not origin.startswith('https://'):
        return None
    try:
        url = urlsplit(origin)
    except ValueError:
        return None
    if (not url.hostname or url.username is not None or url.password is not None or url.path not in ('', '/')
            or url.query or url.fragment or any(char in origin for char in '<>|&')
            or not url_has_allowed_host_and_scheme(origin, {url.netloc}, require_https=True)):
        return None
    path = reverse('console_approvals')
    return f'{origin.rstrip("/")}{path}?{urlencode({"request": str(approval_id)})}'


def send_approval_notice(realm, approval_id):
    """Run after commit and disclose only a generic prompt and the review URL."""
    from apps.password_manager.approvals import approval_required

    with use_realm(realm):
        if not getattr(settings, 'CONSOLE_MFA_REQUIRED', True):
            return
        reviewers, channels = validate_approval_notices(get_config(), realm)
        if not reviewers or not channels:
            return
        approval_url = _review_url(approval_id)
        if approval_url is None:
            return
        active = ApprovalRequest.objects.filter(
            realm=realm, id=approval_id, status=ApprovalRequest.Status.PENDING,
        )
        approval = active.filter(expires_at__gt=timezone.now()).only('stable_id', 'operation').first()
        if approval is None or not approval_required(approval.operation):
            return
        message = notification_text('有一条请求等待审批。', 'A request is waiting for review.')
        label = notification_text('打开审批请求', 'Open approval request')
        for username in reviewers:
            try:
                recipients = _personal_recipients(realm, username, approval.stable_id, channels)
            except Exception:
                logger.warning('审批通知无法核对审批员的目录身份或角色')
                continue
            for channel, recipient in recipients:
                if not active.filter(expires_at__gt=timezone.now()).exists():
                    return
                try:
                    outcome, _ = channel.adapter(channel.credentials).deliver_approval(
                        recipient, message, label, approval_url,
                    )
                    if outcome not in ('accepted', 'delivered'):
                        logger.warning('审批通知未确认送达，channel=%s', channel.provider)
                except Exception:
                    logger.warning('审批通知发送失败，channel=%s', channel.provider)


def _deliver(realm, approval_id):
    try:
        close_old_connections()
        send_approval_notice(realm, approval_id)
    except Exception:
        logger.warning('审批通知暂不可用')
    finally:
        close_old_connections()


def _enqueue(realm, approval_id):
    if not _work_slots.acquire(blocking=False):
        logger.warning('审批通知繁忙，审批请求仍可在控制台处理')
        return
    try:
        future = _workers.submit(_deliver, realm, approval_id)
    except Exception:
        _work_slots.release()
        raise
    future.add_done_callback(lambda _: _work_slots.release())


def notify_new_approval(realm, approval_id):
    """Leave the approval transaction and response independent of delivery."""
    try:
        config = get_config()
        prefix = f'realms.{realm}.' if config.has_realms else ''
        if (getattr(settings, 'CONSOLE_MFA_REQUIRED', True)
                and config.get(f'{prefix}notifications.approvals.channels', [])):
            transaction.on_commit(partial(_enqueue, realm, approval_id), robust=True)
    except Exception:
        logger.warning('暂时无法登记审批通知')
