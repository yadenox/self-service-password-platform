import re
from urllib.parse import quote

from apps.password_manager.office_notifications import OfficeMessageAdapter, OfficeMessageExtension

from apps.password_manager.office_message_providers._https import WEBEX_HOST, RequestFailure, matches, request_json


_ID = re.compile(r'[A-Za-z0-9_-]{20,126}={0,2}')
_MESSAGE_ID = re.compile(r'[A-Za-z0-9_-]{20,510}={0,2}')
_TOKEN = re.compile(r'[A-Za-z0-9._~+/=-]{1,1024}')


class WebexMessageAdapter(OfficeMessageAdapter):
    message_extension = OfficeMessageExtension(
        recipient_pattern=_ID,
        field_validators={
            'org_id': lambda value: value == '' or matches(_ID, value),
            'bot_person_id': lambda value: value == '' or matches(_ID, value),
            'bot_token': lambda value: matches(_TOKEN, value),
        },
    )

    def deliver(self, recipient, message):
        org = self.credentials.get('org_id')
        bot = self.credentials.get('bot_person_id')
        token = self.credentials.get('bot_token')
        if (not all(matches(_ID, item) for item in (org, bot, recipient)) or recipient == bot
                or not matches(_TOKEN, token)):
            return 'failed', 'configuration'
        try:
            own = request_json(WEBEX_HOST, '/v1/people/me', token=token)
            if own.get('id') != bot or own.get('type') != 'bot':
                return 'failed', 'rejected'
            target = request_json(WEBEX_HOST, f'/v1/people/{quote(recipient, safe="")}', token=token)
            if (target.get('id') != recipient or target.get('orgId') != org or target.get('type') != 'person'
                    or target.get('invitePending') is True or target.get('loginEnabled') is False):
                return 'failed', 'rejected'
        except RequestFailure as failure:
            return failure.outcome()

        try:
            result = request_json(WEBEX_HOST, '/v1/messages', token=token, data={
                'toPersonId': recipient, 'text': message,
            })
        except RequestFailure as failure:
            return failure.outcome(sending=True)
        if result.get('roomType') == 'direct' and result.get('personId') == bot and matches(_MESSAGE_ID, result.get('id')):
            return 'accepted', ''
        return 'unknown', 'invalid_response'
