import json
import re
import secrets
from datetime import datetime
from functools import wraps
from uuid import UUID

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_POST

from apps.control.pagination import paginate, table_query
from apps.control.permissions import console_access
from apps.control.presentation import provider_label
from apps.password_manager import expiry_reminders
from apps.password_manager.notifications import deliver_notification_test
from apps.password_manager.office_notifications import notice_channel_labels, office_channels
from utils.audit_logger import get_audit_logger
from utils.config import get_config
from utils.config.managed_notifications import OPERATION_NOTICE_KINDS, render_notification_message
from utils.config.managed_runtime import get_managed_runtime_version
from utils.config.realms import realm_label, realm_names, use_realm
from utils.graph_mail import GRAPH_BACKEND
from utils.rate_limiter import RateLimiter, cache_supports_atomic_operations


_OUTCOMES = {'pending': gettext_lazy('待确认'), 'accepted': gettext_lazy('渠道已受理'), 'delivered': gettext_lazy('已送达'),
             'failed': gettext_lazy('失败'), 'unknown': gettext_lazy('结果未知')}
_KINDS = {'expiry': gettext_lazy('到期提醒'), 'expired': gettext_lazy('过期提醒'), 'operation': gettext_lazy('目录操作'), 'test': gettext_lazy('测试通知')}
_MODES = {'live': gettext_lazy('正式'), 'simulated': gettext_lazy('模拟'), 'mixed': gettext_lazy('正式和模拟'), 'unknown': gettext_lazy('历史模式未知')}
_STRATEGIES = {'all': gettext_lazy('全部可用渠道'), 'priority': gettext_lazy('按优先顺序选择，明确未受理时尝试下一渠道')}
_CODES = {'configuration': gettext_lazy('配置不可用'), 'rejected': gettext_lazy('渠道拒绝'), 'not_accepted': gettext_lazy('渠道未受理'),
          'transport': gettext_lazy('传输失败'), 'invalid_response': gettext_lazy('响应无效'), 'ambiguous': gettext_lazy('响应结果不明'),
          'window_closed': gettext_lazy('提醒时段已结束')}
_ALIAS = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,62}\Z')
_TOKEN = re.compile(r'[A-Za-z0-9_-]{32}\Z')
_DIGEST = re.compile(r'[a-f0-9]{32,64}\Z')
_DIGEST_PREFIX = re.compile(r'[a-f0-9]{1,12}\Z')
_CONFIRMATION_SECONDS = 180
_ENABLED = {'enabled': gettext_lazy('已启用'), 'disabled': gettext_lazy('未启用')}
_RUN_STATES = {
    'failed': (gettext_lazy('失败'), Q(failed=True)),
    'finished': (gettext_lazy('已结束'), Q(failed=False, finished_at__isnull=False)),
    'running': (gettext_lazy('运行中'), Q(failed=False, finished_at__isnull=True)),
}
_LINK_STATES = {
    'active': (gettext_lazy('有效'), Q(revoked_at__isnull=True, conflicted_at__isnull=True)),
    'conflicted': (gettext_lazy('冲突已暂停'), Q(revoked_at__isnull=True, conflicted_at__isnull=False)),
    'revoked': (gettext_lazy('已撤销'), Q(revoked_at__isnull=False)),
}


class NoticeError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _scoped_notices(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.console_managed_config:
            raise Http404
        names = realm_names()
        fields = request.POST if request.method == 'POST' else request.GET
        supplied = fields.getlist('realm')
        current = request.console_realm
        if len(supplied) > 1 or supplied and (supplied[0] not in names or current and supplied[0] != current):
            raise Http404
        realm = supplied[0] if supplied else current
        if request.method == 'POST' and not supplied:
            raise Http404
        if not realm:
            return _render(request, 'control/notices.html', None)
        with use_realm(realm):
            return view(request, realm, *args, **kwargs)
    return wrapped


def _realm_url(route, realm):
    return reverse(route, query={'realm': realm} if realm else None)


def _render(request, template, realm, *, status=200, **context):
    return render(request, template, {
        'realm': realm, 'realm_label': realm_label(realm) if realm else '',
        'realm_options': [(name, realm_label(name)) for name in realm_names()] if not request.console_realm else [],
        'overview_url': _realm_url('console_notices', realm),
        'deliveries_url': _realm_url('console_notice_deliveries', realm),
        'jobs_url': _realm_url('console_notice_jobs', realm),
        'links_url': _realm_url('console_notice_links', realm),
        **context,
    }, status=status)


def _audit(request, realm, action, status, *, subject='', required=False):
    get_audit_logger().log_admin_event(
        action, status, realm=realm, username=request.user.get_username(), object_id=subject,
        require_persistence=required,
    )


def _text(value, max_length):
    return isinstance(value, str) and 0 < len(value) <= max_length and value.isprintable() and bool(value.strip())


def _approved_targets(realm):
    channel_labels = notice_channel_labels()
    config = get_config()
    prefix = f'realms.{realm}.' if config.has_realms else ''
    configured = config.get(f'{prefix}notifications.testing.accounts', {})
    targets = {}
    if not isinstance(configured, dict):
        return targets
    for alias, item in configured.items():
        if not isinstance(alias, str) or not _ALIAS.fullmatch(alias) or not isinstance(item, dict):
            continue
        username, stable_id = item.get('username'), item.get('stable_id')
        channels, label = item.get('channels'), item.get('label', alias)
        if (not _text(username, 256) or not _text(stable_id, 255) or not _text(label, 120)
                or not isinstance(channels, list) or not channels
                or any(not isinstance(channel, str) or channel not in channel_labels for channel in channels)):
            continue
        targets[alias] = {'username': username, 'stable_id': stable_id, 'channels': tuple(channels), 'label': label}
    return targets


def _number(value):
    return value if type(value) is int and value >= 0 else 0


def _channel_labels(kind=None):
    labels = notice_channel_labels(kind)
    return {
        **{key: provider_label(key, label, kind='office') for key, label in labels.items()},
        'email': gettext('邮件'), 'sms': gettext('短信'),
    }


def _channel_summary(data):
    operations = {item.provider for item in office_channels('operation')}
    if getattr(settings, 'PASSWORD_OPERATION_NOTIFICATIONS_ENABLED', False):
        operations.add('email')
    return [
        {'channel': label, 'name': channel, 'enabled': channel in data['enabled_channels'],
         'operation_enabled': None if channel == 'sms' else channel in operations,
         'operation_status': '—' if channel == 'sms' else _ENABLED['enabled' if channel in operations else 'disabled']}
        for channel, label in _channel_labels().items()
    ]


def _preview_summary(data):
    totals = {key: _number(data.get(key)) for key in ('scanned', 'eligible', 'skipped', 'duplicates', 'failed', 'unknown')}
    channel_data = data.get('channels', {})
    channels = [
        {'channel': label, 'candidates': _number(counts.get('candidates')), 'selected': _number(counts.get('selected'))}
        for channel, label in _channel_labels('expiry').items() if (counts := channel_data.get(channel)) is not None
    ]
    return {'totals': totals, 'channels': channels}


def _configuration_summary(realm):
    data = expiry_reminders.notification_overview(realm)
    templates = []
    for kind in (*OPERATION_NOTICE_KINDS, 'expiry', 'expired'):
        subject, body = render_notification_message(kind)
        templates.append({'subject': subject, 'body': body})
    config = get_config()
    sms_templates = []
    if 'sms' in data['enabled_channels']:
        for label, key in ((gettext('到期提醒'), 'upcoming_template_id'), (gettext('过期提醒'), 'expired_template_id'),
                           (gettext('测试通知'), 'test_template_id')):
            value = config.get(f'notifications.expiry.sms.{key}')
            if type(value) is int or _text(value, 128):
                sms_templates.append((label, value))
    return {
        'channels': _channel_summary(data), 'days': data['days'], 'expired_days': data['expired_days'],
        'expiry_enabled': bool(data['enabled_channels']),
        'strategy': _STRATEGIES.get(data['strategy'], gettext('使用当前配置')),
        'priority': [_channel_labels('expiry')[channel] for channel in data['channel_priority']],
        'templates': templates, 'sms_templates': sms_templates,
        'email_transport': 'Microsoft Graph' if settings.EMAIL_BACKEND == GRAPH_BACKEND else '',
    }


def _overview(request, realm, **context):
    options = _approved_targets(realm)
    targets = [(key, item['label']) for key, item in options.items()]
    test_channels = [(key, name) for key, name in _channel_labels().items()
                     if any(key in item['channels'] for item in options.values())]
    config = _configuration_summary(realm)
    channels = config['channels']
    page = None
    if request.method == 'GET':
        filters = (
            ('operation', gettext('操作通知'), tuple(_ENABLED.items())),
            ('expiry', gettext('到期和过期提醒'), tuple(_ENABLED.items())),
        )
        query = _notice_query(request, realm, filters)
        if term := query.get('q'):
            term = term.casefold()
            channels = [row for row in channels if term in str(row['channel']).casefold()
                        or term in row.get('name', '').casefold()]
        for param, field in (('operation', 'operation_enabled'), ('expiry', 'enabled')):
            if choice := query.get(param):
                channels = [row for row in channels if row.get(field) is (choice == 'enabled')]
        page = paginate(request, channels, query=query, search_param='q', search_placeholder=gettext('搜索渠道'),
                        filters=filters)
    return _render(request, 'control/notices.html', realm, config=config, page=page,
                   channels=page.object_list if page is not None else channels,
                   test_targets=targets, test_channels=test_channels, **context)


def _rate_limit(request, realm, action, *, subject='', limit, seconds):
    if not cache_supports_atomic_operations():
        raise NoticeError(gettext('通知中心暂时无法使用限流缓存。'), 503)
    limiter = RateLimiter()
    limiter.enabled = True
    actor = subject or str(request.user.pk)
    allowed, _, _ = limiter.check_rate_limit(f'console:notice:{realm}:{action}:{actor}', limit, seconds)
    if not allowed:
        raise NoticeError(gettext('操作过于频繁，请稍后再试。'), 429)


def _fields(request, *names):
    allowed = {'csrfmiddlewaretoken', 'realm', *names}
    if not request.POST.keys() <= allowed or any(len(request.POST.getlist(name)) != 1 for name in names):
        raise NoticeError(gettext('请输入完整且有效的确认信息。'))
    return [request.POST[name] for name in names]


@sensitive_variables('recipient', 'identity', 'target')
def _resolve_target(realm, alias, channel):
    target = _approved_targets(realm).get(alias)
    if target is None or channel not in target['channels']:
        raise NoticeError(gettext('请选择当前目录域允许的测试账号和渠道。'), 403)
    identity = {'realm': realm, 'username': target['username'], 'stable_id': target['stable_id']}
    recipient = expiry_reminders.resolve_test_recipient(channel, identity)
    if (recipient is None or recipient.realm != realm or recipient.stable_id != target['stable_id']
            or recipient.channel != channel):
        raise NoticeError(gettext('无法核对该测试账号的渠道收件人。'), 403)
    return target, recipient


def _confirmation_key(request, realm, token):
    scope = json.dumps([request.user.pk, request.session.session_key, realm, token], separators=(',', ':'))
    return 'notice-confirm:' + salted_hmac('sspp.console.notice.confirm', scope, algorithm='sha256').hexdigest()


@sensitive_variables('target', 'recipient', 'route', 'data')
def _target_digest(realm, target, recipient):
    config = get_config()
    if recipient.channel == 'email':
        route = [getattr(settings, name, None) for name in (
            'EMAIL_BACKEND', 'EMAIL_HOST', 'EMAIL_PORT', 'EMAIL_USE_TLS', 'EMAIL_USE_SSL', 'EMAIL_HOST_USER',
            'DEFAULT_FROM_EMAIL', 'SSPP_GRAPH_TENANT_ID', 'SSPP_GRAPH_CLIENT_ID',
        )]
    elif recipient.channel == 'sms':
        route = [config.get('sms', {}), config.get('notifications.expiry.sms.test_template_id'), recipient.sms.simulated]
    else:
        route = [recipient.office.recipient_attribute, recipient.office.credentials]
    data = [realm, target['username'], target['stable_id'], recipient.channel, recipient.delivery_recipient,
            get_managed_runtime_version(), route]
    return salted_hmac('sspp.console.notice.target', json.dumps(data, sort_keys=True), algorithm='sha256').hexdigest()


def _safe_mask(recipient):
    value = recipient.masked
    return value if _text(value, 160) and value != recipient.address else gettext('已核对')


@sensitive_variables('target', 'recipient', 'state')
def _prepare_notice(request, realm):
    alias, channel = _fields(request, 'account', 'channel')
    _rate_limit(request, realm, 'prepare', limit=5, seconds=60)
    target, recipient = _resolve_target(realm, alias, channel)
    token = secrets.token_urlsafe(24)
    state = {'alias': alias, 'channel': channel, 'target_digest': _target_digest(realm, target, recipient)}
    if not cache.add(_confirmation_key(request, realm, token), state, timeout=_CONFIRMATION_SECONDS):
        raise NoticeError(gettext('暂时无法生成发送确认。'), 503)
    return {'token': token, 'account': target['label'], 'channel': _channel_labels()[channel],
            'recipient': _safe_mask(recipient)}


@sensitive_variables('recipient', 'target', 'state')
def _send_test(request, realm):
    from apps.control.notice_delivery import finish_delivery, reserve_delivery

    token, confirmed = _fields(request, 'confirmation', 'confirmed')
    if confirmed != 'yes' or not _TOKEN.fullmatch(token):
        raise NoticeError(gettext('请核对收件人并确认单次发送。'))
    _rate_limit(request, realm, 'send', limit=3, seconds=60)
    key = _confirmation_key(request, realm, token)
    state = cache.get(key)
    if not state or not cache.delete(key):
        raise NoticeError(gettext('发送确认已使用或已过期。'), 409)
    target, recipient = _resolve_target(realm, state['alias'], state['channel'])
    if not constant_time_compare(state['target_digest'], _target_digest(realm, target, recipient)):
        raise NoticeError(gettext('测试渠道或收件人已变化，请重新核对。'), 409)
    _rate_limit(request, realm, 'target', subject=f'{target["stable_id"]}:{recipient.channel}', limit=1, seconds=60)
    with transaction.atomic(durable=True):
        reservation = reserve_delivery(realm=realm, stable_id=target['stable_id'], channel=recipient.channel,
                                       recipient=recipient.delivery_recipient, kind='test',
                                       delivery_mode=recipient.delivery_mode)
        if reservation is None:
            raise NoticeError(gettext('暂时无法记录测试发送，未提交消息。'), 503)
        _audit(request, realm, 'notice_test', 'success', subject=target['stable_id'], required=True)
    try:
        outcome = deliver_notification_test(recipient)
    except Exception:
        outcome = 'unknown'
    return finish_delivery(reservation, outcome)


@console_access('system')
@require_GET
@_scoped_notices
def notices(request, realm):
    return _overview(request, realm)


@console_access('system')
@require_POST
@csrf_protect
@_scoped_notices
def preview(request, realm):
    try:
        _fields(request)
        _rate_limit(request, realm, 'preview', limit=1, seconds=60)
        results = _preview_summary(expiry_reminders.preview_expiry(realm))
    except NoticeError as error:
        return _overview(request, realm, error=str(error), status=error.status)
    except Exception:
        return _overview(request, realm, error=gettext('暂时无法预演当前目录域的提醒。'), status=503)
    return _overview(request, realm, preview=results)


@sensitive_post_parameters()
@console_access('system', recent=True)
@require_POST
@csrf_protect
@_scoped_notices
def prepare_test(request, realm):
    try:
        confirmation = _prepare_notice(request, realm)
    except NoticeError as error:
        return _overview(request, realm, error=str(error), status=error.status)
    except Exception:
        return _overview(request, realm, error=gettext('暂时无法核对测试收件人。'), status=503)
    return _overview(request, realm, confirmation=confirmation)


@sensitive_post_parameters()
@console_access('system', recent=True)
@require_POST
@csrf_protect
@_scoped_notices
def test_send(request, realm):
    try:
        outcome = _send_test(request, realm)
    except NoticeError as error:
        _audit(request, realm, 'notice_test', 'denied')
        return _overview(request, realm, error=str(error), status=error.status)
    except Exception:
        _audit(request, realm, 'notice_test', 'failure')
        return _overview(request, realm, error=gettext('暂时无法确认测试发送结果，请查看投递记录。'), status=503)
    return _overview(request, realm, test_outcome=_OUTCOMES.get(outcome, _OUTCOMES['unknown']))


def _short_digest(value):
    return value[:12] if isinstance(value, str) and _DIGEST.fullmatch(value) else ''


def _notice_query(request, realm, filters):
    query = table_query(request, search_param='q', filters=filters)
    query['realm'] = realm
    return query


def _label_matches(labels, term):
    return [key for key, label in labels.items() if term in key.casefold() or term in str(label).casefold()]


def _digest_match(field, term):
    # Search the displayed prefix without making the hidden part of a digest searchable.
    if _DIGEST_PREFIX.fullmatch(term):
        return Q(**{f'{field}__startswith': term, f'{field}__regex': r'^[a-f0-9]{32,64}$'})
    return Q(pk__in=[])


def _delivery_kinds(keys):
    kinds = set(keys)
    result = Q(kind__in=kinds - {'expiry'})
    if 'expired' in kinds:
        result |= Q(kind='expiry', expired=True)
    if 'expiry' in kinds:
        result |= Q(kind='expiry', expired=False)
    return result


def _status_labels(states):
    return {name: label for name, (label, _) in states.items()}


def _status_matches(states, term):
    result = Q(pk__in=[])
    for name in _label_matches(_status_labels(states), term):
        result |= states[name][1]
    return result


@console_access('system')
@require_GET
@_scoped_notices
def deliveries(request, realm):
    from apps.control.notice_delivery_models import NoticeDelivery

    channels = _channel_labels()
    modes = {name: label for name, label in _MODES.items() if name != 'mixed'}
    filters = (
        ('kind', gettext('通知'), tuple(_KINDS.items())),
        ('channel', gettext('渠道'), tuple(channels.items())),
        ('mode', gettext('模式'), tuple(modes.items())),
        ('outcome', gettext('结果'), tuple(_OUTCOMES.items())),
    )
    query = _notice_query(request, realm, filters)
    rows = NoticeDelivery.objects.filter(realm=realm).order_by('-created_at', '-pk')
    if kind := query.get('kind'):
        rows = rows.filter(_delivery_kinds((kind,)))
    for param, field in (('channel', 'channel'), ('mode', 'delivery_mode'), ('outcome', 'outcome')):
        if selected := query.get(param):
            rows = rows.filter(**{field: selected})
    if term := query.get('q'):
        term = term.casefold()
        matches = (_delivery_kinds(_label_matches(_KINDS, term)) | Q(channel__in=_label_matches(channels, term))
                   | Q(delivery_mode__in=_label_matches(modes, term)) | Q(outcome__in=_label_matches(_OUTCOMES, term))
                   | Q(code__in=_label_matches(_CODES, term)) | _digest_match('recipient_digest', term))
        try:
            matches |= Q(pk=UUID(term))
        except ValueError:
            pass
        rows = rows.filter(matches)
    page = paginate(request, rows, query=query, search_param='q',
                    search_placeholder=gettext('搜索通知、渠道、结果或收件摘要'), filters=filters)
    entries = [{
        'id': row.pk, 'created_at': row.created_at,
        'kind': _KINDS.get('expired' if row.kind == 'expiry' and row.expired else row.kind, gettext('其他')),
        'channel': channels.get(row.channel, gettext('其他')),
        'mode': _MODES[row.delivery_mode],
        'outcome': _OUTCOMES.get(row.outcome, gettext('结果未知')), 'code': _CODES.get(row.code, ''), 'attempts': row.attempts,
        'recipient': _short_digest(row.recipient_digest),
    } for row in page.object_list]
    return _render(request, 'control/notices_deliveries.html', realm, page=page, entries=entries)


def _datetime(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return parse_datetime(value)
        except ValueError:
            pass
    return None


_SCHEDULE_SOURCES = {'compose': 'Compose', 'systemd': 'systemd', 'manual': gettext_lazy('手动'), 'cron': 'cron'}
_RUNTIME_STATES = {'current': gettext_lazy('已确认'), 'pending': gettext_lazy('版本落后，待确认'), 'stale': gettext_lazy('上报过期，待确认'),
                   'mismatch': gettext_lazy('版本不一致，待确认'), 'unconfirmed': gettext_lazy('发布版本待确认')}
_ATTEMPT_STATES = {'succeeded': gettext_lazy('执行成功'), 'failed': gettext_lazy('执行失败'), 'running': gettext_lazy('已启动，等待结果'),
                   'busy': gettext_lazy('互斥忙，本次跳过'), 'interrupted': gettext_lazy('执行中断'), 'unconfirmed': gettext_lazy('执行结果待确认')}


def _attempt_status(record):
    if not isinstance(record, dict):
        return {}
    sent = record.get('sent')
    return {
        'source': _SCHEDULE_SOURCES.get(record.get('source'), ''),
        'version': record.get('version'),
        'last_run_at': _datetime(record.get('last_run_at')),
        'last_status': _ATTEMPT_STATES.get(record.get('last_status'), ''),
        'sent': sent if type(sent) is int and sent > 0 else None,
    }


def _runtime_status(row):
    return {
        'source': _SCHEDULE_SOURCES.get(row.get('source'), ''),
        'version': row.get('version'), 'state': _RUNTIME_STATES.get(row.get('state'), gettext('待确认')),
        'observed_at': _datetime(row.get('observed_at')),
        'attempt': _attempt_status(row.get('attempt')),
    }


def _runtime_rows(schedule):
    rows = [('Web', _runtime_status(schedule.get('web') or {}))]
    for title, name in ((gettext('常驻调度器'), 'workers'), (gettext('外部定时作业'), 'external')):
        reports = schedule.get(name) or [{}]
        rows.extend((title, _runtime_status(row)) for row in reports)
    return rows


@console_access('system')
@require_GET
@_scoped_notices
def jobs(request, realm):
    from apps.control.notice_delivery_models import NoticeRun
    from apps.password_manager.expiry_scheduler import job_status

    try:
        schedule = job_status(realm, web=True)
    except (OSError, ValueError):
        schedule = {'unavailable': True}
    state = {
        'enabled': schedule.get('enabled') is True, 'unavailable': schedule.get('unavailable') is True,
        'time': schedule.get('time', ''), 'timezone': schedule.get('timezone', ''),
        'next_run_at': _datetime(schedule.get('next_run_at')),
        'published_version': schedule.get('published_version'),
        'runtime_rows': _runtime_rows(schedule),
        **_attempt_status(schedule),
    }
    filters = (
        ('kind', gettext('通知'), tuple(_KINDS.items())),
        ('mode', gettext('模式'), tuple(_MODES.items())),
        ('status', gettext('任务状态'), tuple(_status_labels(_RUN_STATES).items())),
    )
    query = _notice_query(request, realm, filters)
    rows = NoticeRun.objects.filter(realm=realm).order_by('-started_at', '-pk')
    for param, field in (('kind', 'kind'), ('mode', 'delivery_mode')):
        if selected := query.get(param):
            rows = rows.filter(**{field: selected})
    if status := query.get('status'):
        rows = rows.filter(_RUN_STATES[status][1])
    if term := query.get('q'):
        term = term.casefold()
        rows = rows.filter(Q(kind__in=_label_matches(_KINDS, term))
                           | Q(delivery_mode__in=_label_matches(_MODES, term))
                           | _status_matches(_RUN_STATES, term))
    page = paginate(request, rows, query=query, search_param='q',
                    search_placeholder=gettext('搜索通知、模式或任务状态'), filters=filters)
    entries = [{
        'started_at': row.started_at, 'finished_at': row.finished_at, 'kind': _KINDS.get(row.kind, gettext('其他')),
        'mode': _MODES[row.delivery_mode],
        'status': _RUN_STATES['failed' if row.failed else 'finished' if row.finished_at else 'running'][0],
        'accepted': row.accepted_count, 'sent': row.delivered_count, 'failed': row.failed_count,
        'unknown': row.unknown_count, 'skipped': row.skipped_count,
    } for row in page.object_list]
    return _render(request, 'control/notices_jobs.html', realm, job=state, page=page, entries=entries)


def _links(request, realm, **context):
    from apps.control.office_links import list_office_links

    rows = list_office_links(realm)
    labels = _channel_labels()
    names = set(rows.filter(provider__in=labels).order_by().values_list('provider', flat=True).distinct())
    providers = {name: label for name, label in labels.items() if name in names}
    filters = (
        ('provider', gettext('平台'), tuple(providers.items())),
        ('status', gettext('状态'), tuple(_status_labels(_LINK_STATES).items())),
    )
    query = _notice_query(request, realm, filters)
    if provider := query.get('provider'):
        rows = rows.filter(provider=provider)
    if status := query.get('status'):
        rows = rows.filter(_LINK_STATES[status][1])
    if term := query.get('q'):
        term = term.casefold()
        rows = rows.filter(Q(provider__in=_label_matches(providers, term)) | _status_matches(_LINK_STATES, term)
                           | _digest_match('identity_key', term))
    page = paginate(request, rows, query=query, path=reverse('console_notice_links'), search_param='q',
                    search_placeholder=gettext('搜索平台、状态或账号摘要'), filters=filters)
    entries = [{
        'id': row.pk, 'provider': labels.get(row.provider, gettext('其他')), 'identity': _short_digest(row.identity_key),
        'created_at': row.created_at, 'verified_at': row.last_verified_at, 'can_revoke': row.revoked_at is None,
        'status': _LINK_STATES['revoked' if row.revoked_at else 'conflicted' if row.conflicted_at else 'active'][0],
    } for row in page.object_list]
    return _render(request, 'control/notices_links.html', realm, page=page, entries=entries, **context)


@console_access('system')
@require_GET
@_scoped_notices
def office_links(request, realm):
    return _links(request, realm)


@sensitive_post_parameters()
@console_access('system', recent=True)
@require_POST
@csrf_protect
@_scoped_notices
def revoke_link(request, realm, link_id):
    from apps.control.office_links import revoke_office_link

    try:
        confirmed, = _fields(request, 'confirmed')
        if confirmed != 'yes':
            raise NoticeError(gettext('请确认撤销选定的办公身份关联。'))
        with transaction.atomic():
            if not revoke_office_link(realm, link_id):
                raise NoticeError(gettext('找不到当前目录域可撤销的关联。'), 404)
            _audit(request, realm, 'office_link_revoke', 'success', subject=str(link_id), required=True)
    except NoticeError as error:
        return _links(request, realm, error=str(error), status=error.status)
    except Exception:
        return _links(request, realm, error=gettext('暂时无法撤销当前关联。'), status=503)
    return redirect(_realm_url('console_notice_links', realm))
