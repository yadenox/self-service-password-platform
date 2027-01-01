"""Deliver transactional SMS through AWS End User Messaging SMS."""

import logging
from contextlib import closing
from functools import lru_cache

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from botocore.parsers import ResponseParserError
from botocore.session import get_session
from django.views.decorators.debug import sensitive_variables

from utils.config.config_manager import ConfigurationError
from utils.sms.providers._network import _REJECTIONS, NetworkSMSProvider, RequestFailure, matches


_SERVICE = 'pinpoint-sms-voice-v2'
_CLIENT_CONFIG = Config(
    connect_timeout=3, read_timeout=10, retries={'mode': 'standard', 'total_max_attempts': 1},
    ignore_configured_endpoint_urls=True, proxies={}, signature_version='v4',
)
# Botocore debug traces include signed headers and message bodies.
logging.getLogger('botocore').setLevel(logging.WARNING)


@lru_cache(maxsize=1)
def _regions():
    session = get_session()
    return frozenset(session.get_available_regions(_SERVICE)) | frozenset(
        session.get_available_regions(_SERVICE, partition_name='aws-us-gov'),
    )


def _valid_region(value):
    return value in _regions()


class AWSSMSProvider(NetworkSMSProvider):
    provider_name = 'AWS End User Messaging SMS'
    provider_type = 'aws'
    field_validators = {'region': _valid_region}

    @staticmethod
    @sensitive_variables('values')
    def validate_values(path, values):
        if values['access_key_id'].startswith('ASIA') != bool(values.get('session_token')):
            raise ConfigurationError(f'{path}.session_token', '请核对 AWS 访问密钥和会话令牌。')

    @sensitive_variables('number', 'text', 'values', 'client', 'response', 'error')
    def _submit(self, number, text, values, *, authentication):
        try:
            region = values['region']
            with closing(get_session().create_client(
                _SERVICE, region_name=region, endpoint_url=f'https://sms-voice.{region}.amazonaws.com',
                aws_access_key_id=values['access_key_id'], aws_secret_access_key=values['secret_access_key'],
                aws_session_token=values.get('session_token') or None, config=_CLIENT_CONFIG, verify=True,
            )) as client:
                response = client.send_text_message(
                    DestinationPhoneNumber=number, OriginationIdentity=values['origination_identity'],
                    MessageBody=text, MessageType='TRANSACTIONAL',
                )
        except ClientError as error:
            status = error.response.get('ResponseMetadata', {}).get('HTTPStatusCode')
            raise RequestFailure('failed' if status in _REJECTIONS else 'unknown') from None
        except (BotoCoreError, ResponseParserError, TypeError, ValueError):
            raise RequestFailure('unknown') from None
        message_id = response.get('MessageId')
        if (response.get('ResponseMetadata', {}).get('HTTPStatusCode') != 200
                or not matches(r'[A-Za-z0-9_-]{1,256}', message_id)):
            raise RequestFailure('unknown')
        return message_id
