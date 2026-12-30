from datetime import timedelta

from django.core.paginator import Paginator
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.shortcuts import render
from django.urls import path
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.control.lockout_ingest import LOCKOUT_KEY_PREFIX
from apps.control.lockout_models import LockoutEvent
from apps.control.permissions import console_access


DAYS = (7, 30, 90, 365)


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
        .filter(total__gt=1).order_by('-total', 'account_key')[:20]
    )
    page = Paginator(events.order_by('-occurred_at', '-id'), 50).get_page(request.GET.get('page'))
    return render(request, 'control/lockouts.html', {
        'filters': filters,
        'invalid_filter': invalid_filter,
        'day_options': DAYS,
        'page': page,
        'dates': daily,
        'repeated': repeated,
        'missing_count': events.filter(source_key='').count(),
    })


urlpatterns = [path('lockouts/', lockouts, name='console_lockouts')]
