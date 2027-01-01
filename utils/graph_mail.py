"""Django email transport for one Exchange Online mailbox in Microsoft Graph."""

import base64
import http.client
import json
import logging
import re
import time
from contextlib import closing
from threading import Lock
from urllib.parse import quote, urlencode

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend
from django.views.decorators.debug import sensitive_variables


GRAPH_BACKEND = 'utils.graph_mail.EmailBackend'
_IDENTITY_HOST = 'login.microsoftonline.com'
_GRAPH_HOST = 'graph.microsoft.com'
_TIMEOUT = 5
_MAX_TOKEN_RESPONSE = 64 * 1024
_MAX_RETRY_DELAY = 2
_HTTP_ERRORS = (OSError, http.client.HTTPException)
_BEARER = re.compile(r'[A-Za-z0-9._~+/-]+={0,2}')
_token_lock = Lock()
_token_cache = None
logger = logging.getLogger(__name__)


class GraphMailError(OSError):
    def __init__(self, code, *, uncertain=False, status=None):
        super().__init__(code)
        self.code = code
        self.uncertain = uncertain
        self.status = status


@sensitive_variables()
def _post(host, path, body, content_type, *, token=None):
    headers = {'Content-Type': content_type}
    if token is not None:
        headers['Authorization'] = f'Bearer {token}'
    # A direct HTTPS connection validates TLS and cannot follow HTTP redirects.
    with closing(http.client.HTTPSConnection(host, timeout=_TIMEOUT)) as connection:
        try:
            connection.connect()
        except _HTTP_ERRORS:
            raise GraphMailError('transport') from None
        try:
            connection.request('POST', path, body=body, headers=headers)
            with closing(connection.getresponse()) as response:
                result = response.read(_MAX_TOKEN_RESPONSE + 1) if token is None and response.status == 200 else b''
                return response.status, response.getheader('Retry-After'), result
        except _HTTP_ERRORS:
            raise GraphMailError('transport', uncertain=token is not None) from None


@sensitive_variables()
def _access_token(credentials, *, rejected_token=None):
    global _token_cache
    tenant, app, secret = credentials
    with _token_lock:
        if _token_cache is not None:
            cached_credentials, token, deadline = _token_cache
            if cached_credentials == credentials and token != rejected_token and time.monotonic() < deadline:
                return token
        _token_cache = None

        requested = time.monotonic()
        status, _, result = _post(
            _IDENTITY_HOST, f'/{tenant}/oauth2/v2.0/token',
            urlencode({'client_id': app, 'client_secret': secret, 'grant_type': 'client_credentials',
                       'scope': f'https://{_GRAPH_HOST}/.default'}).encode('ascii'),
            'application/x-www-form-urlencoded',
        )
        if status != 200:
            raise GraphMailError('rejected', status=status)
        try:
            response = json.loads(result) if len(result) <= _MAX_TOKEN_RESPONSE else None
        except (ValueError, RecursionError):
            response = None
        if not isinstance(response, dict):
            raise GraphMailError('invalid_response')
        token = response.get('access_token')
        lifetime = response.get('expires_in')
        scheme = response.get('token_type')
        if (not isinstance(token, str) or not _BEARER.fullmatch(token)
                or type(lifetime) is not int or lifetime < 1 or not isinstance(scheme, str)
                or scheme.casefold() != 'bearer'):
            raise GraphMailError('invalid_response')
        _token_cache = credentials, token, requested + min(lifetime, 86400) - 60
        return token


@sensitive_variables()
def _send(sender, body, credentials):
    token = _access_token(credentials)
    path = f'/v1.0/users/{quote(sender, safe="")}/sendMail'
    refreshed = False
    throttled = False
    while True:
        status, retry_after, _ = _post(_GRAPH_HOST, path, body, 'text/plain', token=token)
        if status == 202:
            return
        if status == 401 and not refreshed:
            token = _access_token(credentials, rejected_token=token)
            refreshed = True
            continue
        if status == 429 and not throttled:
            if retry_after is None:
                retry_after = '1'
            if re.fullmatch(r'[0-9]{1,3}', retry_after) and int(retry_after) <= _MAX_RETRY_DELAY:
                time.sleep(max(1, int(retry_after)))
                throttled = True
                continue
        if 400 <= status < 500 and status != 408:
            raise GraphMailError('rejected', status=status)
        raise GraphMailError('ambiguous', uncertain=True, status=status)


@sensitive_variables()
def _encoded_message(message, sender):
    try:
        mime = message.message()
        if ([header.casefold() for header in mime.get_all('From', [])] != [sender.casefold()]
                or any(name.lower().startswith('resent-') for name in mime.keys())
                or mime.get_all('Sender') or mime.get_all('Bcc')):
            raise GraphMailError('configuration')
        if message.bcc:
            mime['Bcc'] = ', '.join(message.bcc)
        return base64.b64encode(mime.as_bytes(linesep='\r\n'))
    except (TypeError, ValueError):
        raise GraphMailError('configuration') from None


class EmailBackend(BaseEmailBackend):
    @sensitive_variables()
    def send_messages(self, email_messages):
        if not email_messages:
            return 0
        sent = 0
        for message in email_messages:
            if not message.recipients():
                continue
            try:
                if settings.DEBUG or getattr(settings, 'MOCK_ENABLED', False):
                    raise GraphMailError('configuration')
                sender = getattr(settings, 'SSPP_GRAPH_SENDER', '')
                credentials = tuple(getattr(settings, name, '') for name in (
                    'SSPP_GRAPH_TENANT_ID', 'SSPP_GRAPH_CLIENT_ID', 'SSPP_GRAPH_CLIENT_SECRET',
                ))
                if not sender or not all(credentials):
                    raise GraphMailError('configuration')
                _send(sender, _encoded_message(message, sender), credentials)
            except GraphMailError as error:
                logger.warning('Microsoft Graph mail submission failed (%s, status=%s)', error.code, error.status)
                if not self.fail_silently:
                    raise
            else:
                sent += 1
        return sent
