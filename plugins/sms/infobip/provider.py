"""Infobip SMS API v3 adapter."""

from django.views.decorators.debug import sensitive_variables

from utils.sms.providers._network import NetworkSMSProvider, RequestFailure, matches, post_json


_ACCEPTED = {
    (1, 'PENDING', 3, 'PENDING_WAITING_DELIVERY'),
    (1, 'PENDING', 7, 'PENDING_ENROUTE'),
    (1, 'PENDING', 26, 'PENDING_ACCEPTED'),
    (3, 'DELIVERED', 2, 'DELIVERED_TO_OPERATOR'),
    (3, 'DELIVERED', 5, 'DELIVERED_TO_HANDSET'),
}


class InfobipSMSProvider(NetworkSMSProvider):
    provider_name = 'Infobip'
    provider_type = 'infobip'

    @sensitive_variables('number', 'text', 'values', 'result', 'message', 'messages', 'destination', 'status')
    def _submit(self, number, text, values, *, authentication):
        destination = number[1:]
        result = post_json(
            values['api_host'], '/sms/3/messages',
            authorization='App ' + values['api_key'],
            payload={'messages': [{
                'sender': values['sender'].removeprefix('+'),
                'destinations': [{'to': destination}],
                'content': {'text': text},
            }]},
            expected=200,
        )
        messages = result.get('messages')
        if not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], dict):
            raise RequestFailure('unknown')
        message = messages[0]
        status = message.get('status')
        if message.get('destination') not in (destination, number) or not isinstance(status, dict):
            raise RequestFailure('unknown')
        group_id, group_name, status_id, status_name = (
            status.get('groupId'), status.get('groupName'), status.get('id'), status.get('name'),
        )
        if type(group_id) is not int or type(status_id) is not int or not all(
            isinstance(value, str) for value in (group_name, status_name)
        ):
            raise RequestFailure('unknown')
        if (group_id == 5 and group_name == 'REJECTED'
                and matches(r'REJECTED_[A-Z0-9_]+', status_name)):
            raise RequestFailure('failed')
        message_id = message.get('messageId')
        if ((group_id, group_name, status_id, status_name) not in _ACCEPTED
                or not matches(r'[A-Za-z0-9_-]{1,128}', message_id)):
            raise RequestFailure('unknown')
        return message_id
