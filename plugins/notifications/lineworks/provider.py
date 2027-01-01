import base64
import binascii
import re
from time import time
from urllib.parse import urlencode

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from apps.password_manager.office_notifications import OfficeMessageAdapter, OfficeMessageExtension

from apps.password_manager.office_message_providers._https import LINEWORKS_API_HOST, LINEWORKS_AUTH_HOST, RequestFailure, matches, request_json


_USER_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_CLIENT_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_ACCOUNT = re.compile(r'[A-Za-z0-9_.-]{1,128}@[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*')
_SECRET = re.compile(r'[\x21-\x7e]{1,1024}')
_TOKEN = re.compile(r'[A-Za-z0-9._~+/=-]{1,8192}')
_MESSAGE_ID = re.compile(r'[\x21-\x7e]{1,256}')
_SCOPES = 'bot user.read'
_DOMAIN_MAX = 2 ** 31 - 1
_BOT_MAX = 2 ** 63 - 1


def _load_private_key(value):
    if not isinstance(value, str) or len(value) > 8192:
        return None
    try:
        key = load_pem_private_key(base64.b64decode(value, validate=True), password=None)
    except (ValueError, TypeError, binascii.Error, UnsupportedAlgorithm):
        return None
    return key if isinstance(key, RSAPrivateKey) and key.key_size >= 2048 else None


def _access_token(client_id, client_secret, service_account, key):
    now = int(time())
    assertion = jwt.encode({'iss': client_id, 'sub': service_account, 'iat': now, 'exp': now + 300}, key,
                           algorithm='RS256')
    result = request_json(LINEWORKS_AUTH_HOST, '/oauth2/v2.0/token', form={
        'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer', 'assertion': assertion,
        'client_id': client_id, 'client_secret': client_secret, 'scope': _SCOPES,
    })
    token = result.get('access_token')
    token_type, scopes = result.get('token_type'), result.get('scope')
    if (not matches(_TOKEN, token) or not isinstance(token_type, str) or token_type.lower() != 'bearer'
            or not isinstance(scopes, str) or not set(_SCOPES.split()).issubset(re.split(r'[ ,]+', scopes))):
        raise RequestFailure('invalid_response')
    return token


def _bot_domain(bot, domain, token):
    params = {'count': 100}
    seen = set()
    for _ in range(10):
        result = request_json(LINEWORKS_API_HOST, f'/v1.0/bots/{bot}/domains?{urlencode(params)}', token=token)
        domains = result.get('domains')
        if not isinstance(domains, list):
            raise RequestFailure('invalid_response')
        if any(isinstance(item, dict) and type(item.get('domainId')) is int and item['domainId'] == domain
               for item in domains):
            return True
        metadata = result.get('responseMetaData')
        cursor = metadata.get('nextCursor') if isinstance(metadata, dict) else None
        if not cursor:
            return False
        if not matches(_TOKEN, cursor) or cursor in seen:
            raise RequestFailure('invalid_response')
        seen.add(cursor)
        params['cursor'] = cursor
    raise RequestFailure('invalid_response')


class LineWorksMessageAdapter(OfficeMessageAdapter):
    message_extension = OfficeMessageExtension(
        recipient_pattern=_USER_ID,
        field_validators={
            'client_id': lambda value: value == '' or matches(_CLIENT_ID, value),
            'service_account': lambda value: value == '' or matches(_ACCOUNT, value),
            'client_secret': lambda value: matches(_SECRET, value),
            'private_key_b64': lambda value: _load_private_key(value) is not None,
        },
    )

    def deliver(self, recipient, message):
        domain = self.credentials.get('domain_id')
        bot = self.credentials.get('bot_id')
        client_id = self.credentials.get('client_id')
        service_account = self.credentials.get('service_account')
        client_secret = self.credentials.get('client_secret')
        if (type(domain) is not int or not 1 <= domain <= _DOMAIN_MAX or type(bot) is not int
                or not 1 <= bot <= _BOT_MAX or not matches(_USER_ID, recipient) or not matches(_CLIENT_ID, client_id)
                or not matches(_ACCOUNT, service_account) or not matches(_SECRET, client_secret)):
            return 'failed', 'configuration'
        key = _load_private_key(self.credentials.get('private_key_b64'))
        if key is None:
            return 'failed', 'configuration'
        try:
            token = _access_token(client_id, client_secret, service_account, key)
            user = request_json(LINEWORKS_API_HOST, f'/v1.0/users/{recipient}', token=token)
            if (user.get('userId') != recipient or type(user.get('domainId')) is not int or user['domainId'] != domain
                    or any(user.get(flag) is True for flag in ('isPending', 'isSuspended', 'isDeleted'))):
                return 'failed', 'rejected'
            if not _bot_domain(bot, domain, token):
                return 'failed', 'rejected'
        except (ValueError, jwt.PyJWTError):
            return 'failed', 'configuration'
        except RequestFailure as failure:
            return failure.outcome()

        try:
            result = request_json(LINEWORKS_API_HOST, f'/v1.0/bots/{bot}/users/{recipient}/messages', token=token,
                                  data={'content': {'type': 'text', 'text': message}})
        except RequestFailure as failure:
            return failure.outcome(sending=True)
        return ('accepted', '') if matches(_MESSAGE_ID, result.get('messageId')) else ('unknown', 'invalid_response')
