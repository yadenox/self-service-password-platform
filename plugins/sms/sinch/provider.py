"""Sinch Conversation API SMS adapter."""

from functools import partial

from django.utils.dateparse import parse_datetime
from django.views.decorators.debug import sensitive_variables

from utils.sms.providers._network import (
    NetworkSMSProvider, RequestFailure, basic_authorization, matches, post_json,
)


_HOSTS = {
    'us': 'us.conversation.api.sinch.com',
    'eu': 'eu.conversation.api.sinch.com',
    'br': 'br.conversation.api.sinch.com',
}
_ID = partial(matches, r'[A-Za-z0-9_-]{1,128}')


@sensitive_variables('values', 'result', 'token')
def _access_token(values):
    try:
        result = post_json(
            'auth.sinch.com', '/oauth2/token',
            authorization=basic_authorization(values['key_id'], values['key_secret']),
            payload={'grant_type': 'client_credentials'}, expected=200, form=True,
        )
    except RequestFailure:
        # The SMS submission has not started.
        raise RequestFailure('failed') from None
    token = result.get('access_token')
    if (not matches(r'(?i:bearer)', result.get('token_type'))
            or not matches(r'[A-Za-z0-9._~+/-]{1,8192}={0,2}', token)):
        raise RequestFailure('failed')
    return token


class SinchSMSProvider(NetworkSMSProvider):
    provider_name = 'Sinch'
    provider_type = 'sinch'

    @sensitive_variables('number', 'text', 'values', 'result')
    def _submit(self, number, text, values, *, authentication):
        result = post_json(
            _HOSTS[values['region']], f"/v1/projects/{values['project_id']}/messages:send",
            authorization='Bearer ' + _access_token(values),
            payload={
                'app_id': values['app_id'],
                'recipient': {'identified_by': {'channel_identities': [{'channel': 'SMS', 'identity': number}]}},
                'message': {'text_message': {'text': text}},
                'channel_properties': {'SMS_SENDER': values['sender']},
                'channel_priority_order': ['SMS'],
                'processing_strategy': 'DISPATCH_ONLY',
                'message_content_type': 'CONTENT_NOTIFICATION',
            },
            expected=200,
        )
        message_id = result.get('message_id')
        accepted_time = result.get('accepted_time')
        try:
            accepted_at = parse_datetime(accepted_time) if isinstance(accepted_time, str) else None
        except ValueError:
            accepted_at = None
        if not _ID(message_id) or accepted_at is None or accepted_at.tzinfo is None:
            raise RequestFailure('unknown')
        return message_id
