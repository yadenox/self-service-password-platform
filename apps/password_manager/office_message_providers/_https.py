import http.client
import json
import re
from contextlib import closing
from urllib.parse import urlencode, urlsplit


SLACK_HOST = 'slack.com'
ENTRA_HOST = 'login.microsoftonline.com'
TEAMS_HOST = 'smba.trafficmanager.net'
GOOGLE_OAUTH_HOST = 'oauth2.googleapis.com'
GOOGLE_CHAT_HOST = 'chat.googleapis.com'
LARK_HOST = 'open.larksuite.com'
LINEWORKS_AUTH_HOST = 'auth.worksmobile.com'
LINEWORKS_API_HOST = 'www.worksapis.com'
WEBEX_HOST = 'webexapis.com'
WHATSAPP_HOST = 'graph.facebook.com'
_HOSTS = frozenset({SLACK_HOST, ENTRA_HOST, TEAMS_HOST, GOOGLE_OAUTH_HOST, GOOGLE_CHAT_HOST, LARK_HOST,
                    LINEWORKS_AUTH_HOST, LINEWORKS_API_HOST, WEBEX_HOST, WHATSAPP_HOST})
_TIMEOUT = 5
_MAX_RESPONSE = 64 * 1024
_HTTP_ERRORS = (OSError, http.client.HTTPException)
_DNS_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
_SITE_PATH = re.compile(r'(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)*/?')


class RequestFailure(Exception):
    def __init__(self, code, *, uncertain=False, status=None, provider_code=None):
        super().__init__(code)
        self.code = code
        self.uncertain = uncertain
        self.status = status
        self.provider_code = provider_code

    def outcome(self, *, sending=False):
        return ('unknown' if sending and self.uncertain else 'failed', self.code)


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def mattermost_endpoint(value):
    if not isinstance(value, str) or len(value) > 512 or any(not 33 <= ord(ch) <= 126 for ch in value):
        return None
    if not value.startswith('https://') or any(ch in value for ch in ('\\', '?', '#')):
        return None
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:
        return None
    if (not host or not all(matches(_DNS_LABEL, label) for label in host.split('.')) or port == 0
            or url.username is not None or url.password is not None or not matches(_SITE_PATH, url.path)
            or url.netloc.endswith(':')):
        return None
    return f'{host}:{port}' if port else host, url.path.rstrip('/')


def mattermost_json(server_url, path, *, token, data=None, response_type=dict):
    endpoint = mattermost_endpoint(server_url)
    if endpoint is None or not path.startswith('/api/v4/'):
        raise RequestFailure('configuration')
    host, prefix = endpoint
    return _request_json(host, prefix + path, token=token, data=data, response_type=response_type)


def request_json(host, path, *, token=None, data=None, form=None, read_error_codes=False):
    if host not in _HOSTS:
        raise RequestFailure('configuration')
    return _request_json(host, path, token=token, data=data, form=form, read_error_codes=read_error_codes)


def _read_json(response, response_type):
    raw = response.read(_MAX_RESPONSE + 1)
    if len(raw) > _MAX_RESPONSE:
        raise RequestFailure('invalid_response', uncertain=True)
    try:
        result = json.loads(raw)
    except (ValueError, RecursionError):
        raise RequestFailure('invalid_response', uncertain=True) from None
    if not isinstance(result, response_type):
        raise RequestFailure('invalid_response', uncertain=True)
    return result


def _request_json(host, path, *, token=None, data=None, form=None, response_type=dict, read_error_codes=False):
    if not path.startswith('/') or path.startswith('//'):
        raise RequestFailure('configuration')

    headers = {'Accept': 'application/json'}
    body = None
    if data is not None:
        headers['Content-Type'] = 'application/json; charset=utf-8'
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
    elif form is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
        body = urlencode(form).encode('ascii')
    if token is not None:
        headers['Authorization'] = f'Bearer {token}'

    # HTTPSConnection uses TLS verification and neither follows redirects nor uses environment proxies.
    with closing(http.client.HTTPSConnection(host, timeout=_TIMEOUT)) as connection:
        try:
            connection.connect()
        except _HTTP_ERRORS:
            raise RequestFailure('transport') from None
        try:
            connection.request('GET' if body is None else 'POST', path, body=body, headers=headers)
            with closing(connection.getresponse()) as response:
                status = response.status
                if not 200 <= status < 300:
                    rejected = 400 <= status < 500 and status != 408
                    provider_code = None
                    if status == 400 and read_error_codes:
                        try:
                            code = _read_json(response, dict).get('code')
                            provider_code = code if type(code) is int else None
                        except (RequestFailure, *_HTTP_ERRORS):
                            pass
                    raise RequestFailure('rejected' if rejected else 'transport', uncertain=not rejected,
                                         status=status, provider_code=provider_code)
                return _read_json(response, response_type)
        except _HTTP_ERRORS:
            raise RequestFailure('transport', uncertain=True) from None
