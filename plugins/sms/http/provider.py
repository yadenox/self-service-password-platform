"""Submit SMS messages to a deployment-authorized HTTPS gateway."""

import base64
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
from contextlib import closing
from urllib.parse import urlencode, urlsplit

from django.utils.translation import gettext
from django.views.decorators.debug import sensitive_variables

from utils.config.config_manager import ConfigurationError
from utils.config.sms_provider_contracts import sms_provider_values
from utils.sms.base_provider import BaseSMSProvider
from utils.sms.notice_messages import contact_notice_sms_body, expiry_sms_body, verification_sms_body
from utils.sms.phone_numbers import normalize_e164_mobile


_SECTION = 'sms.http'
_ENV_PREFIX = 'SSPP_SMS_HTTP_'
_TIMEOUT = 5
_MAX_RESPONSE = 64 * 1024
_HTTP_ERRORS = (OSError, http.client.HTTPException)
_LABEL = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?')
_FIELD_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,63}')
_VARIABLE_FIELDS = {
    'recipient_field': 'recipient',
    'message_field': 'message',
    'code_field': 'code',
    'kind_field': 'kind',
    'expires_at_field': 'expires_at',
    'operation_field': 'operation',
}
_PRIVATE = tuple(map(ipaddress.ip_network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7')))
_BLOCKED = tuple(map(ipaddress.ip_network, (
    '168.63.129.16/32', 'fd00:ec2::254/128', '64:ff9b::/96', '64:ff9b:1::/48', '2001::/32', '2002::/16',
)))


def _endpoint(value):
    if (not isinstance(value, str) or not re.fullmatch(r'[!-~]{1,2048}', value)
            or any(char in value for char in '\\?#')):
        return None
    try:
        parts = urlsplit(value)
        host, port, path = parts.hostname, parts.port, parts.path or '/'
    except ValueError:
        return None
    if (parts.scheme != 'https' or not host or '%' in host or parts.username is not None or port == 0
            or not path.startswith('/') or path.startswith('//')):
        return None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if len(host) > 253 or any(not _LABEL.fullmatch(label) for label in host.split('.')):
            return None
        if host == 'localhost' or host.endswith('.localhost'):
            return None
    expected = f'[{host}]' if ':' in host else host
    if port is not None:
        expected = f'{expected}:{port}'
    if parts.netloc.lower() != expected:
        return None
    return host, port or 443, path


def _is_endpoint(value):
    return _endpoint(value) is not None


def _field_name(value):
    return isinstance(value, str) and _FIELD_NAME.fullmatch(value) is not None


def _success_value(value):
    try:
        result = json.loads(value)
    except (ValueError, RecursionError):
        return False
    return type(result) in (bool, int, str)


def _static_fields(value):
    return isinstance(value, dict) and len(value) <= 24 and all(
        _field_name(key) and (type(item) in (int, bool) or isinstance(item, str) and len(item) <= 1024)
        for key, item in value.items()
    )


def _config_error(path):
    return ConfigurationError(path, '检查 HTTP 短信网关的部署配置。')


@sensitive_variables()
def _validate_destination(path, values):
    destination = _endpoint(values.get('endpoint'))
    if destination is None:
        raise _config_error(f'{path}.endpoint')
    host = destination[0]
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    allow_private = values['allow_private']
    if literal is not None and not _allowed_address(literal, allow_private):
        raise _config_error(f'{path}.endpoint')

    mode = values['auth_mode']
    if mode != 'none':
        if _endpoint(values['auth_endpoint']) != destination:
            raise _config_error(f'{path}.auth_endpoint')
        if not values.get('auth_secret'):
            raise _config_error(f'{path}.auth_secret')
        if mode == 'basic' and not values['auth_username']:
            raise _config_error(f'{path}.auth_username')
    field_names = [values[name] for name in _VARIABLE_FIELDS if values[name]]
    if len(field_names) != len(set(field_names)) or values['static_fields'].keys() & set(field_names):
        raise _config_error(f'{path}.static_fields')
    return destination


@sensitive_variables()
def _settings(config, path, *, check_deployment=False):
    values = sms_provider_values(config, 'http', path=path)
    destination = _validate_destination(path, values)

    if check_deployment:
        mode = values['auth_mode']
        # The raw YAML editor can insert arbitrary fields, so authorize the endpoint
        # against the independent deployment environment immediately before sending.
        if _endpoint(os.environ.get(_ENV_PREFIX + 'ENDPOINT')) != destination:
            raise _config_error(f'{path}.endpoint')
        if values['allow_private'] and os.environ.get(_ENV_PREFIX + 'ALLOW_PRIVATE', '').lower() not in ('true', '1'):
            raise _config_error(f'{path}.allow_private')
        if mode != os.environ.get(_ENV_PREFIX + 'AUTH_MODE', 'none'):
            raise _config_error(f'{path}.auth_mode')
        if mode != 'none' and _endpoint(os.environ.get(_ENV_PREFIX + 'AUTH_ENDPOINT')) != destination:
            raise _config_error(f'{path}.auth_endpoint')
        if mode != 'none' and values['auth_secret'] != os.environ.get(_ENV_PREFIX + 'AUTH_SECRET'):
            raise _config_error(f'{path}.auth_secret')
        if mode == 'basic' and values['auth_username'] != os.environ.get(_ENV_PREFIX + 'AUTH_USERNAME'):
            raise _config_error(f'{path}.auth_username')
    return destination, values


def _allowed_address(address, allow_private):
    if (address.is_multicast or address.is_loopback or address.is_link_local or address.is_unspecified
            or any(address in network for network in _BLOCKED)):
        return False
    if isinstance(address, ipaddress.IPv6Address) and (address.ipv4_mapped is not None or address.is_site_local):
        return False
    if allow_private and any(address in network for network in _PRIVATE):
        return True
    return address.is_global and not address.is_reserved


def _addresses(host, port, allow_private):
    answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    addresses = list(dict.fromkeys((family, sockaddr) for family, _, _, _, sockaddr in answers))
    if not addresses or any(
        not _allowed_address(ipaddress.ip_address(sockaddr[0]), allow_private)
        or family == socket.AF_INET6 and sockaddr[3]
        for family, sockaddr in addresses
    ):
        raise OSError('Gateway address not permitted')
    return addresses


class _GatewayConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, *, allow_private):
        self._tls_context = ssl.create_default_context()
        super().__init__(host, port, timeout=_TIMEOUT, context=self._tls_context)
        self._allow_private = allow_private

    def connect(self):
        # Connect to the checked numeric address. TLS still verifies the configured hostname.
        for family, address in _addresses(self.host, self.port, self._allow_private):
            with socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP) as raw:
                raw.settimeout(self.timeout)
                try:
                    raw.connect(address)
                    self.sock = self._tls_context.wrap_socket(raw, server_hostname=self.host)
                except OSError:
                    continue
            return
        raise OSError('Unable to connect to the SMS gateway')


@sensitive_variables()
def _payload(settings, variables):
    data = dict(settings['static_fields'])
    data.update({
        settings[field]: variables[key]
        for field, key in _VARIABLE_FIELDS.items()
        if settings[field] and key in variables
    })
    headers = {'Accept': 'application/json'}
    if settings['format'] == 'json':
        headers['Content-Type'] = 'application/json; charset=utf-8'
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
    else:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
        form = {key: str(value).lower() if type(value) is bool else value for key, value in data.items()}
        body = urlencode(form).encode('ascii')
    mode, secret = settings['auth_mode'], settings.get('auth_secret')
    if mode == 'bearer':
        headers['Authorization'] = f'Bearer {secret}'
    elif mode == 'basic':
        credential = f"{settings['auth_username']}:{secret}".encode('ascii')
        headers['Authorization'] = 'Basic ' + base64.b64encode(credential).decode('ascii')
    elif mode == 'api_key':
        headers['X-API-Key'] = secret
    return body, headers


@sensitive_variables()
def _response_outcome(response, settings):
    if response.status != settings['success_status']:
        return 'failed' if 400 <= response.status < 500 and response.status != 408 else 'unknown'
    if not settings['success_field']:
        return 'sent'
    raw = response.read(_MAX_RESPONSE + 1)
    if len(raw) > _MAX_RESPONSE:
        return 'unknown'
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return 'unknown'
    for field in settings['success_field'].split('.'):
        if not isinstance(value, dict) or field not in value:
            return 'unknown'
        value = value[field]
    expected = json.loads(settings['success_value'])
    if type(value) is not type(expected):
        return 'unknown'
    return 'sent' if value == expected else 'failed'


class HTTPSMSProvider(BaseSMSProvider):
    provider_type = 'http'
    provider_name = 'HTTP SMS'
    validate_values = staticmethod(_validate_destination)
    field_validators = {
        'endpoint': _is_endpoint,
        'auth_endpoint': lambda value: value == '' or _is_endpoint(value),
        'static_fields': _static_fields,
        'success_value': _success_value,
    }

    def validate_config(self):
        _settings(self.config, _SECTION)

    @sensitive_variables()
    def _send(self, mobile, message, **variables):
        number = normalize_e164_mobile(mobile)
        if not number or not message:
            return 'failed'
        try:
            (host, port, path), settings = _settings(self.config, _SECTION, check_deployment=True)
            body, headers = _payload(settings, {**variables, 'recipient': number, 'message': message})
        except (ConfigurationError, ValueError, UnicodeError):
            return 'failed'

        # http.client never follows redirects or reads the proxy environment.
        with closing(_GatewayConnection(host, port, allow_private=settings['allow_private'])) as connection:
            try:
                connection.connect()
            except _HTTP_ERRORS:
                return 'failed'
            try:
                connection.request('POST', path, body=body, headers=headers)
                with closing(connection.getresponse()) as response:
                    return _response_outcome(response, settings)
            except _HTTP_ERRORS:
                return 'unknown'

    @sensitive_variables()
    def send_verification_code(self, mobile, code, template_params=None, *, template_id=None):
        outcome = self._send(mobile, verification_sms_body(code), code=code, kind='verification')
        if outcome == 'sent':
            self._log_send_success()
            return True, ''
        self._log_send_failure()
        return False, gettext('短信发送失败')

    @sensitive_variables()
    def send_expiry_notice(self, mobile, *, template_id, expires_at):
        return self._send(mobile, expiry_sms_body(template_id, expires_at), kind=template_id, expires_at=expires_at)

    @sensitive_variables()
    def send_contact_notice(self, mobile, *, template_id, operation):
        if template_id != 'contact_notice':
            return False
        return self._send(mobile, contact_notice_sms_body(operation), kind=template_id, operation=operation) == 'sent'

    def query_send_status(self, message_id):
        return False, gettext('不支持状态查询')
