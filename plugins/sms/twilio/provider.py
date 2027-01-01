"""Send SMS codes and notices through Twilio Programmable Messaging."""

import requests
from django.views.decorators.debug import sensitive_variables

from utils.sms.providers._network import NetworkSMSProvider, RequestFailure, matches


_URL = 'https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json'
_ACCEPTED_STATUSES = ('accepted', 'queued', 'sending', 'sent', 'delivered')
_REJECTED_STATUSES = ('failed', 'undelivered', 'canceled')


class TwilioSMSProvider(NetworkSMSProvider):
    provider_name = 'Twilio'
    provider_type = 'twilio'

    @sensitive_variables('number', 'text', 'values', 'response', 'message')
    def _submit(self, number, text, values, *, authentication):
        try:
            response = requests.post(
                _URL.format(account_sid=values['account_sid']),
                auth=(values['api_key_sid'], values['api_key_secret']),
                data={
                    'To': number,
                    'MessagingServiceSid': values['messaging_service_sid'],
                    'Body': text,
                },
                timeout=(3, 10),
                allow_redirects=False,
            )
            status = response.status_code
            if 400 <= status < 500 and status != 408:
                raise RequestFailure('failed')
            if status != 201:
                raise RequestFailure('unknown')
            message = response.json()
        except (requests.RequestException, ValueError):
            raise RequestFailure('unknown') from None
        if isinstance(message, dict) and matches(r'SM[0-9a-fA-F]{32}', message.get('sid')):
            if message.get('status') in _ACCEPTED_STATUSES and message.get('error_code') is None:
                return message['sid']
            if message.get('status') in _REJECTED_STATUSES:
                raise RequestFailure('failed')
        raise RequestFailure('unknown')
