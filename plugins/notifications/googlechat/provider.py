import json
import re
from time import time
from urllib.parse import urlencode

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from apps.password_manager.office_notifications import OfficeMessageAdapter, OfficeMessageExtension

from apps.password_manager.office_message_providers._https import GOOGLE_CHAT_HOST, GOOGLE_OAUTH_HOST, RequestFailure, matches, request_json


_USER_ID = re.compile(r'[0-9]{1,32}')
_DOMAIN_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_SERVICE_ACCOUNT = re.compile(r'[a-z0-9][a-z0-9-]{0,62}@[a-z0-9][a-z0-9-]{0,62}\.iam\.gserviceaccount\.com')
_KEY_ID = re.compile(r'[A-Fa-f0-9]{1,128}')
_SPACE = re.compile(r'spaces/[A-Za-z0-9_-]{1,128}')
_MESSAGE_ID = re.compile(r'[A-Za-z0-9_.-]{1,256}')
_ACCESS_TOKEN = re.compile(r'[A-Za-z0-9._~+/=-]{1,8192}')
_MAX_KEY_LENGTH = 8192
_SCOPE = 'https://www.googleapis.com/auth/chat.bot'
_TOKEN_AUDIENCE = f'https://{GOOGLE_OAUTH_HOST}/token'


def _service_account_key(value):
    if not isinstance(value, str) or not 0 < len(value) <= _MAX_KEY_LENGTH:
        return None
    try:
        info = json.loads(value)
    except (ValueError, RecursionError):
        return None
    if not isinstance(info, dict) or info.get('type') != 'service_account':
        return None
    pem = info.get('private_key')
    if (not matches(_SERVICE_ACCOUNT, info.get('client_email')) or not matches(_KEY_ID, info.get('private_key_id'))
            or not isinstance(pem, str) or not pem.startswith('-----BEGIN PRIVATE KEY-----\n')):
        return None
    return info


def _access_token(email, key_info):
    try:
        key = load_pem_private_key(key_info['private_key'].encode('ascii'), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise RequestFailure('configuration') from None
    if not isinstance(key, RSAPrivateKey) or key.key_size < 2048:
        raise RequestFailure('configuration')

    now = int(time())
    assertion = jwt.encode({'iss': email, 'aud': _TOKEN_AUDIENCE, 'scope': _SCOPE, 'iat': now, 'exp': now + 300},
                           key, algorithm='RS256', headers={'kid': key_info['private_key_id']})
    result = request_json(GOOGLE_OAUTH_HOST, '/token', form={
        'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer', 'assertion': assertion,
    })
    token = result.get('access_token')
    token_type = result.get('token_type')
    if not isinstance(token_type, str) or token_type.lower() != 'bearer' or not matches(_ACCESS_TOKEN, token):
        raise RequestFailure('invalid_response')
    return token


def _personal_space(recipient, domain_id, token):
    user = f'users/{recipient}'
    query = urlencode({'name': user})
    space = request_json(GOOGLE_CHAT_HOST, f'/v1/spaces:findDirectMessage?{query}', token=token)
    name = space.get('name')
    if not matches(_SPACE, name) or space.get('spaceType') != 'DIRECT_MESSAGE' or space.get('singleUserBotDm') is not True:
        raise RequestFailure('rejected')

    # With app authentication, spaces.members.list excludes the calling Chat app.
    result = request_json(GOOGLE_CHAT_HOST, f'/v1/{name}/members?pageSize=2', token=token)
    memberships = result.get('memberships')
    if not isinstance(memberships, list) or len(memberships) != 1 or result.get('nextPageToken'):
        raise RequestFailure('rejected')
    membership = memberships[0]
    member = membership.get('member') if isinstance(membership, dict) else None
    if (not isinstance(member, dict) or membership.get('state') != 'JOINED' or member.get('type') != 'HUMAN'
            or member.get('isAnonymous') is True or member.get('name') != user or member.get('domainId') != domain_id):
        raise RequestFailure('rejected')
    return name


class GoogleChatMessageAdapter(OfficeMessageAdapter):
    message_extension = OfficeMessageExtension(
        recipient_pattern=_USER_ID,
        field_validators={
            'workspace_domain_id': lambda value: value == '' or matches(_DOMAIN_ID, value),
            'service_account_email': lambda value: value == '' or matches(_SERVICE_ACCOUNT, value),
            'service_account_key': lambda value: _service_account_key(value) is not None,
        },
    )

    def deliver(self, recipient, message):
        email = self.credentials.get('service_account_email')
        domain_id = self.credentials.get('workspace_domain_id')
        key_info = _service_account_key(self.credentials.get('service_account_key'))
        if (not matches(_USER_ID, recipient) or not matches(_DOMAIN_ID, domain_id)
                or not key_info or key_info['client_email'] != email):
            return 'failed', 'configuration'
        try:
            token = _access_token(email, key_info)
            space = _personal_space(recipient, domain_id, token)
        except RequestFailure as failure:
            return failure.outcome()

        try:
            result = request_json(GOOGLE_CHAT_HOST, f'/v1/{space}/messages', token=token, data={'text': message})
        except RequestFailure as failure:
            return failure.outcome(sending=True)
        name = result.get('name')
        prefix = f'{space}/messages/'
        if isinstance(name, str) and name.startswith(prefix) and matches(_MESSAGE_ID, name[len(prefix):]):
            return 'accepted', ''
        return 'unknown', 'invalid_response'
