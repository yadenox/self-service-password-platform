"""Shared dispatch and HTTPS transport for international SMS adapters."""

import base64
import http.client
import json
import re
from abc import abstractmethod
from contextlib import closing
from urllib.parse import urlencode

from django.utils.translation import gettext
from django.views.decorators.debug import sensitive_variables

from utils.config.config_manager import ConfigurationError
from utils.sms.base_provider import BaseSMSProvider
from utils.sms.phone_numbers import normalize_e164_mobile


_MAX_RESPONSE = 64 * 1024
_REJECTIONS = frozenset({400, 401, 402, 403, 404, 405, 413, 415, 422, 429})
_TRANSPORT_ERRORS = (OSError, http.client.HTTPException)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


@sensitive_variables('key', 'secret')
def basic_authorization(key, secret):
    return 'Basic ' + base64.b64encode(f'{key}:{secret}'.encode('ascii')).decode('ascii')


class RequestFailure(Exception):
    def __init__(self, outcome):
        super().__init__(outcome)
        self.outcome = outcome


@sensitive_variables('authorization', 'payload', 'raw', 'body', 'result', 'headers')
def post_json(host, path, *, authorization, payload, expected, form=False):
    headers = {'Authorization': authorization, 'Accept': 'application/json'}
    if form:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
        body = urlencode(payload).encode('ascii')
    else:
        headers['Content-Type'] = 'application/json'
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')

    # TLS verifies the provider host. HTTPSConnection neither follows redirects nor retries the request.
    with closing(http.client.HTTPSConnection(host, timeout=5)) as connection:
        try:
            connection.connect()
        except _TRANSPORT_ERRORS:
            raise RequestFailure('failed') from None
        try:
            connection.request('POST', path, body=body, headers=headers)
            with closing(connection.getresponse()) as response:
                if response.status != expected:
                    raise RequestFailure('failed' if response.status in _REJECTIONS else 'unknown')
                raw = response.read(_MAX_RESPONSE + 1)
        except _TRANSPORT_ERRORS:
            raise RequestFailure('unknown') from None

    if len(raw) > _MAX_RESPONSE:
        raise RequestFailure('unknown')
    try:
        result = json.loads(raw)
    except (ValueError, RecursionError):
        raise RequestFailure('unknown') from None
    if not isinstance(result, dict):
        raise RequestFailure('unknown')
    return result


class NetworkSMSProvider(BaseSMSProvider):
    def validate_config(self):
        self._settings()

    def _settings(self):
        return self.config_extension.validate(self.config, f'sms.{self.provider_type}', capability='verification')

    @abstractmethod
    def _submit(self, number, text, values, *, authentication):
        """Return the ID of a single accepted message or raise RequestFailure."""

    @sensitive_variables('mobile', 'text', 'number', 'values')
    def _send(self, mobile, text, *, authentication=False):
        number = normalize_e164_mobile(mobile)
        if number is None or text is None:
            return 'failed', ''
        try:
            values = self._settings()
            return 'sent', self._submit(number, text, values, authentication=authentication)
        except ConfigurationError:
            return 'failed', ''
        except RequestFailure as error:
            return error.outcome, ''

    @sensitive_variables('mobile', 'code')
    def send_verification_code(self, mobile, code, template_params=None):
        from utils.sms.notice_messages import verification_sms_body

        outcome, message_id = self._send(mobile, verification_sms_body(code), authentication=True)
        if outcome == 'sent':
            self._log_send_success()
            return True, message_id
        self._log_send_failure()
        return False, gettext('短信发送失败')

    @sensitive_variables('mobile')
    def send_expiry_notice(self, mobile, *, template_id, expires_at):
        from utils.sms.notice_messages import expiry_sms_body

        outcome, _ = self._send(mobile, expiry_sms_body(template_id, expires_at))
        return outcome

    @sensitive_variables('mobile')
    def send_contact_notice(self, mobile, *, template_id, operation):
        from utils.sms.notice_messages import contact_notice_sms_body

        if template_id != 'contact_notice':
            return False
        outcome, _ = self._send(mobile, contact_notice_sms_body(operation))
        return outcome == 'sent'

    def query_send_status(self, message_id):
        return False, gettext('不支持状态查询')
