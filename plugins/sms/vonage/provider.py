"""Vonage Messages API v1 adapter."""

from django.views.decorators.debug import sensitive_variables

from utils.sms.providers._network import (
    NetworkSMSProvider, RequestFailure, basic_authorization, matches, post_json,
)


_HOSTS = {
    'global': 'api.nexmo.com',
    'eu': 'api-eu.nexmo.com',
    'us': 'api-us.nexmo.com',
    'ap': 'api-ap.nexmo.com',
}


class VonageSMSProvider(NetworkSMSProvider):
    provider_name = 'Vonage'
    provider_type = 'vonage'

    @sensitive_variables('number', 'text', 'values', 'result')
    def _submit(self, number, text, values, *, authentication):
        result = post_json(
            _HOSTS[values['region']], '/v1/messages',
            authorization=basic_authorization(values['api_key'], values['api_secret']),
            payload={
                'channel': 'sms',
                'message_type': 'text',
                'from': values['sender'].removeprefix('+'),
                'to': number[1:],
                'text': text,
            },
            expected=202,
        )
        message_id = result.get('message_uuid')
        if not matches(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', message_id):
            raise RequestFailure('unknown')
        return message_id
