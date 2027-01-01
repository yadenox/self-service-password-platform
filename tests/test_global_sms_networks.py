import base64
import json
from copy import deepcopy
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings

from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.managed import describe_managed_fields, validate_overrides
from utils.config.sms_provider_contracts import sms_provider_extension, validate_sms_provider
from utils.sms.factory import SMSFactory


_NUMBER = '+12025550123'
_SENDER = '+12025550199'
_VONAGE_ID = 'aaaaaaaa-bbbb-4ccc-8ddd-0123456789ab'
_SINCH_ID = '01E6NKBV63YG6K01ENEW7S1N80'
_BIRD_ID = 'sms_01ky7qmwgpfkybj9ecrnwjx714'
_INFOBIP_ID = '2250be2d4219-3af1-78856-aabe-1362af1edfd2'
_CAPABILITIES = {'verification', 'recovery', 'expiry', 'contact_notice'}
_TOKEN_RESPONSE = {'token_type': 'bearer', 'access_token': 'synthetic-token', 'expires_in': 3599}
_VENDORS = {
    'vonage': {'region': 'eu', 'sender': _SENDER, 'api_key': 'abcdefgh', 'api_secret': 'synthetic-vonage'},
    'infobip': {'api_host': 'example.api-us.infobip.com', 'sender': _SENDER, 'api_key': 'synthetic-infobip'},
    'sinch': {
        'region': 'br', 'project_id': 'project-id', 'app_id': _SINCH_ID, 'sender': _SENDER,
        'key_id': 'key-id', 'key_secret': 'synthetic-sinch',
    },
    'bird': {'region': 'eu1', 'sender': _SENDER, 'api_key': 'bk_eu1_synthetic-bird'},
}
_ACCEPTED_INFOBIP = {
    'messages': [{
        'destination': _NUMBER[1:],
        'messageId': _INFOBIP_ID,
        'status': {'groupId': 1, 'groupName': 'PENDING', 'id': 26, 'name': 'PENDING_ACCEPTED'},
    }],
}
_ACCEPTED_BIRD = {'status': 'accepted', 'id': _BIRD_ID, 'to': _NUMBER}


@override_settings(SSPP_NOTIFICATION_LANGUAGE='en')
class GlobalSMSNetworkTests(SimpleTestCase):
    def setUp(self):
        data = deepcopy(get_config().to_dict())
        data['sms'].update(deepcopy(_VENDORS))
        self.config = ConfigManager()
        self.config._config = data
        self.enterContext(patch.object(get_config(), '_config', data))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected network connection')))
        self.https = self.enterContext(patch('utils.sms.providers._network.http.client.HTTPSConnection'))

    def replies(self, *responses):
        connections = []
        for status, payload in responses:
            response = Mock(status=status)
            response.read.return_value = payload if isinstance(payload, bytes) else json.dumps(payload).encode('utf-8')
            connection = Mock()
            connection.getresponse.return_value = response
            connections.append(connection)
        self.https.reset_mock()
        self.https.side_effect = connections
        return connections

    def provider(self, name, capability='verification'):
        return SMSFactory.create_provider(name, capability=capability)

    def sent_json(self, connection, path):
        connection.request.assert_called_once()
        self.assertEqual(connection.request.call_args.args, ('POST', path))
        headers = connection.request.call_args.kwargs['headers']
        self.assertEqual(headers['Content-Type'], 'application/json')
        return headers['Authorization'], json.loads(connection.request.call_args.kwargs['body'])

    def test_adapters_register_capabilities_and_bind_write_only_credentials(self):
        build_runtime_settings(self.config, {'APP_ENV': 'dev'})
        fields = {row['path']: row for row in describe_managed_fields(self.config)}
        for name, secret in (('vonage', 'api_secret'), ('infobip', 'api_key'), ('sinch', 'key_secret'), ('bird', 'api_key')):
            with self.subTest(provider=name):
                extension = sms_provider_extension(name)
                self.assertEqual(extension.capabilities, _CAPABILITIES)
                self.assertTrue(extension.e164_numbers and extension.builtin_notice_templates)
                for capability in _CAPABILITIES:
                    validate_sms_provider(self.config, capability, provider_name=name)
                path = f'sms.{name}.{secret}'
                self.assertTrue(fields[path]['configured'])
                self.assertIsNone(fields[path]['value'])
                with self.assertRaises(ConfigurationError) as failure:
                    validate_overrides(self.config, {f'sms.{name}.sender': 'Alternate'}, {'APP_ENV': 'dev'})
                self.assertEqual(failure.exception.field, path)
        self.https.assert_not_called()

    def test_vonage_sends_sms_over_the_selected_official_messages_api(self):
        connection, = self.replies((202, {'message_uuid': _VONAGE_ID}))
        self.assertEqual(self.provider('vonage').send_verification_code('+1 202-555-0123', '012345'),
                         (True, _VONAGE_ID))
        self.https.assert_called_once_with('api-eu.nexmo.com', timeout=5)
        auth, payload = self.sent_json(connection, '/v1/messages')
        self.assertEqual(base64.b64decode(auth.removeprefix('Basic ')).decode(), 'abcdefgh:synthetic-vonage')
        self.assertEqual(payload, {
            'channel': 'sms', 'message_type': 'text', 'from': _SENDER[1:], 'to': _NUMBER[1:], 'text': payload['text'],
        })
        self.assertIn('012345', payload['text'])

    def test_infobip_sends_to_the_account_host_and_checks_per_message_status(self):
        connection, = self.replies((200, _ACCEPTED_INFOBIP))
        provider = self.provider('infobip')
        self.assertEqual(provider.send_verification_code(_NUMBER, '012345'), (True, _INFOBIP_ID))
        self.https.assert_called_once_with('example.api-us.infobip.com', timeout=5)
        auth, payload = self.sent_json(connection, '/sms/3/messages')
        self.assertEqual(auth, 'App synthetic-infobip')
        message, = payload['messages']
        self.assertEqual(message['sender'], _SENDER[1:])
        self.assertEqual(message['destinations'], [{'to': _NUMBER[1:]}])
        self.assertIn('012345', message['content']['text'])

        rejected = deepcopy(_ACCEPTED_INFOBIP)
        rejected['messages'][0]['status'] = {'groupId': 5, 'groupName': 'REJECTED', 'id': 11, 'name': 'REJECTED_SOURCE'}
        self.replies((200, rejected))
        self.assertEqual(provider.send_expiry_notice(_NUMBER, template_id='test', expires_at=''), 'failed')
        self.https.assert_called_once()

        invalid = deepcopy(_ACCEPTED_INFOBIP)
        invalid['messages'][0]['status']['groupName'] = {}
        self.replies((200, invalid))
        self.assertEqual(provider.send_expiry_notice(_NUMBER, template_id='test', expires_at=''), 'unknown')
        self.https.assert_called_once()

    def test_sinch_limits_credentials_and_dispatch_to_their_documented_targets(self):
        token, send = self.replies(
            (200, _TOKEN_RESPONSE), (200, {'message_id': _SINCH_ID, 'accepted_time': '2026-10-28T11:18:46.402Z'}),
        )
        provider = self.provider('sinch', 'recovery')
        self.assertEqual(provider.send_verification_code(_NUMBER, '012345'), (True, _SINCH_ID))
        self.assertEqual([call.args[0] for call in self.https.call_args_list],
                         ['auth.sinch.com', 'br.conversation.api.sinch.com'])
        self.assertEqual(token.request.call_args.args, ('POST', '/oauth2/token'))
        self.assertEqual(token.request.call_args.kwargs['body'], b'grant_type=client_credentials')
        headers = token.request.call_args.kwargs['headers']
        self.assertEqual(headers['Content-Type'], 'application/x-www-form-urlencoded')
        self.assertEqual(base64.b64decode(headers['Authorization'].removeprefix('Basic ')).decode(),
                         'key-id:synthetic-sinch')
        auth, payload = self.sent_json(send, '/v1/projects/project-id/messages:send')
        self.assertEqual(auth, 'Bearer synthetic-token')
        self.assertEqual(payload['app_id'], _SINCH_ID)
        self.assertEqual(payload['recipient']['identified_by']['channel_identities'],
                         [{'channel': 'SMS', 'identity': _NUMBER}])
        self.assertEqual(payload['channel_properties'], {'SMS_SENDER': _SENDER})
        self.assertEqual(payload['channel_priority_order'], ['SMS'])
        self.assertEqual(payload['processing_strategy'], 'DISPATCH_ONLY')
        self.assertIn('012345', payload['message']['text_message']['text'])

    def test_bird_sends_single_recipient_with_matching_key_region_and_category(self):
        connection, = self.replies((202, _ACCEPTED_BIRD))
        provider = self.provider('bird')
        self.assertEqual(provider.send_verification_code(_NUMBER, '012345'), (True, _BIRD_ID))
        self.https.assert_called_once_with('eu1.platform.bird.com', timeout=5)
        auth, payload = self.sent_json(connection, '/v1/sms/messages')
        self.assertEqual(auth, 'Bearer bk_eu1_synthetic-bird')
        self.assertEqual((payload['from'], payload['to'], payload['category']), (_SENDER, _NUMBER, 'authentication'))

        connection, = self.replies((202, _ACCEPTED_BIRD))
        self.assertTrue(provider.send_contact_notice(_NUMBER, template_id='contact_notice', operation='update'))
        _, payload = self.sent_json(connection, '/v1/sms/messages')
        self.assertEqual(payload['category'], 'transactional')
        self.assertIn('backup mobile number was updated', payload['text'])

        connection, = self.replies((202, _ACCEPTED_BIRD))
        when = '2030-08-20 17:31+08:00'
        self.assertEqual(provider.send_expiry_notice(_NUMBER, template_id='expired', expires_at=when), 'sent')
        _, payload = self.sent_json(connection, '/v1/sms/messages')
        self.assertIn(when, payload['text'])
        self.assertEqual(payload['category'], 'transactional')

    def test_invalid_routes_and_phone_numbers_do_not_start_https(self):
        for provider in _VENDORS:
            with self.subTest(provider=provider):
                self.assertFalse(self.provider(provider).send_verification_code('2025550123', '012345')[0])

        for provider, key, value in (
            ('vonage', 'region', 'api.example.invalid'),
            ('infobip', 'api_host', '127.0.0.1'),
            ('infobip', 'api_host', 'example.api.infobip.com.example.invalid'),
            ('infobip', 'api_host', 'example.api.infobip.com:443'),
            ('infobip', 'api_host', 'example.api.infobip.com@other.example.invalid'),
            ('sinch', 'project_id', '../untrusted'),
            ('bird', 'api_key', 'bk_us1_wrong-region'),
        ):
            with self.subTest(provider=provider, key=key, value=value), patch.dict(
                self.config._config['sms'][provider], {key: value},
            ):
                self.assertFalse(self.provider(provider).send_verification_code(_NUMBER, '012345')[0])
        self.https.assert_not_called()

    def test_redirects_timeouts_and_invalid_responses_never_trigger_a_second_send(self):
        for provider, accepted in (('vonage', 202), ('infobip', 200), ('sinch', 200), ('bird', 202)):
            prefix = ((200, _TOKEN_RESPONSE),) if provider == 'sinch' else ()
            for status, body, outcome in (
                (307, {'Location': 'https://other.example.invalid'}, 'unknown'),
                (408, {}, 'unknown'),
                (422, {}, 'failed'),
                (429, {}, 'failed'),
                (503, {}, 'unknown'),
                (accepted, b'not-json', 'unknown'),
                (accepted, {}, 'unknown'),
            ):
                with self.subTest(provider=provider, status=status, body=body):
                    connections = self.replies(*prefix, (status, body))
                    adapter = self.provider(provider, 'expiry')
                    self.assertEqual(adapter.send_expiry_notice(_NUMBER, template_id='test', expires_at=''), outcome)
                    self.assertEqual(self.https.call_count, len(connections))
                    connections[-1].request.assert_called_once()

            with self.subTest(provider=provider, failure='timeout'):
                connections = self.replies(*prefix, (accepted, {}))
                connections[-1].getresponse.side_effect = TimeoutError('late upstream response')
                self.assertEqual(adapter.send_expiry_notice(_NUMBER, template_id='test', expires_at=''), 'unknown')
                self.assertEqual(self.https.call_count, len(connections))

    def test_sinch_failed_token_request_prevents_sms_submission(self):
        for status, body in ((307, {}), (503, {}), (200, {'token_type': 'bearer', 'access_token': 'bad\r\ntoken'})):
            with self.subTest(status=status):
                self.replies((status, body))
                self.assertEqual(self.provider('sinch', 'expiry').send_expiry_notice(
                    _NUMBER, template_id='test', expires_at='',
                ), 'failed')
                self.https.assert_called_once_with('auth.sinch.com', timeout=5)
