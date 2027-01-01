import json
import re

from apps.password_manager.office_notifications import OfficeMessageAdapter, OfficeMessageExtension

from apps.password_manager.office_message_providers._https import LARK_HOST, RequestFailure, matches, request_json


_OPEN_ID = re.compile(r'ou_[A-Za-z0-9_-]{1,125}')
_TENANT_KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')
_APP_ID = re.compile(r'cli_[A-Za-z0-9]{1,60}')
_APP_SECRET = re.compile(r'[\x21-\x7e]{1,512}')
_ACCESS_TOKEN = re.compile(r't-[A-Za-z0-9._~+/=-]{1,4094}')
_MESSAGE_ID = re.compile(r'om_[A-Za-z0-9_-]{1,125}')
_MESSAGE_PENDING = 230049
_SEND_REJECTIONS = frozenset({230001, 230006, 230013, 230020, 230034, 230035, 230038, 230053})


def _lark_data(result):
    code = result.get('code')
    if type(code) is not int:
        raise RequestFailure('invalid_response')
    if code != 0:
        raise RequestFailure('rejected')
    data = result.get('data')
    if not isinstance(data, dict):
        raise RequestFailure('invalid_response')
    return data


def _tenant_token(app_id, secret, tenant_key):
    result = request_json(LARK_HOST, '/open-apis/auth/v3/tenant_access_token/internal', data={
        'app_id': app_id, 'app_secret': secret,
    })
    code = result.get('code')
    if type(code) is int and code != 0:
        raise RequestFailure('rejected')
    token = result.get('tenant_access_token')
    if type(code) is not int or not matches(_ACCESS_TOKEN, token):
        raise RequestFailure('invalid_response')

    result = request_json(LARK_HOST, '/open-apis/tenant/v2/tenant/query', token=token)
    tenant = _lark_data(result).get('tenant')
    if not isinstance(tenant, dict) or tenant.get('tenant_key') != tenant_key:
        raise RequestFailure('rejected')
    return token


class LarkSuiteMessageAdapter(OfficeMessageAdapter):
    message_extension = OfficeMessageExtension(
        recipient_pattern=_OPEN_ID,
        field_validators={
            'tenant_key': lambda value: value == '' or matches(_TENANT_KEY, value),
            'app_id': lambda value: value == '' or matches(_APP_ID, value),
            'app_secret': lambda value: matches(_APP_SECRET, value),
        },
    )

    def deliver(self, recipient, message):
        tenant = self.credentials.get('tenant_key')
        app_id = self.credentials.get('app_id')
        secret = self.credentials.get('app_secret')
        if (not matches(_OPEN_ID, recipient) or not matches(_TENANT_KEY, tenant)
                or not matches(_APP_ID, app_id) or not matches(_APP_SECRET, secret)):
            return 'failed', 'configuration'
        try:
            token = _tenant_token(app_id, secret, tenant)
        except RequestFailure as failure:
            return failure.outcome()

        try:
            result = request_json(LARK_HOST, '/open-apis/im/v1/messages?receive_id_type=open_id', token=token, data={
                'receive_id': recipient, 'msg_type': 'text', 'content': json.dumps({'text': message}, ensure_ascii=False),
            }, read_error_codes=True)
        except RequestFailure as failure:
            if failure.provider_code == _MESSAGE_PENDING:
                return 'unknown', 'transport'
            if failure.status == 400 and failure.provider_code is None:
                return 'unknown', 'invalid_response'
            return failure.outcome(sending=True)

        code = result.get('code')
        if type(code) is not int:
            return 'unknown', 'invalid_response'
        if code != 0:
            return ('failed', 'rejected') if code in _SEND_REJECTIONS else ('unknown', 'transport')
        data = result.get('data')
        if isinstance(data, dict) and matches(_MESSAGE_ID, data.get('message_id')):
            return 'accepted', ''
        return 'unknown', 'invalid_response'
