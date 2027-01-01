from datetime import timedelta

from django.db.models import CharField, Count, Q
from django.db.models.functions import Cast, Substr, TruncDate
from django.http import QueryDict
from django.shortcuts import render
from django.urls import path
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.control.lockout_ingest import LOCKOUT_KEY_PREFIX
from apps.control.lockout_models import LockoutEvent
from apps.control.pagination import PAGE_SIZES, paginate, table_query
from apps.control.permissions import console_access


DAYS = (7, 30, 90, 365)
_PAGINATION_FIELDS = (('page', 'per_page'), ('dates_page', 'dates_per_page'),
                      ('repeated_page', 'repeated_per_page'))
_PAGE_SIZE_VALUES = {str(size) for size in PAGE_SIZES}
_EVENT_FILTERS = (('events_kind', gettext_lazy('目录类型'), LockoutEvent.Kind.choices),)


def _search_events(events, keyword):
    needle = keyword.casefold()
    public = events.alias(
        public_day=Cast(TruncDate('occurred_at'), CharField()),
        public_account=Substr('account_key', 1, 16),
        public_source=Substr('source_key', 1, 16),
    )
    kinds = [code for code, label in LockoutEvent.Kind.choices if needle in str(label).casefold()]
    matches = (Q(public_day__icontains=keyword) | Q(public_account__icontains=keyword)
               | Q(public_source__icontains=keyword) | Q(kind__in=kinds) | Q(kind__icontains=keyword))
    if needle in gettext('来源缺失').casefold():
        matches |= Q(source_key='')
    return public.filter(matches)


@never_cache
@require_GET
@console_access('analyst')
def lockouts(request):
    days = request.GET.get('days', '7')
    days = int(days) if days in {str(value) for value in DAYS} else DAYS[0]
    now = timezone.now()
    events = LockoutEvent.objects.filter(
        realm=request.console_realm, occurred_at__gte=now - timedelta(days=days),
    )

    account = request.GET.get('account', '').lower()
    source = request.GET.get('source', '').lower()
    availability = request.GET.get('availability', '')
    filters = {'days': days}
    invalid_filter = False
    for key, value in (('account', account), ('source', source)):
        if value and not LOCKOUT_KEY_PREFIX.fullmatch(value):
            invalid_filter = True
        elif value:
            events = events.filter(**{f'{key}_key__startswith': value})
            filters[key] = value
    if availability in ('recorded', 'missing'):
        filters['availability'] = availability
        if availability == 'missing':
            events = events.filter(source_key='')
        else:
            events = events.exclude(source_key='')
    if invalid_filter:
        events = events.none()

    daily = (
        events.annotate(day=TruncDate('occurred_at')).values('day')
        .annotate(total=Count('id')).order_by('-day')
    )
    repeated = (
        events.values('account_key').annotate(total=Count('id'))
        .filter(total__gt=1).order_by('-total', 'account_key')
    )
    detail_query = table_query(request, search_param='events_q', filters=_EVENT_FILTERS)
    dates_query = table_query(request, search_param='dates_q')
    repeated_query = table_query(request, search_param='repeated_q')
    details = events
    if kind := detail_query.get('events_kind'):
        details = details.filter(kind=kind)
    if keyword := detail_query.get('events_q'):
        details = _search_events(details, keyword)
    if keyword := dates_query.get('dates_q'):
        daily = daily.alias(public_day=Cast('day', CharField()), public_total=Cast('total', CharField())).filter(
            Q(public_day__icontains=keyword) | Q(public_total__icontains=keyword),
        )
    if keyword := repeated_query.get('repeated_q'):
        repeated = repeated.alias(public_account=Substr('account_key', 1, 16), public_total=Cast('total', CharField())).filter(
            Q(public_account__icontains=keyword) | Q(public_total__icontains=keyword),
        )
    filter_query = QueryDict(mutable=True)
    filter_query.update(filters)
    pagination_query = filter_query.copy()
    for query in (detail_query, dates_query, repeated_query):
        pagination_query.update(query)
    for page_param, size_param in _PAGINATION_FIELDS:
        number = request.GET.get(page_param, '')
        size = request.GET.get(size_param, '')
        if 0 < len(number) <= 9 and number.isascii() and number.isdecimal():
            pagination_query[page_param] = number
        if size in _PAGE_SIZE_VALUES:
            pagination_query[size_param] = size
    page = paginate(request, details.order_by('-occurred_at', '-id'), query=pagination_query, search_param='events_q',
                    search_placeholder=gettext('搜索日期、目录类型或代号'), filters=_EVENT_FILTERS)
    return render(request, 'control/lockouts.html', {
        'filters': filters,
        'filter_query': filter_query,
        'invalid_filter': invalid_filter,
        'day_options': DAYS,
        'page': page,
        'dates': paginate(request, daily, page_param='dates_page', per_page_param='dates_per_page',
                          query=pagination_query, search_param='dates_q', search_placeholder=gettext('搜索日期或事件数')),
        'repeated': paginate(request, repeated[:20], page_param='repeated_page', per_page_param='repeated_per_page',
                             query=pagination_query, search_param='repeated_q',
                             search_placeholder=gettext('搜索账号代号或事件数')),
        'missing_count': details.filter(source_key='').count(),
    })


urlpatterns = [path('lockouts/', lockouts, name='console_lockouts')]
