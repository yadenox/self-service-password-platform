import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from apps.control.notice_delivery_models import DeliveryMode, NoticeDelivery, NoticeRun
from apps.password_manager.office_notifications import notice_channel_labels
from utils.audit_logger import get_audit_logger
from utils.config.realms import realm_names, use_realm


logger = logging.getLogger(__name__)
Outcome = NoticeDelivery.Outcome
KINDS = frozenset({'expiry', 'operation', 'test'})
FINAL_OUTCOMES = frozenset({Outcome.ACCEPTED, Outcome.DELIVERED, Outcome.FAILED, Outcome.UNKNOWN})
ACTIVE_DELIVERY_MODES = (DeliveryMode.LIVE, DeliveryMode.SIMULATED)
RESULT_CODES = frozenset({
    'configuration', 'rejected', 'not_accepted', 'transport', 'invalid_response', 'ambiguous', 'window_closed',
})


@dataclass(frozen=True, repr=False)
class RetryCandidate:
    stable_id: str
    expires_at: datetime
    recipient: str | tuple[str, ...]
    send: Callable[[], str | tuple[str, str]]
    expired: bool = False
    delivery_mode: str = DeliveryMode.LIVE


@sensitive_variables('value', 'payload')
def _digest(purpose, realm, value):
    payload = json.dumps([realm, value], ensure_ascii=True, separators=(',', ':'))
    return salted_hmac(f'sspp.notice.{purpose}.v1', payload, algorithm='sha256').hexdigest()


@sensitive_variables('recipient')
def _recipient_digest(realm, channel, recipient):
    if isinstance(recipient, str):
        recipient = (recipient,)
    if (not isinstance(recipient, tuple) or not recipient
            or any(not isinstance(part, str) or not part for part in recipient)):
        raise ValueError('Recipient identity is invalid.')
    return _digest('recipient', realm, [channel, *recipient])


@sensitive_variables('stable_id')
def matches_identity(record, stable_id):
    return bool(stable_id and constant_time_compare(record.subject_digest, _digest('subject', record.realm, stable_id)))


def _active_window(expires_at, reminder_day, expired, now):
    if not isinstance(expires_at, datetime) or timezone.is_naive(expires_at):
        return False
    if expired != (expires_at <= now):
        return False
    days_remaining = (timezone.localdate(expires_at) - timezone.localdate(now)).days
    return reminder_day == (-days_remaining if expired else days_remaining)


def _window_blockers(realm, subject_digest, expires_at, reminder_day, expired, channel, delivery_mode):
    modes = (delivery_mode, DeliveryMode.UNKNOWN) if delivery_mode == DeliveryMode.LIVE else (delivery_mode,)
    return NoticeDelivery.objects.filter(
        realm=realm, subject_digest=subject_digest, expires_at=expires_at, reminder_day=reminder_day,
        expired=expired, kind='expiry', delivery_mode__in=modes,
    ).exclude(Q(outcome=Outcome.FAILED) | Q(channel=channel))


@sensitive_variables('stable_id', 'recipient')
def reserve_delivery(*, realm, stable_id='', channel, recipient, kind='expiry', expires_at=None,
                     reminder_day=None, expired=False, mode='all', run=None, delivery_mode=DeliveryMode.LIVE,
                     include_failed_priority=False):
    """Claim a notification before dispatch, optionally exposing a failed priority claim."""
    purpose = kind if kind in ('expiry', 'operation') else None
    if (realm not in realm_names() or kind not in KINDS or not isinstance(channel, str)
            or channel not in notice_channel_labels(purpose)):
        raise ValueError('Invalid notice realm, kind or channel.')
    if (not isinstance(stable_id, str) or type(expired) is not bool or mode not in ('all', 'priority')
            or delivery_mode not in ACTIVE_DELIVERY_MODES):
        raise ValueError('Invalid notice identity or expiry state.')
    priority = mode == 'priority'
    now = timezone.now()
    if kind == 'expiry':
        if not stable_id or type(reminder_day) is not int or not 0 <= reminder_day <= 365:
            raise ValueError('Invalid notice reminder window.')
        if not _active_window(expires_at, reminder_day, expired, now):
            return None
    elif expires_at is not None or reminder_day is not None or expired or priority:
        raise ValueError('Only expiry notices have a reminder window.')

    if run is not None and (run.realm != realm or run.kind != kind or run.finished_at is not None
                            or run.delivery_mode not in (delivery_mode, NoticeRun.MIXED)):
        raise ValueError('Notice run does not match this delivery.')
    key = dict(
        realm=realm, kind=kind, channel=channel, expires_at=expires_at, reminder_day=reminder_day, expired=expired,
        subject_digest=_digest('subject', realm, stable_id) if stable_id else '',
    )
    fields = dict(recipient_digest=_recipient_digest(realm, channel, recipient), run=run, last_attempt_at=now,
                  priority=priority)
    if not getattr(settings, 'CONTROL_ENABLED', False):
        return NoticeDelivery(**key, **fields, delivery_mode=delivery_mode)

    blockers = _window_blockers(realm, key['subject_digest'], expires_at, reminder_day, expired, channel, delivery_mode)

    # Persist the claim before contacting a remote transport, including on process failure.
    try:
        with transaction.atomic(durable=kind == 'expiry'):
            if kind == 'expiry':
                if (delivery_mode == DeliveryMode.LIVE
                        and NoticeDelivery.objects.filter(**key, delivery_mode=DeliveryMode.UNKNOWN).exists()):
                    return None
                if priority and blockers.exists():
                    return None
                record, created = NoticeDelivery.objects.get_or_create(**key, delivery_mode=delivery_mode, defaults=fields)
                if created or include_failed_priority and priority and record.outcome == Outcome.FAILED:
                    return record
                return None
            return NoticeDelivery.objects.create(**key, **fields, delivery_mode=delivery_mode)
    except IntegrityError:
        if priority and blockers.exists():
            return None
        raise


@sensitive_variables('outcome', 'code')
def finish_delivery(record, outcome, *, code=''):
    """Record the result of this attempt. An absent or unrecognized result is uncertain."""
    if not isinstance(outcome, str) or outcome not in FINAL_OUTCOMES:
        outcome = Outcome.UNKNOWN
    code = code if isinstance(code, str) and code in RESULT_CODES else ''
    if not record._state.adding:
        NoticeDelivery.objects.filter(
            pk=record.pk, realm=record.realm, attempts=record.attempts, outcome=Outcome.PENDING,
        ).update(outcome=outcome, code=code, updated_at=timezone.now())
    return outcome


def start_run(realm, *, kind='expiry', delivery_mode=DeliveryMode.LIVE):
    if (realm not in realm_names() or kind not in KINDS
            or delivery_mode not in (*ACTIVE_DELIVERY_MODES, NoticeRun.MIXED)):
        raise ValueError('Invalid notice run realm or kind.')
    if getattr(settings, 'CONTROL_ENABLED', False):
        return NoticeRun.objects.create(realm=realm, kind=kind, delivery_mode=delivery_mode)
    return None


def finish_run(run, *, failed=False, skipped=0):
    if run is None:
        return
    with transaction.atomic():
        totals = dict(NoticeDelivery.objects.filter(run=run, realm=run.realm).order_by().values_list('outcome')
                      .annotate(total=Count('pk')))
        NoticeRun.objects.filter(pk=run.pk, realm=run.realm, finished_at__isnull=True).update(
            finished_at=timezone.now(), failed=failed,
            accepted_count=totals.get(Outcome.ACCEPTED, 0), delivered_count=totals.get(Outcome.DELIVERED, 0),
            failed_count=totals.get(Outcome.FAILED, 0), skipped_count=skipped,
            unknown_count=totals.get(Outcome.UNKNOWN, 0) + totals.get(Outcome.PENDING, 0),
        )


@sensitive_variables('candidate', 'result', 'code')
def retry_delivery(realm, record_id, *, prepare):
    """Retry only a confirmed non-acceptance after verifying the current directory state."""
    if not getattr(settings, 'CONTROL_ENABLED', False) or realm not in realm_names():
        return None
    eligible = NoticeDelivery.objects.filter(
        realm=realm, pk=record_id, kind='expiry', outcome=Outcome.FAILED, delivery_mode__in=ACTIVE_DELIVERY_MODES,
    )
    record = eligible.filter(Q(run__isnull=True) | Q(run__finished_at__isnull=False)).first()
    if record is None or not _active_window(record.expires_at, record.reminder_day, record.expired, timezone.now()):
        return None
    blockers = _window_blockers(realm, record.subject_digest, record.expires_at, record.reminder_day, record.expired,
                                record.channel, record.delivery_mode)
    if record.priority and blockers.exists():
        return None

    with use_realm(realm):
        candidate = prepare(record)
        if (candidate is None or candidate.expires_at != record.expires_at or candidate.expired != record.expired
                or candidate.delivery_mode != record.delivery_mode
                or not matches_identity(record, candidate.stable_id)
                or not constant_time_compare(record.recipient_digest,
                                             _recipient_digest(realm, record.channel, candidate.recipient))):
            return None

        now = timezone.now()
        if not _active_window(record.expires_at, record.reminder_day, record.expired, now):
            return None
        try:
            with transaction.atomic(durable=True):
                if record.priority and blockers.exists():
                    return None
                claimed = eligible.filter(attempts=record.attempts).update(
                    outcome=Outcome.PENDING, code='', attempts=F('attempts') + 1, last_attempt_at=now, updated_at=now,
                )
                if claimed:
                    get_audit_logger().log_admin_event(
                        'notice_retry', 'success', realm=realm, object_id=str(record.pk), require_persistence=True,
                    )
        except IntegrityError:
            if record.priority and blockers.exists():
                return None
            raise
        if not claimed:
            return None
        record.attempts += 1
        if not _active_window(record.expires_at, record.reminder_day, record.expired, timezone.now()):
            return finish_delivery(record, Outcome.FAILED, code='window_closed')

        try:
            result = candidate.send()
        except Exception:
            logger.warning('通知补发结果未知。')
            return finish_delivery(record, Outcome.UNKNOWN, code='transport')
        outcome, code = result if isinstance(result, tuple) and len(result) == 2 else (result, '')
        return finish_delivery(record, outcome, code=code)
