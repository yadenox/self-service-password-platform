from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone as utc
from functools import partial
from hashlib import sha256
from types import SimpleNamespace

from django.conf import settings
from django.utils import timezone
from ldap3 import DEREF_NEVER, SUBTREE
from redis.exceptions import LockNotOwnedError

from apps.control.notice_delivery_models import DeliveryMode, NoticeRun
from apps.password_manager.notifications import (
    Recipient, deliver_expiry_reminder, directory_recipients,
)
from apps.password_manager.office_notifications import notice_channel_labels, office_channels
from utils.config import get_config
from utils.config.managed_notifications import expiry_policy
from utils.config.mock import mock_enabled
from utils.config.realms import use_realm
from utils.ldap.adapter import LDAPAdapter
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.factory import LDAPFactory


PAGED_RESULTS_OID = '1.2.840.113556.1.4.319'
DEDUPLICATION_TTL = 48 * 60 * 60
TASK_LOCK_TTL = 300
MAX_PARALLEL_DELIVERIES = 5
EXPECTED_SKIPS = {
    LDAPErrorCode.ACCOUNT_NOT_FOUND, LDAPErrorCode.ACCOUNT_DISABLED, LDAPErrorCode.ACCOUNT_EXPIRED,
    LDAPErrorCode.INVALID_PARAMETER, LDAPErrorCode.INSUFFICIENT_PERMISSION,
}


class ReminderScanError(Exception):
    pass


def iter_reminder_accounts(base_dn, *, read_only=True):
    """List candidate usernames in the selected LDAP subtree without dereferencing it."""
    adapter = LDAPFactory.create_adapter(read_only=read_only)
    try:
        scope = LDAPAdapter._dn_key(base_dn)
        directory_scope = LDAPAdapter._dn_key(adapter.base_dn)
    except ValueError:
        raise ReminderScanError('提醒范围或目录范围的 DN 无效。') from None
    if not directory_scope or scope[-len(directory_scope):] != directory_scope:
        raise ReminderScanError('提醒范围必须位于配置的目录查询范围内。')

    with adapter:
        connection = adapter.conn
        connection.auto_referrals = False
        username_attribute = adapter.username_attr
        search_filter = adapter._user_search_filter('*')
        cookie = None
        while True:
            connection.search(
                base_dn,
                search_filter,
                search_scope=SUBTREE,
                dereference_aliases=DEREF_NEVER,
                attributes=[username_attribute, adapter.stable_id_attr],
                paged_size=200,
                paged_criticality=True,
                paged_cookie=cookie,
                controls=adapter.search_controls,
            )
            result = connection.result or {}
            response = connection.response or []
            if result.get('result') != 0 or any(entry['type'] != 'searchResEntry' for entry in response):
                raise ReminderScanError('目录分页查询失败或返回了转介。')

            try:
                cookie = result['controls'][PAGED_RESULTS_OID]['value']['cookie']
            except KeyError:
                raise ReminderScanError('目录分页响应缺少分页控制信息。') from None

            for entry in response:
                dn = entry['dn']
                if LDAPAdapter._dn_key(dn)[-len(scope):] != scope:
                    raise ReminderScanError('目录分页响应超出配置的提醒范围。')
                values = entry['attributes'].get(username_attribute)
                if isinstance(values, (list, tuple)) and len(values) == 1:
                    values = values[0]
                username = values if isinstance(values, str) and values else None
                try:
                    stable_id = adapter._stable_id(SimpleNamespace(entry_raw_attributes=entry.get('raw_attributes') or {}))
                except LDAPException:
                    stable_id = None
                yield username, dn, stable_id

            if not cookie:
                break


@dataclass(frozen=True)
class ReminderCandidate:
    stable_id: str = field(repr=False)
    recipients: tuple[Recipient, ...] = field(repr=False)
    expires_at: datetime
    reminder_day: int
    expired: bool


def _recipients(adapter, identity, email_enabled, office, sms_enabled, *, preview=False):
    recipients = directory_recipients(adapter, identity['username'], email_enabled, office,
                                      identity=identity, preview=preview)
    if sms_enabled:
        from apps.password_manager.expiry_sms import get_expiry_sms_recipient

        address = get_expiry_sms_recipient(adapter, identity)
        if address is not None:
            recipients.append(Recipient(None, sms=address))
    return tuple(recipients)


def read_reminder_candidate(username, dn, stable_id, days, expired_days, email_enabled, office, sms_enabled, *,
                            read_only, preview=False):
    """Read expiry and recipient attributes after rechecking the scanned identity."""
    if not username or not stable_id:
        return None

    with LDAPFactory.create_adapter(read_only=read_only) as adapter:
        identity = adapter.resolve_identity(username)
        if identity['stable_id'] != stable_id or LDAPAdapter._dn_key(identity['dn']) != LDAPAdapter._dn_key(dn):
            return None

        canonical_username = identity['username']
        found, status = adapter.get_account_status(canonical_username)
        if not found or status.get('password_expiry_known') is not True:
            return None
        if status.get('disabled') or status.get('expired'):
            return None

        expires_at = status.get('password_expires_at')
        now = timezone.now()
        if not isinstance(expires_at, datetime) or timezone.is_naive(expires_at):
            return None

        remaining_days = (timezone.localdate(expires_at) - timezone.localdate(now)).days
        expired = expires_at <= now
        day = -remaining_days if expired else remaining_days
        if day not in (expired_days if expired else days) or (not expired and status.get('password_expired')):
            return None

        recipients = _recipients(adapter, identity, email_enabled, office, sms_enabled, preview=preview)
        if recipients:
            return ReminderCandidate(stable_id, recipients, expires_at, day, expired)
    return None


def _settings(realm, *, preview=False):
    config = get_config()
    policy = expiry_policy(config)
    email = getattr(settings, 'PASSWORD_EXPIRY_REMINDERS_ENABLED', False)
    office = office_channels('expiry')
    sms = False
    if config.get('notifications.expiry.sms.enabled', False) is True:
        from apps.password_manager.expiry_sms import sms_expiry_enabled

        sms = sms_expiry_enabled(config)
    enabled = ({'email'} if email else set()) | ({'sms'} if sms else set()) | {channel.provider for channel in office}
    prefix = f'realms.{realm}.' if config.has_realms else ''
    base_field = f'{prefix}notifications.expiry.base_dn'
    base_dn = config.get(base_field, '') if prefix else getattr(settings, 'PASSWORD_EXPIRY_REMINDER_BASE_DN', '')
    if not isinstance(base_dn, str):
        raise ReminderScanError(f'请配置 {base_field}。')
    policy['days'] = tuple(getattr(settings, 'PASSWORD_EXPIRY_REMINDER_DAYS', policy['days']))
    policy['enabled_channels'] = tuple(channel for channel in policy['channel_priority'] if channel in enabled)
    return policy, base_dn.strip(), email or (preview and not enabled), office, sms


def notification_overview(realm):
    with use_realm(realm):
        return _settings(realm)[0]


def preview_expiry(realm):
    return run_expiry(realm)


def resolve_test_recipient(channel, identity):
    if not isinstance(channel, str) or channel not in notice_channel_labels() or not isinstance(identity, dict):
        return None
    if any(not isinstance(identity.get(key), str) or not identity[key] for key in ('realm', 'username', 'stable_id')):
        return None
    from utils.config.realms import current_realm
    from apps.password_manager.expiry_sms import has_expiry_sms_test_template

    if identity['realm'] != current_realm():
        return None
    _, _, email, office, sms = _settings(identity['realm'])
    email = channel == 'email' and (email or getattr(settings, 'PASSWORD_OPERATION_NOTIFICATIONS_ENABLED', False))
    sms = channel == 'sms' and sms and has_expiry_sms_test_template(get_config())
    selected = tuple(item for item in office if item.provider == channel)
    if not selected and channel not in ('email', 'sms'):
        selected = tuple(item for item in office_channels('operation') if item.provider == channel)
    if not (email or sms or selected):
        return None
    with LDAPFactory.create_adapter() as adapter:
        resolved = adapter.resolve_identity(identity['username'])
        if resolved['stable_id'] != identity['stable_id']:
            return None
        recipients = _recipients(adapter, resolved, email, selected, sms)
        if not recipients:
            return None
        return replace(recipients[0], realm=identity['realm'], stable_id=resolved['stable_id'])


@contextmanager
def expiry_task_lock(cache, realm):
    key = cache.make_key('password-expiry-task:' + realm)
    try:
        client = cache._cache.get_client(key, write=True)
        lock = client.lock(key, timeout=TASK_LOCK_TTL)
        acquired = lock.acquire(blocking=False)
    except Exception:
        raise ReminderScanError('无法锁定提醒任务，已停止发送。') from None
    if not acquired:
        yield None
        return
    try:
        yield lock
    finally:
        try:
            lock.release()
        except LockNotOwnedError:
            pass
        except Exception:
            raise ReminderScanError('无法确认提醒任务已释放。') from None


def _refresh_lock(lock):
    try:
        if lock.extend(TASK_LOCK_TTL, replace_ttl=True):
            return
    except Exception:
        pass
    raise ReminderScanError('提醒任务锁已失效，已停止发送。')


def reserve_reminder(cache, realm, candidate, channel, *, delivery_mode=DeliveryMode.LIVE):
    expires_utc = candidate.expires_at.astimezone(utc.utc).isoformat()
    key_data = f'{realm}\n{candidate.stable_id}\n{channel}\n{expires_utc}\n{candidate.reminder_day}'
    if candidate.expired:
        key_data += '\nexpired'
    if delivery_mode == DeliveryMode.SIMULATED:
        key_data += '\nsimulated'
    key = 'password-expiry:' + sha256(key_data.encode('utf-8')).hexdigest()
    try:
        return cache.add(key, True, timeout=DEDUPLICATION_TTL)
    except Exception:
        raise ReminderScanError('无法写入提醒去重缓存，已停止发送。') from None


def _read_candidate(scanned, policy, email, office, sms, *, read_only, preview=False):
    return read_reminder_candidate(
        *scanned, policy['days'], policy['expired_days'], email, office, sms, read_only=read_only, preview=preview,
    )


def _send_one(realm, recipient, candidate):
    try:
        with use_realm(realm):
            now = timezone.now()
            remaining_days = (timezone.localdate(candidate.expires_at) - timezone.localdate(now)).days
            if candidate.reminder_day != (-remaining_days if candidate.expired else remaining_days):
                return 'failed', 'window_closed'
            return deliver_expiry_reminder(recipient, candidate.expires_at, expired=candidate.expired)
    except Exception:
        return 'unknown', 'ambiguous'


def _record_result(result, counts, channel_counts, record):
    from apps.control.notice_delivery import finish_delivery

    outcome, code = result
    outcome = finish_delivery(record, outcome, code=code)
    counter = 'sent' if outcome in ('accepted', 'delivered') else outcome
    counts[counter] += 1
    channel_counts[counter] += 1
    return outcome


def _claim(cache, realm, lock, run, candidate, recipient, mode):
    from apps.control.notice_delivery import reserve_delivery

    _refresh_lock(lock)
    # With the management database, persist the claim before any transport can run.
    # A failed DB write must leave the reminder eligible on the next scan.
    if not getattr(settings, 'CONTROL_ENABLED', False) and not reserve_reminder(
        cache, realm, candidate, recipient.channel, delivery_mode=recipient.delivery_mode,
    ):
        return None
    return reserve_delivery(
        realm=realm, stable_id=candidate.stable_id, channel=recipient.channel, recipient=recipient.delivery_recipient,
        expires_at=candidate.expires_at, reminder_day=candidate.reminder_day, expired=candidate.expired,
        mode=mode, run=run, delivery_mode=recipient.delivery_mode, include_failed_priority=True,
    )


def _send_candidate(realm, policy, candidate, recipients, counts, channels, cache, lock, run, workers):
    priority = policy['strategy'] == 'priority'
    if priority and not getattr(settings, 'CONTROL_ENABLED', False):
        _refresh_lock(lock)
        if not reserve_reminder(cache, realm, candidate, '_priority', delivery_mode=recipients[0].delivery_mode):
            counts['duplicates'] += 1
            channels[recipients[0].channel]['duplicates'] += 1
            return
    pending = []
    try:
        for recipient in recipients:
            channel = channels[recipient.channel]
            record = _claim(cache, realm, lock, run, candidate, recipient, policy['strategy'])
            if record is None or record.outcome == 'failed':
                counts['duplicates'] += 1
                channel['duplicates'] += 1
                if priority and record is None:
                    break
                continue
            channel['selected'] += 1
            if priority:
                outcome = _record_result(_send_one(realm, recipient, candidate), counts, channel, record)
                if outcome != 'failed':
                    break
            else:
                pending.append((workers.submit(_send_one, realm, recipient, candidate), channel, record))
    finally:
        for future, channel, record in pending:
            _record_result(future.result(), counts, channel, record)


def _priority_groups(recipients, strategy):
    if strategy != 'priority':
        return (recipients,)
    groups = {}
    for recipient in recipients:
        groups.setdefault(recipient.delivery_mode, []).append(recipient)
    return groups.values()


def _process(realm, policy, base_dn, email, office, sms, cache, lock, run):
    totals = ('scanned', 'eligible', 'sent', 'skipped', 'duplicates', 'failed', 'unknown')
    channel_fields = ('candidates', 'selected', 'sent', 'failed', 'unknown', 'duplicates')
    counts = Counter(dict.fromkeys(totals, 0))
    channels = {name: Counter(dict.fromkeys(channel_fields, 0)) for name in policy['channel_priority']}
    seen = set()
    order = {channel: position for position, channel in enumerate(policy['channel_priority'])}
    read_only = cache is None and not sms
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_DELIVERIES) as workers:
        for scanned in iter_reminder_accounts(base_dn, read_only=read_only):
            counts['scanned'] += 1
            if lock is not None:
                _refresh_lock(lock)
            try:
                candidate = _read_candidate(scanned, policy, email, office, sms, read_only=read_only, preview=cache is None)
            except LDAPException as error:
                counts['skipped' if error.code in EXPECTED_SKIPS else 'failed'] += 1
                continue
            except Exception:
                counts['failed'] += 1
                continue
            if candidate is None:
                counts['skipped'] += 1
                continue
            if candidate.stable_id in seen:
                counts['duplicates'] += 1
                continue
            seen.add(candidate.stable_id)
            counts['eligible'] += 1
            recipients = sorted(candidate.recipients, key=lambda recipient: order[recipient.channel])
            for recipient in recipients:
                channels[recipient.channel]['candidates'] += 1
            for group in _priority_groups(recipients, policy['strategy']):
                if cache is None:
                    selected = group[:1] if policy['strategy'] == 'priority' else group
                    for recipient in selected:
                        channels[recipient.channel]['selected'] += 1
                else:
                    _send_candidate(realm, policy, candidate, group, counts, channels, cache, lock, run, workers)
    return {**counts, 'channels': channels}


def run_expiry(realm, *, cache=None):
    with use_realm(realm):
        policy, base_dn, email, office, sms = _settings(realm, preview=cache is None)
        if cache is not None and not policy['enabled_channels']:
            raise ReminderScanError('密码到期提醒尚未启用。')
        if not base_dn:
            prefix = f'realms.{realm}.' if get_config().has_realms else ''
            raise ReminderScanError(f'请配置 {prefix}notifications.expiry.base_dn。')
        if cache is None:
            return _process(realm, policy, base_dn, email, office, sms, None, None, None)

        from apps.control.notice_delivery import finish_run, start_run

        with expiry_task_lock(cache, realm) as lock:
            if lock is None:
                return {'busy': True}
            delivery_mode = DeliveryMode.LIVE
            if sms and mock_enabled():
                delivery_mode = NoticeRun.MIXED if email or office else DeliveryMode.SIMULATED
            run = start_run(realm, delivery_mode=delivery_mode)
            stats = None
            try:
                stats = _process(realm, policy, base_dn, email, office, sms, cache, lock, run)
            finally:
                finish_run(run, failed=stats is None or bool(stats['failed'] or stats['unknown']),
                           skipped=0 if stats is None else stats['skipped'])
        return stats


def prepare_expiry_retry(record):
    from apps.control.notice_delivery import RetryCandidate, matches_identity

    with use_realm(record.realm):
        policy, base_dn, email, office, sms = _settings(record.realm)
        if (not base_dn or record.channel not in policy['enabled_channels']
                or record.priority != (policy['strategy'] == 'priority')):
            return None
        office = tuple(channel for channel in office if channel.provider == record.channel)
        for scanned in iter_reminder_accounts(base_dn, read_only=False):
            if not matches_identity(record, scanned[2]):
                continue
            candidate = _read_candidate(
                scanned, policy, email and record.channel == 'email', office, sms and record.channel == 'sms',
                read_only=False,
            )
            if (candidate is None or candidate.reminder_day != record.reminder_day
                    or candidate.expires_at != record.expires_at or candidate.expired != record.expired):
                return None
            recipient = candidate.recipients[0]
            return RetryCandidate(
                stable_id=candidate.stable_id, expires_at=candidate.expires_at, expired=candidate.expired,
                recipient=recipient.delivery_recipient, send=partial(_send_one, record.realm, recipient, candidate),
                delivery_mode=recipient.delivery_mode,
            )
    return None
