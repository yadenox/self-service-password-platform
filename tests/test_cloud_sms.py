import base64
import json
from copy import deepcopy
from io import BytesIO
from unittest.mock import patch

import requests
from django.test import SimpleTestCase
from django.utils.translation import override
from urllib3.response import HTTPResponse

from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.sms_provider_contracts import sms_setup_references, validate_sms_provider
from utils.sms.factory import SMSFactory


_PHONE = '+12065550128'
_SENDER = '+12065550129'
_EXPIRES_AT = '2030-08-20 17:31+08:00'
_MESSAGE_ID = 'fixture-message-1234'
_SECRET = 'x' * 40
_ACCESS_KEY = base64.b64encode(b'azure-fixture-secret-key').decode('ascii')
_CAPABILITIES = {'verification', 'recovery', 'expiry', 'contact_notice'}


def _aws_response(status, payload, headers=None):
    body = json.dumps(payload).encode('utf-8')
    return HTTPResponse(status=status, body=BytesIO(body), preload_content=False,
                        headers={'content-type': 'application/x-amz-json-1.0', **(headers or {})})


def _azure_response(status, payload, headers=None):
    response = requests.Response()
    response.status_code = status
    response.headers.update({'Content-Type': 'application/json', **(headers or {})})
    response._content = json.dumps(payload).encode('utf-8')
    response._content_consumed = True
    response.raw = BytesIO(response._content)
    return response


class CloudSMSProviderTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected network request')))
        self.enterContext(override('en'))
        self.config = ConfigManager()
        self.config._config = deepcopy(get_config().to_dict())
        self.config._config['sms'].update(
            aws={
                'region': 'us-east-1', 'origination_identity': _SENDER,
                'access_key_id': 'AKIA' + 'A' * 16, 'secret_access_key': _SECRET,
            },
            azure={'resource_name': 'Example-Resource', 'sender': _SENDER, 'access_key': _ACCESS_KEY},
        )

    def provider(self, name, capability='verification'):
        with patch('utils.sms.factory.get_config', return_value=self.config):
            provider = SMSFactory.create_provider(name, capability=capability)
        provider.config = self.config
        return provider

    def test_registered_capabilities_and_setup_credentials(self):
        for name, targets, secrets in (
            ('aws', ('region', 'origination_identity', 'access_key_id'), {'secret_access_key', 'session_token'}),
            ('azure', ('resource_name', 'sender'), {'access_key'}),
        ):
            for capability in sorted(_CAPABILITIES):
                with self.subTest(provider=name, capability=capability):
                    extension = validate_sms_provider(self.config, capability, provider_name=name)
                    self.assertEqual(extension.capabilities, _CAPABILITIES)
                    self.assertTrue(extension.e164_numbers)
                    self.assertTrue(extension.builtin_notice_templates)
                    self.assertEqual(extension.credential_targets, targets)
                    self.assertEqual({field.path for field in extension.fields if field.secret}, secrets)
                    self.assertEqual(set(sms_setup_references(name, extension)), set(targets) | secrets)
                    self.provider(name, capability).validate_config()

    def test_aws_uses_official_endpoint_and_one_signed_attempt(self):
        # Build and sign the real SDK request, substituting only urllib3's connection call.
        with (
            patch.dict('os.environ', {'AWS_ENDPOINT_URL': 'https://untrusted.invalid'}),
            patch('urllib3.connectionpool.HTTPSConnectionPool.urlopen', autospec=True,
                  return_value=_aws_response(200, {'MessageId': _MESSAGE_ID})) as send,
        ):
            self.assertEqual(self.provider('aws').send_verification_code('+1 206-555-0128', '643872'),
                             (True, _MESSAGE_ID))
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0].host, 'sms-voice.us-east-1.amazonaws.com')
        request = send.call_args.kwargs
        self.assertEqual((request['method'], request['url']), ('POST', '/'))
        self.assertIs(request['retries'].total, False)
        self.assertEqual(request['retries'].redirect, 0)
        self.assertIn(b'/us-east-1/sms-voice/aws4_request', request['headers']['Authorization'])
        payload = json.loads(request['body'])
        self.assertEqual(payload['DestinationPhoneNumber'], _PHONE)
        self.assertEqual(payload['OriginationIdentity'], _SENDER)
        self.assertEqual(payload['MessageType'], 'TRANSACTIONAL')
        self.assertIn('643872', payload['MessageBody'])

    def test_aws_rejection_and_uncertain_results(self):
        for status, payload, expected in (
            (400, {'__type': 'ValidationException', 'message': _SECRET}, 'failed'),
            (307, {}, 'unknown'), (500, {'__type': 'InternalServerException'}, 'unknown'),
            (200, {}, 'unknown'),
        ):
            with self.subTest(status=status), patch(
                'urllib3.connectionpool.HTTPSConnectionPool.urlopen',
                return_value=_aws_response(status, payload, {'Location': 'https://untrusted.invalid'}),
            ) as send:
                self.assertEqual(self.provider('aws').send_expiry_notice(
                    _PHONE, template_id='upcoming', expires_at=_EXPIRES_AT,
                ), expected)
                send.assert_called_once()

    def test_aws_requires_the_token_for_temporary_credentials(self):
        aws = self.config._config['sms']['aws']
        aws['access_key_id'] = 'ASIA' + 'A' * 16
        with self.assertRaises(ConfigurationError) as exc:
            self.provider('aws').validate_config()
        self.assertEqual(exc.exception.field, 'sms.aws.session_token')
        aws['session_token'] = 'test-session-token'
        with patch('urllib3.connectionpool.HTTPSConnectionPool.urlopen',
                   return_value=_aws_response(200, {'MessageId': _MESSAGE_ID})) as send:
            self.assertTrue(self.provider('aws').send_contact_notice(
                _PHONE, template_id='contact_notice', operation='delete',
            ))
        self.assertEqual(send.call_args.kwargs['headers']['X-Amz-Security-Token'], b'test-session-token')
        self.assertIn('备用手机号已删除', json.loads(send.call_args.kwargs['body'])['MessageBody'])

    def test_azure_uses_the_resource_endpoint_and_requires_a_matching_acceptance(self):
        payload = {'value': [{'to': _PHONE, 'messageId': _MESSAGE_ID, 'successful': True, 'httpStatusCode': 202}]}
        with patch('requests.Session.request', autospec=True, return_value=_azure_response(202, payload)) as send:
            self.assertEqual(self.provider('azure', 'recovery').send_verification_code(_PHONE, '643872'),
                             (True, _MESSAGE_ID))
        send.assert_called_once()
        session, method, url = send.call_args.args
        options = send.call_args.kwargs
        self.assertEqual(method, 'POST')
        self.assertTrue(url.startswith('https://example-resource.communication.azure.com/sms?api-version='), url)
        self.assertFalse(session.trust_env)
        self.assertIs(options['verify'], True)
        self.assertIs(options['allow_redirects'], False)
        self.assertEqual(options['timeout'], (3, 10))
        self.assertTrue(options['headers']['Authorization'])
        body = json.loads(options['data'])
        self.assertEqual(body['from'], _SENDER)
        self.assertEqual(body['smsRecipients'][0]['to'], _PHONE)
        self.assertIn('643872', body['message'])

    def test_azure_does_not_retry_or_treat_partial_and_uncertain_results_as_success(self):
        for status, item, expected in (
            (202, {'to': _PHONE, 'httpStatusCode': 400, 'successful': False}, 'failed'),
            (202, {'to': _PHONE, 'httpStatusCode': 503, 'successful': False}, 'unknown'),
            (202, {'to': _PHONE, 'httpStatusCode': 202, 'successful': True}, 'unknown'),
            (202, {'to': _SENDER, 'httpStatusCode': 202, 'successful': True, 'messageId': _MESSAGE_ID}, 'unknown'),
            (307, {}, 'unknown'), (401, {}, 'failed'),
        ):
            response = _azure_response(status, {'value': [item]}, {'Location': 'https://untrusted.invalid'})
            with self.subTest(status=status, item=item), patch('requests.Session.request', return_value=response) as send:
                self.assertEqual(self.provider('azure').send_expiry_notice(
                    _PHONE, template_id='upcoming', expires_at=_EXPIRES_AT,
                ), expected)
                send.assert_called_once()

        with patch('requests.Session.request', side_effect=requests.ReadTimeout(_ACCESS_KEY)) as send:
            self.assertEqual(self.provider('azure').send_expiry_notice(
                _PHONE, template_id='expired', expires_at=_EXPIRES_AT,
            ), 'unknown')
            send.assert_called_once()

    def test_invalid_endpoints_and_numbers_do_not_start_requests(self):
        for name, field, invalid in (
            ('aws', 'region', 'https://untrusted.invalid'),
            ('azure', 'resource_name', 'approved.communication.azure.com@untrusted.invalid'),
        ):
            with self.subTest(name=name):
                provider = self.provider(name)
                self.assertFalse(provider.send_verification_code('12065550128', '643872')[0])
                self.config._config['sms'][name][field] = invalid
                self.assertEqual(provider.send_expiry_notice(
                    _PHONE, template_id='upcoming', expires_at=_EXPIRES_AT,
                ), 'failed')
