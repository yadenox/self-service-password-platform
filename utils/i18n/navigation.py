"""Return to the page that rendered the language selector using navigation parameters only."""

import re
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from django.conf import settings
from django.core import signing
from django.urls import NoReverseMatch, reverse
from django.utils.http import url_has_allowed_host_and_scheme


DESTINATION_SALT = 'sspp.language.destination'
_ENTRY_REALM = re.compile(r'[a-z0-9][a-z0-9_-]{0,62}').fullmatch
_CONFIG_GROUP = re.compile(r'[a-z0-9._-]{1,100}').fullmatch
_LOGIN_TARGETS = ('serviceCenter', 'security', 'history')
_NAVIGATION_PARAMETERS = {
    'index': {'realm': _ENTRY_REALM},
    'changePassword': {'realm': _ENTRY_REALM},
    'forgot_password': {'realm': _ENTRY_REALM},
    'recover': {'realm': _ENTRY_REALM, 'operation': ('reset', 'unlock').__contains__},
    'login': {
        'realm': _ENTRY_REALM,
        'method': ('directory', 'local').__contains__,
        'next': _LOGIN_TARGETS.__contains__,
    },
    'auth': {'realm': _ENTRY_REALM, 'next': (*_LOGIN_TARGETS, 'resetPassword', 'unlockAccount').__contains__},
    'messages': {'result': (
        'OPERATION_UNSUPPORTED', 'INVALID_STATE', 'INVALID_CODE', 'OAUTH_FAILED', 'EMPLOYEE_INACTIVE',
        'INVALID_IDENTITY', 'ACCOUNT_NOT_FOUND', 'OAUTH_ERROR', 'SESSION_EXPIRED',
    ).__contains__},
    'console_settings': {'group': _CONFIG_GROUP, 'mode': ('form', 'yaml', 'yaml-all').__contains__},
    'console_integrations': {'realm': _ENTRY_REALM},
}
_SENSITIVE_PARAMETERS = {
    'code', 'state', 'error', 'error_description', 'entry', 'iss', 'token', 'csrf',
    'access_token', 'activation_code', 'id_token', 'refresh_token', 'recovery_code',
}


def is_local_destination(destination):
    if not isinstance(destination, str) or not url_has_allowed_host_and_scheme(destination, allowed_hosts=()):
        return False
    path = unquote(urlsplit(destination).path)
    return path.startswith('/') and not path.startswith('//') and '\\' not in path


def page_destination(request):
    match = request.resolver_match
    if not match or request.method != 'GET' or not is_local_destination(request.path):
        return ''
    if _SENSITIVE_PARAMETERS.intersection(key.casefold() for key in request.GET):
        return ''

    query = {}
    for key, accepts in _NAVIGATION_PARAMETERS.get(match.url_name, {}).items():
        values = request.GET.getlist(key)
        if len(values) == 1 and accepts(values[0]):
            query[key] = values[0]
    current_page = request.path + ('?' + urlencode(query) if query else '')
    return signing.dumps(current_page, salt=DESTINATION_SALT)


def configuration_group_destination(destination, group):
    """Update a signed configuration form route with a registered module identifier."""
    if not getattr(settings, 'SSPP_FILE_CONFIG', False) or not _CONFIG_GROUP(group):
        return None
    parsed = urlsplit(destination)
    try:
        settings_path = reverse('console_settings')
    except NoReverseMatch:
        return None
    if parsed.path != settings_path or parse_qs(parsed.query).get('mode') != ['form']:
        return None

    from utils.config import get_config
    from utils.config.config_manager import ConfigurationError
    from utils.config.managed import _module_metadata, managed_fields

    try:
        fields = managed_fields(get_config())
    except ConfigurationError:
        return None
    if not any(_module_metadata(field)['module_id'] == group for field in fields):
        return None
    return settings_path + '?' + urlencode({'mode': 'form', 'group': group})
