"""Accept verification messages for a reserved test number in process memory."""

from collections import deque
from uuid import uuid4

from django.views.decorators.debug import sensitive_variables

from utils.sms.providers._network import NetworkSMSProvider, RequestFailure


class SequoiaRelayProvider(NetworkSMSProvider):
    provider_name = 'Sequoia Relay'
    provider_type = 'sequoia_relay'

    def __init__(self):
        super().__init__()
        self.deliveries = deque(maxlen=8)

    @sensitive_variables('number', 'text', 'values')
    def _submit(self, number, text, values, *, authentication):
        if not authentication or number != '+12025550123':
            raise RequestFailure('failed')
        receipt = f'sequoia-fixture-{uuid4().hex}'
        self.deliveries.append({'recipient': number, 'route': values['route'], 'text': text, 'id': receipt})
        return receipt
