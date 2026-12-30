import re
from urllib.parse import urlencode


from utils.oauth.login import OFFICE_PROVIDERS

_OFFICE_MARKER = re.compile(r'(?<![\w.-])(wxwork|dingtalk|feishu|lark)(?![\w.-])', re.IGNORECASE)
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


def office_client_providers(user_agent: str) -> set[str]:
    return {OFFICE_PROVIDERS[marker.lower()] for marker in _OFFICE_MARKER.findall(user_agent)}


def visible_login_providers(request, providers):
    """Filter links only. OAuth callbacks still use all configured providers."""
    from utils.oauth import OAuthFactory

    ua = request.META.get('HTTP_USER_AGENT', '')
    clients = office_client_providers(ua)
    restricted = set(OFFICE_PROVIDERS.values())
    for name in providers:
        login = OAuthFactory.login_for(name)
        if login and login.client_markers and name not in OFFICE_PROVIDERS.values():
            restricted.add(name)
            if any(re.search(r'(?<![\w.-])' + re.escape(marker) + r'(?![\w.-])', ua, re.I)
                   for marker in login.client_markers if marker):
                clients.add(name)
    return [name for name in providers if name not in restricted or clients == {name}]


def _office_session_ua(provider: str, user_agent: str | None) -> tuple[str, str] | None:
    if not isinstance(user_agent, str) or '\r' in user_agent or '\n' in user_agent:
        return None
    markers = list(_OFFICE_MARKER.finditer(user_agent))
    if len(markers) != 1:
        return None
    marker = markers[0]
    name = marker.group().lower()
    start = marker.start()
    if OFFICE_PROVIDERS[name] != provider or not start or user_agent[start - 1] != ' ':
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
    if provider not in OFFICE_PROVIDERS.values():
        return False
    expected = _office_session_ua(provider, previous)
    return expected is not None and expected == _office_session_ua(provider, current)


def callback_entry(realm: str, provider: str, realm_count: int, provider_count: int) -> str | None:
    from utils.oauth import OAuthFactory

    login = OAuthFactory.login_for(provider)
    if (login and login.require_callback_entry) or realm_count > 1 or provider_count > 1:
        return f'{realm}.{provider}'
    return None


def build_callback_uri(origin: str, path: str, entry: str | None = None) -> str:
    query = '?' + urlencode({'entry': entry}) if entry is not None else ''
    return f'{origin}{path}{query}'


def callback_urls(origin, path, realm, realm_count, providers):
    if not origin or not path:
        return {}
    return {
        provider: build_callback_uri(origin, path, callback_entry(realm, provider, realm_count, len(providers)))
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
