import re
from urllib.parse import urlencode


from utils.oauth.login import OFFICE_PROVIDERS as OFFICE_PROVIDERS, office_client_marker_map

_OFFICE_VERSION = re.compile(r'[0-9]+(?:\.[0-9]+)+')
_BROWSER_CORE = re.compile(
    r'Mozilla/5\.0 \([^\r\n()]+\) (?:AppleWebKit/[0-9]+(?:\.[0-9]+)+|Gecko/[0-9]{8})(?= |$)'
)
_BROWSER_OR_OS_MARKER = re.compile(
    r'\b(?:Mozilla|AppleWebKit|WebKit|XWeb|Gecko|KHTML|Blink|Trident|Presto|'
    r'Chrome|Chromium|CriOS|HeadlessChrome|Safari|Firefox|FxiOS|Edg|EdgA|EdgiOS|Edge|'
    r'MSIE|Opera|OPR|Electron|[a-z]*browser|'
    r'Windows|Win32|Win64|WOW64|Macintosh|macOS|Linux|X11|CrOS|Android|iOS|iPhone|iPad|iPod|'
    r'HarmonyOS|FreeBSD|OpenBSD|SunOS)\b', re.IGNORECASE,
)


def _office_matches(user_agent, owners):
    if not owners:
        return iter(())
    markers = '|'.join(re.escape(marker) for marker in owners)
    return re.finditer(rf'(?<![\w.-])(?a:{markers})(?![\w.-])', user_agent, re.IGNORECASE)


def _office_clients(user_agent, owners):
    return {owners[marker.group().lower()] for marker in _office_matches(user_agent, owners)}


def office_client_providers(user_agent: str) -> set[str]:
    return _office_clients(user_agent, office_client_marker_map())


def visible_login_providers(request, providers):
    """Filter links only. OAuth callbacks still use all configured providers."""
    from utils.oauth import OAuthFactory

    ua = request.META.get('HTTP_USER_AGENT', '')
    owners = office_client_marker_map()
    clients = _office_clients(ua, owners)
    restricted = set(owners.values())
    for name in providers:
        login = OAuthFactory.login_for(name)
        if login and login.client_markers:
            restricted.add(name)
            if any(re.search(r'(?<![\w.-])' + re.escape(marker) + r'(?![\w.-])', ua, re.I)
                   for marker in login.client_markers if marker):
                clients.add(name)
    return [name for name in providers if name not in restricted or clients == {name}]


def _office_session_ua(provider: str, user_agent: str | None, owners) -> tuple[str, str] | None:
    if not isinstance(user_agent, str) or '\r' in user_agent or '\n' in user_agent:
        return None
    markers = list(_office_matches(user_agent, owners))
    if len(markers) != 1:
        return None
    marker = markers[0]
    name = marker.group().lower()
    start = marker.start()
    if owners[name] != provider or not start or user_agent[start - 1] != ' ':
        return None

    prefix = user_agent[:start - 1]
    product, _, suffix = user_agent[start:].partition(' ')
    _, separator, version = product.partition('/')
    if not separator or not _OFFICE_VERSION.fullmatch(version) or not _BROWSER_CORE.match(prefix):
        return None
    if _BROWSER_OR_OS_MARKER.search(suffix):
        return None
    return prefix, product


def office_session_user_agent_matches(provider: str, previous: str | None, current: str) -> bool:
    """比对办公客户端的浏览器前缀和产品版本，允许尾部扩展变化。"""
    owners = office_client_marker_map()
    if provider not in owners.values():
        return False
    expected = _office_session_ua(provider, previous, owners)
    return expected is not None and expected == _office_session_ua(provider, current, owners)


def callback_entry(realm: str, provider: str, realm_count: int, provider_count: int) -> str | None:
    from utils.oauth import OAuthFactory

    login = OAuthFactory.login_for(provider)
    if (login and login.require_callback_entry) or realm_count > 1 or provider_count > 1:
        return f'{realm}.{provider}'
    return None


def build_callback_uri(origin: str, path: str, entry: str | None = None) -> str:
    query = '?' + urlencode({'entry': entry}) if entry is not None else ''
    return f'{origin}{path}{query}'


def saml_acs_url(origin: str, realm: str) -> str:
    from django.urls import reverse

    return origin + reverse('saml_acs', kwargs={'realm': realm})


def callback_urls(origin, path, realm, realm_count, providers):
    if not origin or not path:
        return {}
    from utils.oauth import OAuthFactory

    return {
        provider: (
            saml_acs_url(origin, realm)
            if getattr(OAuthFactory.login_for(provider), 'protocol', None) == 'saml'
            else build_callback_uri(origin, path, callback_entry(realm, provider, realm_count, len(providers)))
        )
        for provider in providers
    }


def callback_changes(before, after, *, realm=''):
    from utils.oauth import OAuthFactory

    return [
        {
            'realm': realm, 'provider': OAuthFactory.login_label(provider, admin=True),
            'before': before.get(provider, ''), 'after': after.get(provider, ''),
        }
        for provider in dict.fromkeys((*before, *after)) if before.get(provider) != after.get(provider)
    ]
