from urllib.parse import urlencode

from django.conf import settings
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_safe

from utils.config import get_config
from utils.config.login_trust import teams_launcher_provider
from utils.config.realms import use_realm


@require_safe
@never_cache
@xframe_options_exempt
def teams_entry(request):
    """Render a public launcher. The browser starts and completes authentication separately."""
    config = get_config()
    names = config.realm_names()
    selected = request.GET.getlist('realm')
    if len(selected) > 1 or (not selected and len(names) != 1):
        raise Http404
    realm = selected[0] if selected else names[0]
    origin = getattr(settings, 'PUBLIC_ORIGIN', '')
    if realm not in names or not origin or not origin.startswith('https://'):
        raise Http404
    with use_realm(realm, config=config):
        provider = teams_launcher_provider(config)
    if provider is None:
        raise Http404

    query = urlencode({'provider': provider, 'next': 'serviceCenter', 'realm': realm})
    response = render(request, 'teams_entry.html', {'sign_in_url': f'{origin}{reverse("auth")}?{query}'})
    response['Content-Security-Policy'] = (
        "default-src 'none'; base-uri 'none'; form-action 'none'; style-src 'self'; "
        "script-src 'self' https://res.cdn.office.net/teams-js/2.59.0/js/MicrosoftTeams.min.js; "
        'frame-ancestors https://teams.microsoft.com https://*.teams.microsoft.com https://*.cloud.microsoft'
    )
    response['Referrer-Policy'] = 'no-referrer'
    return response
