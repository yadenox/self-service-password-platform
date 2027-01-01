"""Deliver SMS through Azure Communication Services."""

from base64 import b64decode

from azure.communication.sms import SmsClient
from azure.core.credentials import AzureKeyCredential
from azure.core.exceptions import AzureError, HttpResponseError
from azure.core.pipeline.transport import RequestsTransport
from django.views.decorators.debug import sensitive_variables

from utils.sms.providers._network import _REJECTIONS, NetworkSMSProvider, RequestFailure, matches


@sensitive_variables('value')
def _valid_access_key(value):
    try:
        return len(b64decode(value, validate=True)) >= 16
    except ValueError:
        return False


class AzureSMSProvider(NetworkSMSProvider):
    provider_name = 'Azure Communication Services SMS'
    provider_type = 'azure'
    field_validators = {'access_key': _valid_access_key}

    @sensitive_variables('number', 'text', 'values', 'transport', 'client', 'results', 'result', 'error')
    def _submit(self, number, text, values, *, authentication):
        try:
            with RequestsTransport(use_env_settings=False, connection_timeout=3, read_timeout=10) as transport:
                client = SmsClient(
                    f"https://{values['resource_name'].lower()}.communication.azure.com",
                    AzureKeyCredential(values['access_key']), transport=transport,
                    permit_redirects=False, retry_total=0, logging_enable=False,
                )
                results = client.send(from_=values['sender'], to=number, message=text)
        except HttpResponseError as error:
            raise RequestFailure('failed' if error.status_code in _REJECTIONS else 'unknown') from None
        except (AzureError, AttributeError, TypeError, ValueError):
            raise RequestFailure('unknown') from None
        if len(results) != 1 or results[0].to != number:
            raise RequestFailure('unknown')
        result = results[0]
        if result.successful is False and result.http_status_code in _REJECTIONS:
            raise RequestFailure('failed')
        if (result.successful is not True or result.http_status_code != 202
                or not matches(r'[A-Za-z0-9_-]{1,256}', result.message_id)):
            raise RequestFailure('unknown')
        return result.message_id
