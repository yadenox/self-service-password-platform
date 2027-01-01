"""Bird regional SMS API adapter."""

from django.views.decorators.debug import sensitive_variables

from utils.config.config_manager import ConfigurationError
from utils.sms.providers._network import NetworkSMSProvider, RequestFailure, matches, post_json


_HOSTS = {
    'us1': 'us1.platform.bird.com',
    'eu1': 'eu1.platform.bird.com',
}


class BirdSMSProvider(NetworkSMSProvider):
    provider_name = 'Bird'
    provider_type = 'bird'

    @staticmethod
    @sensitive_variables('values')
    def validate_values(path, values):
        if not values['api_key'].startswith(f"bk_{values['region']}_"):
            raise ConfigurationError(f'{path}.api_key', '请使用与 Bird 短信地域匹配的 API Key。')

    @sensitive_variables('number', 'text', 'values', 'result')
    def _submit(self, number, text, values, *, authentication):
        result = post_json(
            _HOSTS[values['region']], '/v1/sms/messages',
            authorization='Bearer ' + values['api_key'],
            payload={
                'from': values['sender'],
                'to': number,
                'text': text,
                'category': 'authentication' if authentication else 'transactional',
            },
            expected=202,
        )
        message_id = result.get('id')
        if (result.get('status') != 'accepted' or result.get('to') != number
                or not matches(r'sms_[A-Za-z0-9]{1,128}', message_id)):
            raise RequestFailure('unknown')
        return message_id
