"""Shared observations from the processes that run expiry reminders."""

import logging
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from django.core.cache import DEFAULT_CACHE_ALIAS, caches
from django.core.cache.backends.redis import RedisCache
from django.db import DatabaseError
from django.utils.dateparse import parse_datetime

from utils.config.managed_runtime import get_managed_runtime_version, managed_config_enabled


SOURCES = ("compose", "systemd", "manual", "cron")
STATUS_TTL = 35 * 24 * 60 * 60
WORKER_FRESHNESS = timedelta(seconds=90)
_TIMER_FRESHNESS = timedelta(minutes=3)
_EXTERNAL_FRESHNESS = timedelta(days=2)
_EXTERNAL_ATTEMPT_FRESHNESS = timedelta(minutes=30)
_WORKER_ID = uuid4().hex
logger = logging.getLogger(__name__)


def shared_cache():
    cache = caches[DEFAULT_CACHE_ALIAS]
    return cache if isinstance(cache, RedisCache) else None


def loaded_version():
    return get_managed_runtime_version() or 0


def published_version():
    if not managed_config_enabled():
        return 0
    from apps.control.config_store import get_published_version

    try:
        return get_published_version()
    except DatabaseError:
        return None


def version_state(version, published):
    if published is None:
        return "unconfirmed"
    if version > published:
        return "mismatch"
    return "current" if version == published else "pending"


def _worker_key(source):
    return f"expiry-runtime:worker:{source}"


def _external_key(source, realm):
    return f"expiry-runtime:external:{source}:{realm}"


def attempt_key(kind, source, realm):
    return f"expiry-runtime:attempt:{kind}:{source}:{realm}"


def _observation(now, **fields):
    return {"version": loaded_version(), "observed_at": now.astimezone(timezone.utc).isoformat(), **fields}


def _write(cache, records):
    try:
        cache.set_many(records, timeout=STATUS_TTL)
    except Exception:
        logger.warning("无法写入到期提醒运行状态。")


def report_worker(cache, source, now):
    _write(cache, {_worker_key(source): _observation(
        now, invocation_id=os.environ.get("INVOCATION_ID"), worker_id=_WORKER_ID,
    )})


def report_external(cache, source, realms, now, *, timer=False, attempt=None):
    observation = _observation(now, timer=timer)
    records = {_external_key(source, realm): observation for realm in realms}
    if attempt is not None:
        for realm in realms:
            records[attempt_key("external", source, realm)] = attempt
    _write(cache, records)


def attempt_record(source, started, status, *, sent=None, external=False):
    record = {"source": source, "version": loaded_version(), "last_run_at": started.astimezone(timezone.utc).isoformat(),
              "last_status": status, "sent": sent}
    if status == "running":
        if external:
            record["external"] = True
        else:
            record["worker_id"] = _WORKER_ID
    return record


def _read(cache, keys):
    if cache is not None:
        try:
            return cache.get_many(keys)
        except Exception:
            pass
    return {}


def parse_timestamp(value):
    if isinstance(value, str):
        try:
            stamp = parse_datetime(value)
        except ValueError:
            return None
        if stamp is not None and stamp.tzinfo is not None:
            return stamp
    return None


def _observed(record, published, now, freshness):
    if not isinstance(record, dict):
        return None
    version = record.get("version")
    stamp = parse_timestamp(record.get("observed_at"))
    if type(version) is not int or version < 0 or stamp is None:
        return None
    state = version_state(version, published)
    if not timedelta(0) <= now - stamp <= freshness:
        state = "stale"
    return {"version": version, "observed_at": record["observed_at"], "state": state}


def worker_confirmed(cache, source, version, now, *, started_after=None, invocation_id=None):
    key = _worker_key(source)
    record = _read(cache, (key,)).get(key)
    row = _observed(record, version, now, WORKER_FRESHNESS)
    if not row or row["state"] != "current":
        return False
    if invocation_id is not None:
        return record.get("invocation_id") == invocation_id
    return started_after is None or parse_timestamp(row["observed_at"]) >= started_after


def _attempt_status(record, now, *, external, worker=None):
    if not isinstance(record, dict) or record.get("last_status") != "running":
        return record
    started = parse_timestamp(record.get("last_run_at"))
    freshness = _EXTERNAL_ATTEMPT_FRESHNESS if external else WORKER_FRESHNESS
    if started is not None and timedelta(0) <= now - started <= freshness:
        return record
    if not external and isinstance(worker, dict):
        observed = parse_timestamp(worker.get("observed_at"))
        if (observed is not None and timedelta(0) <= now - observed <= WORKER_FRESHNESS
                and record.get("worker_id") is not None and record["worker_id"] == worker.get("worker_id")):
            return record
    return {**record, "last_status": "unconfirmed"}


def read_status(cache, realm, last_key, *, published, now):
    keys = [last_key]
    for source in SOURCES:
        keys.extend((_worker_key(source), _external_key(source, realm),
                     attempt_key("scheduler", source, realm), attempt_key("external", source, realm)))
    records = _read(cache, keys)
    workers = []
    external = []
    for source in SOURCES:
        heartbeat = records.get(_worker_key(source))
        worker = _observed(heartbeat, published, now, WORKER_FRESHNESS)
        if worker:
            attempt = records.get(attempt_key("scheduler", source, realm))
            workers.append({**worker, "source": source,
                            "attempt": _attempt_status(attempt, now, external=False, worker=heartbeat)})
        job = records.get(_external_key(source, realm))
        freshness = _TIMER_FRESHNESS if isinstance(job, dict) and job.get("timer") is True else _EXTERNAL_FRESHNESS
        observed_job = _observed(job, published, now, freshness)
        if observed_job:
            attempt = records.get(attempt_key("external", source, realm))
            external.append({**observed_job, "source": source,
                             "attempt": _attempt_status(attempt, now, external=True)})
    last = records.get(last_key)
    if not isinstance(last, dict):
        last = {}
    source = last.get("source")
    if source in SOURCES:
        last = _attempt_status(last, now, external=last.get("external") is True,
                               worker=records.get(_worker_key(source)))
    return last, workers, external
