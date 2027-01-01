import base64
import json
from contextlib import ExitStack
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from django.test import SimpleTestCase, override_settings

from apps.password_manager.notifications import Recipient, _delivery, _send_notification
from apps.password_manager.office_message_providers.lineworks_provider import LineWorksMessageAdapter
from apps.password_manager.office_message_providers.mattermost_provider import MattermostMessageAdapter
from apps.password_manager.office_message_providers.webex_provider import WebexMessageAdapter
from apps.password_manager.office_message_providers.whatsapp_provider import WhatsAppMessageAdapter
from apps.password_manager.office_notifications import (
    OfficeChannel, OfficeMessageAdapter, managed_office_message_fields, office_message_adapters,
    validate_office_notifications,
)
from utils.config.config_manager import ConfigManager, ConfigurationError


HTTPS = 'apps.password_manager.office_message_providers._https.http.client.HTTPSConnection'
MESSAGE = 'Account notification\n\nCheck your employee portal.'

MM_BOT = 'b' * 26
MM_USER = 'u' * 26
MM_TEAM = 't' * 26
MM_DM = 'd' * 26
MM_CREDENTIALS = {'server_url': 'https://mattermost.example.invalid:8443/chat', 'team_id': MM_TEAM,
                  'bot_user_id': MM_BOT, 'bot_token': 'synthetic-mattermost-token'}
MM_MEMBERS = [{'channel_id': MM_DM, 'user_id': user} for user in (MM_BOT, MM_USER)]
MM_PRECHECK = (
    {'id': MM_BOT, 'is_bot': True, 'delete_at': 0},
    {'id': MM_USER, 'roles': 'system_user', 'delete_at': 0},
    *({'user_id': user, 'team_id': MM_TEAM, 'delete_at': 0} for user in (MM_BOT, MM_USER)),
    {'id': MM_DM, 'type': 'D', 'delete_at': 0},
    MM_MEMBERS,
)
MM_SUCCESS = {'id': 'p' * 26, 'user_id': MM_BOT, 'channel_id': MM_DM}

LINE_USER = 'user1234-5678-90ab-cdef-987654321abc'
LINE_BOT = 2000001
LINE_DOMAIN = 10000001
LINE_TOKEN = {'token_type': 'Bearer', 'access_token': 'synthetic-lineworks-token', 'scope': 'bot user.read'}
LINE_MEMBER = {'userId': LINE_USER, 'domainId': LINE_DOMAIN, 'isDeleted': False, 'isSuspended': False}
LINE_DOMAINS = {'domains': [{'domainId': LINE_DOMAIN}]}

WEBEX_BOT = 'synthetic-Webex-bot-ID'
WEBEX_USER = 'synthetic-Webex-person-ID'
WEBEX_ORG = 'synthetic-Webex-organization-ID'
WEBEX_CREDENTIALS = {'org_id': WEBEX_ORG, 'bot_person_id': WEBEX_BOT, 'bot_token': 'synthetic-webex-token'}
WEBEX_OWN = {'id': WEBEX_BOT, 'type': 'bot'}
WEBEX_TARGET = {'id': WEBEX_USER, 'type': 'person', 'orgId': WEBEX_ORG, 'loginEnabled': True}
WEBEX_SUCCESS = {'id': 'synthetic-Webex-message-ID', 'roomType': 'direct', 'personId': WEBEX_BOT}

WA_USER = '+12025550123'
WA_WABA = '100000000000001'
WA_PHONE = '100000000000002'
WA_CREDENTIALS = {
    'waba_id': WA_WABA, 'phone_number_id': WA_PHONE, 'api_version': 'v27.0',
    'access_token': 'synthetic-whatsapp-token', 'templates': {
        notice: {'name': f'ssp_{notice}', 'language': 'en_US'}
        for notice in ('operation', 'security', 'expiry', 'expired', 'test')
    },
}
WA_NUMBERS = {'data': [{'id': WA_PHONE}]}
WA_TEMPLATE = {'language': 'en_US', 'category': 'UTILITY', 'status': 'APPROVED',
               'components': [{'type': 'BODY', 'text': 'Open your company portal for account information.'}]}
WA_SUCCESS = {'messaging_product': 'whatsapp', 'contacts': [{'wa_id': WA_USER[1:]}],
              'messages': [{'id': 'wamid.synthetic_message', 'message_status': 'accepted'}]}


def response(payload=None, *, status=200, connect_error=None, response_error=None):
    http_response = Mock(status=status)
    http_response.read.return_value = json.dumps(payload).encode()
    connection = Mock()
    connection.connect.side_effect = connect_error
    connection.getresponse.return_value = http_response
    connection.getresponse.side_effect = response_error
    return connection


def body(connection):
    return json.loads(connection.request.call_args.kwargs['body'])


class RegionalOfficeConfigurationTests(SimpleTestCase):
    def test_discovery_opt_in_and_credential_scope(self):
        config = ConfigManager()
        providers = office_message_adapters()
        self.assertEqual(validate_office_notifications(config, 'default'), ({'operation': False, 'expiry': False}, []))
        fields = {field.path: field for field in managed_office_message_fields(config)}
        for key, adapter, secrets, target in (
            ('mattermost', MattermostMessageAdapter, ('bot_token',), ('server_url', 'team_id', 'bot_user_id')),
            ('lineworks', LineWorksMessageAdapter, ('client_secret', 'private_key_b64'),
             ('domain_id', 'bot_id', 'client_id', 'service_account')),
            ('webex', WebexMessageAdapter, ('bot_token',), ('org_id', 'bot_person_id')),
            ('whatsapp', WhatsAppMessageAdapter, ('access_token',), ('waba_id', 'phone_number_id')),
        ):
            with self.subTest(key=key):
                self.assertIs(providers[key], adapter)
                prefix = f'notifications.office.{key}.'
                for secret in secrets:
                    field = fields[prefix + secret]
                    self.assertTrue(field.secret)
                    self.assertTrue(field.required_on_target_change)
                    self.assertEqual(field.credential_targets, tuple(prefix + item for item in target))

        config._config = {'notifications': {'office': {
            'expiry': {'enabled': True}, 'whatsapp': {'recipient_attribute': 'corporateWaNumber', **WA_CREDENTIALS},
        }}}
        _, (channel,) = validate_office_notifications(config, 'default')
        self.assertFalse(channel.supports_office_links)
        self.assertEqual(channel.recipient({'corporateWaNumber': [WA_USER]}), WA_USER)
        self.assertIsNone(channel.recipient({'corporateWaNumber': [WA_USER, WA_USER]}))
        self.assertEqual(channel.delivery_identity(WA_USER), (f'waba_id={WA_WABA}', f'phone_number_id={WA_PHONE}', WA_USER))
        self.assertNotIn(WA_CREDENTIALS['access_token'], repr(channel))
        config._config['notifications']['office']['whatsapp']['recipient_attribute'] = 'mobile'
        with self.assertRaises(ConfigurationError):
            validate_office_notifications(config, 'default')

    def test_typed_notices_preserve_legacy_adapter_delivery(self):
        class LegacyMessageAdapter(OfficeMessageAdapter):
            message_extension = MattermostMessageAdapter.message_extension

            def deliver(self, recipient, message):
                return 'accepted', ''

        channel = OfficeChannel('legacy', 'mmId', {}, adapter=LegacyMessageAdapter)
        self.assertEqual(channel.deliver(MM_USER, MESSAGE, notice='expired'), ('accepted', ''))


class MattermostMessageTests(SimpleTestCase):
    def test_checks_bot_team_and_exact_dm_pair_at_the_fixed_origin(self):
        connections = [response(payload) for payload in (*MM_PRECHECK, MM_SUCCESS)]
        with patch(HTTPS, side_effect=connections) as https:
            self.assertEqual(MattermostMessageAdapter(MM_CREDENTIALS).deliver(MM_USER, MESSAGE), ('accepted', ''))
        self.assertEqual(https.call_args_list, [call('mattermost.example.invalid:8443', timeout=5)] * 7)
        self.assertEqual([conn.request.call_args.args for conn in connections], [
            ('GET', '/chat/api/v4/users/me'), ('GET', f'/chat/api/v4/users/{MM_USER}'),
            ('GET', f'/chat/api/v4/teams/{MM_TEAM}/members/{MM_BOT}'),
            ('GET', f'/chat/api/v4/teams/{MM_TEAM}/members/{MM_USER}'),
            ('POST', '/chat/api/v4/channels/direct'),
            ('GET', f'/chat/api/v4/channels/{MM_DM}/members?per_page=3'), ('POST', '/chat/api/v4/posts'),
        ])
        self.assertEqual(body(connections[4]), [MM_BOT, MM_USER])
        self.assertEqual(body(connections[6]), {'channel_id': MM_DM, 'message': MESSAGE})

    def test_group_cross_team_remote_and_wrong_bot_are_blocked_before_sending(self):
        for index, override in (
            (0, {'is_bot': False}), (1, {'remote_id': 'federated-id'}), (3, {'team_id': 'x' * 26}),
            (4, {'type': 'G'}), (5, MM_MEMBERS + [{'channel_id': MM_DM, 'user_id': 'x' * 26}]),
            (5, [MM_MEMBERS[0], {'channel_id': MM_DM, 'user_id': 'x' * 26}]),
        ):
            items = list(MM_PRECHECK[:index + 1])
            items[index] = items[index] | override if isinstance(override, dict) else override
            with self.subTest(index=index, override=override), patch(HTTPS, side_effect=map(response, items)) as https:
                state, _ = MattermostMessageAdapter(MM_CREDENTIALS).deliver(MM_USER, MESSAGE)
                self.assertEqual(state, 'failed')
                self.assertEqual(https.call_count, index + 1)

    def test_rejects_unsafe_endpoint_and_never_follows_redirects(self):
        for url in ('http://mattermost.example.invalid', 'https://good.invalid@bad.invalid',
                    'https://good.invalid/%2e%2e', 'https://good.invalid/?next=outside',
                    'https://good.invalid:0', 'https://good.invalid\\outside.invalid'):
            with self.subTest(url=url), patch(HTTPS) as https:
                credentials = {**MM_CREDENTIALS, 'server_url': url}
                self.assertEqual(MattermostMessageAdapter(credentials).deliver(MM_USER, MESSAGE),
                                 ('failed', 'configuration'))
                https.assert_not_called()

        redirect = response(status=307)
        redirect.getresponse.return_value.getheader.return_value = 'https://outside.example.invalid/'
        with patch(HTTPS, side_effect=[*map(response, MM_PRECHECK), redirect]) as https:
            self.assertEqual(MattermostMessageAdapter(MM_CREDENTIALS).deliver(MM_USER, MESSAGE),
                             ('unknown', 'transport'))
            self.assertEqual(https.call_count, 7)
            redirect.getresponse.return_value.read.assert_not_called()


class LineWorksMessageTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = cls.private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        cls.credentials = {'domain_id': LINE_DOMAIN, 'bot_id': LINE_BOT, 'service_account': 'service@example.invalid',
                           'client_id': 'example-client', 'client_secret': 'synthetic-secret&encoded',
                           'private_key_b64': base64.b64encode(pem).decode('ascii')}

    def test_signs_claims_and_delivers_to_a_verified_user_in_the_bot_domain(self):
        connections = [response(item) for item in (LINE_TOKEN, LINE_MEMBER, LINE_DOMAINS, {'messageId': 'message-id'})]
        with patch(HTTPS, side_effect=connections) as https:
            self.assertEqual(LineWorksMessageAdapter(self.credentials).deliver(LINE_USER, MESSAGE), ('accepted', ''))
        self.assertEqual(https.call_args_list, [call('auth.worksmobile.com', timeout=5),
                                               *([call('www.worksapis.com', timeout=5)] * 3)])
        self.assertEqual([conn.request.call_args.args for conn in connections], [
            ('POST', '/oauth2/v2.0/token'), ('GET', f'/v1.0/users/{LINE_USER}'),
            ('GET', f'/v1.0/bots/{LINE_BOT}/domains?count=100'),
            ('POST', f'/v1.0/bots/{LINE_BOT}/users/{LINE_USER}/messages'),
        ])
        form = parse_qs(connections[0].request.call_args.kwargs['body'].decode('ascii'))
        self.assertEqual(form['grant_type'], ['urn:ietf:params:oauth:grant-type:jwt-bearer'])
        self.assertEqual(form['scope'], ['bot user.read'])
        self.assertEqual(form['client_secret'], [self.credentials['client_secret']])
        claims = jwt.decode(form['assertion'][0], self.private_key.public_key(), algorithms=['RS256'])
        self.assertEqual(claims['iss'], self.credentials['client_id'])
        self.assertEqual(claims['sub'], self.credentials['service_account'])
        self.assertEqual(claims['exp'] - claims['iat'], 300)
        self.assertEqual(body(connections[-1]), {'content': {'type': 'text', 'text': MESSAGE}})

    def test_rejects_invalid_keys_cross_domain_and_disabled_accounts(self):
        with patch(HTTPS) as https:
            invalid = {**self.credentials, 'private_key_b64': 'not-a-key'}
            self.assertEqual(LineWorksMessageAdapter(invalid).deliver(LINE_USER, MESSAGE), ('failed', 'configuration'))
            https.assert_not_called()

        for replies, outcome in (
            ([{**LINE_TOKEN, 'scope': 'bot'}], ('failed', 'invalid_response')),
            ([LINE_TOKEN, {**LINE_MEMBER, 'domainId': LINE_DOMAIN + 1}], ('failed', 'rejected')),
            ([LINE_TOKEN, {**LINE_MEMBER, 'isSuspended': True}], ('failed', 'rejected')),
            ([LINE_TOKEN, LINE_MEMBER, {'domains': []}], ('failed', 'rejected')),
            ([LINE_TOKEN, LINE_MEMBER, LINE_DOMAINS, {}], ('unknown', 'invalid_response')),
        ):
            with self.subTest(outcome=outcome), patch(HTTPS, side_effect=map(response, replies)) as https:
                self.assertEqual(LineWorksMessageAdapter(self.credentials).deliver(LINE_USER, MESSAGE), outcome)
                self.assertEqual(https.call_count, len(replies))


class WebexMessageTests(SimpleTestCase):
    def test_uses_the_bot_identity_and_a_person_id_from_the_configured_organization(self):
        connections = [response(item) for item in (WEBEX_OWN, WEBEX_TARGET, WEBEX_SUCCESS)]
        with patch(HTTPS, side_effect=connections) as https:
            self.assertEqual(WebexMessageAdapter(WEBEX_CREDENTIALS).deliver(WEBEX_USER, MESSAGE), ('accepted', ''))
        self.assertEqual(https.call_args_list, [call('webexapis.com', timeout=5)] * 3)
        self.assertEqual([conn.request.call_args.args for conn in connections], [
            ('GET', '/v1/people/me'), ('GET', f'/v1/people/{WEBEX_USER}'), ('POST', '/v1/messages'),
        ])
        self.assertEqual(body(connections[-1]), {'toPersonId': WEBEX_USER, 'text': MESSAGE})

    def test_foreign_people_nonbot_credentials_and_group_responses(self):
        for replies, outcome in (
            ([{**WEBEX_OWN, 'type': 'person'}], ('failed', 'rejected')),
            ([WEBEX_OWN, {**WEBEX_TARGET, 'orgId': 'other-org'}], ('failed', 'rejected')),
            ([WEBEX_OWN, {**WEBEX_TARGET, 'type': 'bot'}], ('failed', 'rejected')),
            ([WEBEX_OWN, WEBEX_TARGET, {**WEBEX_SUCCESS, 'roomType': 'group'}], ('unknown', 'invalid_response')),
        ):
            with self.subTest(outcome=outcome), patch(HTTPS, side_effect=map(response, replies)) as https:
                self.assertEqual(WebexMessageAdapter(WEBEX_CREDENTIALS).deliver(WEBEX_USER, MESSAGE), outcome)
                self.assertEqual(https.call_count, len(replies))


class WhatsAppMessageTests(SimpleTestCase):
    def test_all_scenarios_get_approved_template_calls_and_no_message_content(self):
        office = OfficeChannel('whatsapp', 'officePhone', WA_CREDENTIALS, adapter=WhatsAppMessageAdapter)
        recipient = Recipient(WA_USER, office=office)
        for notice in WA_CREDENTIALS['templates']:
            name = f'ssp_{notice}'
            number, approval, send = [response(item) for item in (WA_NUMBERS,
                                      {'data': [{**WA_TEMPLATE, 'name': name}]}, WA_SUCCESS)]
            with self.subTest(notice=notice), ExitStack() as stack:
                https = stack.enter_context(patch(HTTPS, side_effect=(number, approval, send)))
                if notice == 'security':
                    stack.enter_context(override_settings(CONTROL_ENABLED=False))
                    self.assertTrue(_send_notification('security', recipient, 'Private subject', MESSAGE))
                else:
                    self.assertEqual(_delivery(recipient, 'Private subject', MESSAGE, expires_at=None,
                                               expired=notice == 'expired', test=notice == 'test',
                                               kind='operation' if notice == 'operation' else 'expiry'),
                                     ('accepted', ''))
                self.assertEqual(https.call_args_list, [call('graph.facebook.com', timeout=5)] * 3)
            self.assertEqual(urlsplit(number.request.call_args.args[1]).path, f'/v27.0/{WA_WABA}/phone_numbers')
            approval_path = urlsplit(approval.request.call_args.args[1])
            self.assertEqual(approval_path.path, f'/v27.0/{WA_WABA}/message_templates')
            self.assertEqual(parse_qs(approval_path.query)['name'], [name])
            self.assertEqual(send.request.call_args.args, ('POST', f'/v27.0/{WA_PHONE}/messages'))
            self.assertEqual(body(send), {'messaging_product': 'whatsapp', 'recipient_type': 'individual', 'to': WA_USER,
                                          'type': 'template', 'template': {'name': name, 'language': {'code': 'en_US'}}})

    def test_requires_explicit_templates_and_a_canonical_individual_recipient(self):
        config = {**WA_CREDENTIALS, 'templates': {'expiry': WA_CREDENTIALS['templates']['expiry']}}
        adapter = WhatsAppMessageAdapter(config)
        with patch(HTTPS) as https:
            self.assertEqual(adapter.deliver(WA_USER, MESSAGE), ('failed', 'configuration'))
            for recipient, kind in (('12345@g.us', 'expiry'), ('+1202 555 0123', 'expiry'), (WA_USER, 'operation')):
                with self.subTest(recipient=recipient, kind=kind):
                    self.assertEqual(adapter.deliver_notice(recipient, MESSAGE, notice=kind),
                                     ('failed', 'configuration'))
            https.assert_not_called()

    def test_blocks_wrong_account_unapproved_and_dynamic_templates(self):
        adapter = WhatsAppMessageAdapter(WA_CREDENTIALS)
        approved = {'name': 'ssp_expiry', **WA_TEMPLATE}
        for replies in (
            [{'data': [{'id': WA_WABA}]}],
            [WA_NUMBERS, {'data': [approved | {'language': 'es'}]}],
            [WA_NUMBERS, {'data': [approved | {'status': 'PAUSED'}]}],
            [WA_NUMBERS, {'data': [approved | {'category': 'AUTHENTICATION'}]}],
            [WA_NUMBERS, {'data': [approved | {'components': [{'type': 'BODY', 'text': 'Code {{1}}'}]}]}],
        ):
            with self.subTest(replies=replies), patch(HTTPS, side_effect=map(response, replies)) as https:
                self.assertEqual(adapter.deliver_notice(WA_USER, MESSAGE, notice='expiry'), ('failed', 'rejected'))
                self.assertEqual(https.call_count, len(replies))

    def test_waiting_for_review_mismatched_recipient_and_ambiguous_requests_are_never_retried(self):
        adapter = WhatsAppMessageAdapter(WA_CREDENTIALS)
        for send, outcome in (
            (response(WA_SUCCESS | {'messages': [{'id': 'wamid.held', 'message_status': 'held_for_quality_assessment'}]}),
             ('unknown', 'ambiguous')),
            (response(WA_SUCCESS | {'messages': [{'id': 'wamid.paused', 'message_status': 'paused'}]}),
             ('unknown', 'ambiguous')),
            (response(WA_SUCCESS | {'contacts': [{'wa_id': '12025550124'}]}), ('unknown', 'invalid_response')),
            (response(response_error=TimeoutError(MESSAGE)), ('unknown', 'transport')),
            (response(connect_error=TimeoutError(WA_CREDENTIALS['access_token'])), ('failed', 'transport')),
            (response(status=400), ('failed', 'rejected')),
        ):
            with self.subTest(outcome=outcome), patch(HTTPS, side_effect=[response(WA_NUMBERS), response({
                    'data': [{'name': 'ssp_expiry', **WA_TEMPLATE}],
            }), send]) as https:
                self.assertEqual(adapter.deliver_notice(WA_USER, MESSAGE, notice='expiry'), outcome)
                self.assertEqual(https.call_count, 3)
