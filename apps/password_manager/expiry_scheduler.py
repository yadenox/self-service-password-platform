"""Daily, per-realm scheduling for password expiry reminders."""

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from utils.config.config_manager import ConfigurationError


FIELD = "notifications.expiry.schedule"
_DAILY_TTL = 3 * 24 * 60 * 60


@dataclass(frozen=True)
class ExpirySchedule:
    enabled: bool
    at: time
    zone: ZoneInfo
    realms: tuple[str, ...]


def schedule_config(config):
    values = config.get(FIELD, {})
    if not isinstance(values, dict) or values.keys() - {"enabled", "time", "timezone", "realms"}:
        raise ConfigurationError(FIELD, "请填写 enabled、time、timezone 和 realms。")
    enabled = values.get("enabled", False)
    if type(enabled) is not bool:
        raise ConfigurationError(f"{FIELD}.enabled", "此项必须为布尔值。")
    at = values.get("time", "09:00")
    if not isinstance(at, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", at):
        raise ConfigurationError(f"{FIELD}.time", "请用 HH:MM 填写时间。")
    try:
        zone = ZoneInfo(values.get("timezone", "Asia/Shanghai"))
    except (TypeError, ValueError, ZoneInfoNotFoundError) as error:
        raise ConfigurationError(f"{FIELD}.timezone", "请填写可用的 IANA 时区。") from error
    realms = values.get("realms", [])
    if (not isinstance(realms, list) or any(not isinstance(realm, str) for realm in realms)
            or len(set(realms)) != len(realms) or set(realms) - set(config.realm_names())
            or (enabled and not realms)):
        raise ConfigurationError(f"{FIELD}.realms", "请列出不重复的有效目录域，启用时至少选择一个域。")
    if enabled and str(config.get("cache.backend", "memory")).lower() != "redis":
        raise ConfigurationError(f"{FIELD}.enabled", "正式调度需要使用共享 Redis 缓存。")
    return ExpirySchedule(enabled, time.fromisoformat(at), zone, tuple(realms))


def _last_key(realm):
    return f"expiry-schedule:last:{realm}"


def _next(schedule, now):
    today = now.astimezone(schedule.zone).date()
    for offset in range(3):
        local = datetime.combine(today + timedelta(days=offset), schedule.at)
        moment = local.replace(tzinfo=schedule.zone).astimezone(timezone.utc)
        if moment > now and moment.astimezone(schedule.zone).replace(tzinfo=None) == local:
            return moment.isoformat()


def job_status(realm, *, web=False):
    """Build the read-only, non-sensitive status for the selected realm."""
    from apps.password_manager.expiry_runtime import (
        loaded_version, published_version, read_status, shared_cache, version_state,
    )
    from utils.config import get_config

    now = datetime.now(timezone.utc)
    published = published_version()
    schedule = schedule_config(get_config())
    enabled = schedule.enabled and realm in schedule.realms
    last, workers, external = read_status(shared_cache(), realm, _last_key(realm), published=published, now=now)
    version = loaded_version()
    return {
        "enabled": enabled,
        "timezone": schedule.zone.key,
        "time": schedule.at.isoformat(timespec="minutes"),
        "source": last.get("source"),
        "last_run_at": last.get("last_run_at"),
        "last_status": last.get("last_status"),
        "sent": last.get("sent"),
        "next_run_at": _next(schedule, now) if enabled else None,
        "published_version": published,
        "web": {"version": version, "state": version_state(version, published)} if web else None,
        "workers": workers,
        "external": external,
    }


def run_due(schedule, *, cache, send, source, now, external=False, should_stop=None, attempt_clock=None):
    """Claim today's slot before calling the existing sender for each configured realm."""
    from apps.password_manager.expiry_runtime import STATUS_TTL, attempt_key, attempt_record

    local = now.astimezone(schedule.zone)
    if not schedule.enabled or (local.hour, local.minute) != (schedule.at.hour, schedule.at.minute):
        return []

    failures = []
    for realm in schedule.realms:
        if should_stop is not None and should_stop():
            break
        claim = f"expiry-schedule:slot:{realm}:{local.date()}"
        process_key = attempt_key("external" if external else "scheduler", source, realm)
        last_key = _last_key(realm)
        try:
            if not cache.add(claim, True, timeout=_DAILY_TTL):
                continue
            started = now if attempt_clock is None else attempt_clock()
            running = attempt_record(source, started, "running", external=external)
            cache.set_many({last_key: running, process_key: running}, timeout=STATUS_TTL)
        except Exception:
            failures.append(realm)
            continue
        result, sent = "interrupted", None
        try:
            result, sent = send(realm)
        except Exception:
            result, sent = "failed", None
        finally:
            if result == "failed":
                failures.append(realm)
            try:
                completed = attempt_record(source, started, result, sent=sent)
                cache.set_many({last_key: completed, process_key: completed}, timeout=STATUS_TTL)
            except Exception:
                if result != "failed":
                    failures.append(realm)
    return failures
