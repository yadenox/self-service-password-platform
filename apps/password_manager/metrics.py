"""Bounded application metrics for the authenticated Prometheus endpoint."""

import os
from datetime import timedelta
from functools import wraps
from secrets import compare_digest
from time import perf_counter

from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError
from django.http import HttpResponse, HttpResponseNotAllowed, HttpResponseNotFound
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest, multiprocess
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

from utils.config.realms import current_realm


_REGISTRY = CollectorRegistry()
_HTTP = Counter(
    "sspp_http_requests_total", "Completed HTTP requests by route group and status class.",
    ("route", "status"), registry=_REGISTRY,
)
_AUTH = Counter(
    "sspp_authentication_attempts_total", "Completed OAuth callbacks by outcome.",
    ("result", "category"), registry=_REGISTRY,
)
_AUTH_TIME = Histogram(
    "sspp_authentication_duration_seconds", "Time spent completing OAuth callbacks.",
    ("result",), registry=_REGISTRY,
)
_WRITE_REQUEST = Counter(
    "sspp_write_requests_total", "Completed password and unlock requests by outcome.",
    ("operation", "result", "category"), registry=_REGISTRY,
)
_WRITE_TIME = Histogram(
    "sspp_write_request_duration_seconds", "Time spent handling password and unlock requests.",
    ("operation", "result"), registry=_REGISTRY,
)
_DIRECTORY_WRITE = Counter(
    "sspp_directory_writes_total", "Results of attempted directory modifications.",
    ("operation", "result", "category"), registry=_REGISTRY,
)
_DELIVERY = Counter(
    "sspp_notification_deliveries_total", "Accepted and failed notification sends.",
    ("kind", "result"), registry=_REGISTRY,
)
_LOCKOUT = Counter(
    "sspp_account_unlocks_total", "Confirmed unlocks, including repeats within 24 hours.",
    ("recurrence",), registry=_REGISTRY,
)

_HTTP_ROUTES = {
    "index": "page", "changePassword": "page", "resetPassword": "page", "unlockAccount": "page",
    "serviceCenter": "page", "messages": "page", "auth": "auth", "api_auth_status": "auth",
    "send_sms_code": "auth", "send_sms_verify": "auth", "api_account_status": "read",
    "api_password_rules": "read", "api_change_password": "write", "api_reset_password": "write",
    "api_unlock_account": "write", "healthz": "health",
}
_OPERATIONS = frozenset({"change", "reset", "unlock"})
_EXPIRY_RESULT_KEYS = {result: f"metrics:expiry_delivery:{result}" for result in ("sent", "failed")}
_CATEGORIES = {
    "FORM_VALIDATION_ERROR": "input",
    "INVALID_PARAMS": "input",
    "USERNAME_FORMAT_ERROR": "input",
    "PASSWORD_VALIDATION_ERROR": "policy",
    "INVALID_CREDENTIALS": "credentials",
    "INVALID_CODE": "credentials",
    "ACCOUNT_LOCKED": "account_state",
    "ACCOUNT_DISABLED": "account_state",
    "ACCOUNT_EXPIRED": "account_state",
    "PASSWORD_EXPIRED": "account_state",
    "PASSWORD_MUST_CHANGE": "account_state",
    "EMPLOYEE_INACTIVE": "account_state",
    "INVALID_STATE": "authorization",
    "UNAUTHORIZED": "authorization",
    "SESSION_EXPIRED": "authorization",
    "SMS_NOT_VERIFIED": "authorization",
    "FACTOR_REQUIRED": "authorization",
    "FACTORS_NOT_VERIFIED": "authorization",
    "APPROVAL_REQUIRED": "authorization",
    "INVALID_IDENTITY": "identity",
    "DIRECTORY_IDENTITY_CHANGED": "identity",
    "OAUTH_FAILED": "provider",
    "OAUTH_ERROR": "provider",
    "RATE_LIMIT_EXCEEDED": "rate_limit",
    "RATE_LIMIT_UNAVAILABLE": "unavailable",
    "APPROVAL_UNAVAILABLE": "unavailable",
    "DIRECTORY_VALIDATION_FAILED": "directory",
    "OPERATION_REJECTED": "directory",
    "WRITE_RESULT_UNKNOWN": "unknown_result",
}
_LDAP_CATEGORIES = {
    "1001": "credentials",
    **dict.fromkeys(("1002", "1003", "1004", "1005", "1006"), "account_state"),
    **dict.fromkeys(("2001", "2002", "2003", "2004", "2005", "2006"), "policy"),
    **dict.fromkeys(("3001", "3002", "3007", "3008"), "unavailable"),
    "3009": "unknown_result",
}


def _enabled():
    return getattr(settings, "METRICS_ENABLED", False)


def _result(response):
    signal = getattr(response, "sspp_metric_outcome", None)
    if not isinstance(signal, tuple) or len(signal) != 2:
        return "failure", "other"
    outcome, error = signal
    if outcome == "success":
        return "success", "none"
    if not isinstance(error, str):
        return "failure", "other"
    return "failure", _CATEGORIES.get(error, _LDAP_CATEGORIES.get(error, "other"))


def _observe(counter, histogram, labels, result, category, started):
    try:
        counter.labels(*labels, result, category).inc()
        histogram.labels(*labels, result).observe(perf_counter() - started)
    except (OSError, ValueError):
        # Telemetry must not interrupt a request or replace a completed response.
        pass


def _observe_view(counter, histogram, labels=()):
    def decorate(view):
        @wraps(view)
        def observed(*args, **kwargs):
            if not _enabled():
                return view(*args, **kwargs)
            start = perf_counter()
            try:
                response = view(*args, **kwargs)
            except Exception:
                _observe(counter, histogram, labels, "failure", "internal", start)
                raise
            result, category = _result(response)
            _observe(counter, histogram, labels, result, category, start)
            return response

        return observed

    return decorate


observe_authentication = _observe_view(_AUTH, _AUTH_TIME)


def observe_write(operation):
    if operation not in _OPERATIONS:
        raise ValueError("Unknown write operation")
    return _observe_view(_WRITE_REQUEST, _WRITE_TIME, (operation,))


def record_directory_write(operation, result, code=None):
    if not _enabled() or operation not in _OPERATIONS or result not in {"success", "failure", "not_locked", "unknown"}:
        return
    category = {
        "success": "none", "not_locked": "none", "unknown": "unknown_result",
    }.get(result, _LDAP_CATEGORIES.get(str(code), "directory"))
    try:
        _DIRECTORY_WRITE.labels(operation, result, category).inc()
    except (OSError, ValueError):
        pass


def record_account_unlock(stable_id):
    if not _enabled() or not isinstance(stable_id, str) or not stable_id:
        return
    try:
        identity = f"{current_realm()}\0{stable_id}"
        digest = salted_hmac("sspp.telemetry.unlock", identity, algorithm="sha256").hexdigest()
        first = cache.add(f"metrics:unlock:{digest}", True, timeout=86400)
        _LOCKOUT.labels("first" if first else "repeat").inc()
    except Exception:
        # The directory write has completed. Cache and telemetry are both best effort.
        pass


def record_notification_delivery(kind, result, count=1):
    if not _enabled() or kind not in {"operation", "expiry", "security"} or result not in {"sent", "failed"}:
        return
    if type(count) is not int or count < 1:
        return
    if kind == "expiry":
        if _shared_redis():
            try:
                key = _EXPIRY_RESULT_KEYS[result]
                if not cache.add(key, count, timeout=None):
                    cache.incr(key, count)
            except Exception:
                pass
        return
    try:
        _DELIVERY.labels(kind, result).inc(count)
    except (OSError, ValueError):
        pass


class MetricsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if _enabled() and request.path_info not in ("/metrics", "/metrics/"):
            route = getattr(request.resolver_match, "url_name", None)
            status_class = response.status_code // 100
            status = f"{status_class}xx" if 1 <= status_class <= 5 else "other"
            try:
                _HTTP.labels(_HTTP_ROUTES.get(route, "other"), status).inc()
            except (OSError, ValueError):
                pass
        return response


def _shared_redis():
    backend = settings.CACHES.get("default", {}).get("BACKEND")
    return backend == "django.core.cache.backends.redis.RedisCache"


class _SharedServiceMetrics:
    def collect(self):
        yield GaugeMetricFamily("sspp_application_available", "The application answered an authenticated scrape.", value=1)
        if _shared_redis():
            try:
                values = cache.get_many(_EXPIRY_RESULT_KEYS.values())
            except Exception:
                values = None
            if values is not None:
                deliveries = CounterMetricFamily(
                    "sspp_expiry_notification_deliveries_total",
                    "Accepted and failed expiry notifications recorded in the shared Redis cache.",
                    labels=["result"],
                )
                for result, key in _EXPIRY_RESULT_KEYS.items():
                    deliveries.add_metric([result], values.get(key, 0))
                yield deliveries
        if getattr(settings, "CONTROL_ENABLED", False):
            repeats = _recent_repeated_lockouts()
            if repeats is not None:
                yield GaugeMetricFamily(
                    "sspp_repeated_lockout_accounts", "Accounts with more than one imported lockout event in 24 hours.",
                    value=repeats,
                )


def _recent_repeated_lockouts():
    from django.db.models import Count

    from apps.control.lockout_models import LockoutEvent

    now = timezone.now()
    try:
        return (
            LockoutEvent.objects.filter(occurred_at__gte=now - timedelta(hours=24), occurred_at__lte=now)
            .values("realm", "account_key").annotate(event_count=Count("pk")).filter(event_count__gt=1).count()
        )
    except DatabaseError:
        return None


_REGISTRY.register(_SharedServiceMetrics())


def _scrape_registry():
    if not os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        return _REGISTRY
    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry)
    registry.register(_SharedServiceMetrics())
    return registry


@never_cache
def metrics_view(request):
    token = getattr(settings, "METRICS_TOKEN", "")
    if not _enabled() or not token:
        return HttpResponseNotFound()

    scheme, _, credential = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not compare_digest(credential.encode(), token.encode()):
        return HttpResponse(status=401, headers={"WWW-Authenticate": "Bearer"})
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(("GET", "HEAD"))

    try:
        data = generate_latest(_scrape_registry())
    except (OSError, ValueError):
        return HttpResponse(status=503)
    return HttpResponse(data, content_type=CONTENT_TYPE_LATEST, headers={"X-Content-Type-Options": "nosniff"})
