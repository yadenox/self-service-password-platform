import json
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs

from django.test import SimpleTestCase

from apps.password_manager.office_message_providers._https import _MAX_RESPONSE
from apps.password_manager.office_message_providers.slack_provider import SlackMessageAdapter
from apps.password_manager.office_message_providers.teams_provider import TeamsMessageAdapter, _CONVERSATIONS
from apps.password_manager.office_notifications import (
    managed_office_message_fields, office_message_adapters, validate_office_notifications,
)
from utils.config.config_manager import ConfigManager, ConfigurationError


HTTPS = 'apps.password_manager.office_message_providers._https.http.client.HTTPSConnection'
SLACK_WORKSPACE = 'T00WORKSPACE'
SLACK_USER = 'U00EMPLOYEE'
SLACK_DM = 'D00PERSONAL'
SLACK_CREDENTIALS = {'workspace_id': SLACK_WORKSPACE, 'bot_token': 'xoxb-test-token'}
SLACK_AUTH = {'ok': True, 'team_id': SLACK_WORKSPACE, 'bot_id': 'B00NOTIFY', 'user_id': 'U00NOTIFY'}
SLACK_MEMBER = {'id': SLACK_USER, 'team_id': SLACK_WORKSPACE, 'is_bot': False, 'deleted': False}
SLACK_LOOKUP = {'ok': True, 'user': SLACK_MEMBER}
SLACK_CONVERSATION = {'ok': True, 'channel': {'id': SLACK_DM, 'is_im': True, 'user': SLACK_USER}}
SLACK_SENT = {'ok': True, 'channel': SLACK_DM, 'ts': '1712345678.000001'}

TENANT = '11111111-1111-1111-1111-111111111111'
APP = '22222222-2222-2222-2222-222222222222'
TEAMS_USER = '33333333-3333-3333-3333-333333333333'
TEAMS_CREDENTIALS = {'tenant_id': TENANT, 'app_id': APP, 'client_secret': 'test-secret&encoded'}
TEAMS_TOKEN = {'token_type': 'Bearer', 'access_token': 'test-connector-token'}
TEAMS_CONVERSATION = {'id': 'a:sample-personal-chat', 'serviceUrl': 'https://smba.trafficmanager.net/emea/'}
TEAMS_SENT = {'id': '1712345678000'}
MESSAGE = 'Password expires soon\nhttps://portal.example.invalid/'


def response_connection(payload=None, *, status=200, connect_error=None, response_error=None):
    response = Mock(status=status)
    response.read.return_value = payload if isinstance(payload, bytes) else json.dumps(payload).encode('utf-8')
    connection = Mock()
    connection.connect.side_effect = connect_error
    connection.getresponse.return_value = response
    connection.getresponse.side_effect = response_error
    return connection


class GlobalChannelConfigurationTests(SimpleTestCase):
    def test_discovery_defaults_and_credential_targets(self):
        config = ConfigManager()
        self.assertIs(office_message_adapters()['slack'], SlackMessageAdapter)
        self.assertIs(office_message_adapters()['teams'], TeamsMessageAdapter)
        self.assertEqual(validate_office_notifications(config, 'default'), ({'operation': False, 'expiry': False}, []))
        fields = {field.path: field for field in managed_office_message_fields(config)}
        prefix = 'notifications.office.'
        slack = fields[prefix + 'slack.bot_token']
        teams = fields[prefix + 'teams.client_secret']
        self.assertEqual(slack.credential_targets, (prefix + 'slack.workspace_id',))
        self.assertEqual(teams.credential_targets, (prefix + 'teams.tenant_id', prefix + 'teams.app_id'))
        for field in (slack, teams):
            self.assertTrue(field.secret)
            self.assertTrue(field.required_on_target_change)

    def test_applies_only_to_explicit_directory_recipients_without_office_links(self):
        config = ConfigManager()
        config._config = {'notifications': {'office': {
            'expiry': {'enabled': True},
            'teams': {'recipient_attribute': 'officeTeamsObjectId', **TEAMS_CREDENTIALS},
            'slack': {'recipient_attribute': 'officeSlackMemberId', **SLACK_CREDENTIALS},
        }}}
        _, channels = validate_office_notifications(config, 'default')
        self.assertEqual({channel.provider for channel in channels}, {'slack', 'teams'})
        for channel in channels:
            with self.subTest(channel=channel.provider):
                recipient = TEAMS_USER if channel.provider == 'teams' else SLACK_USER
                self.assertEqual(channel.recipient({channel.recipient_attribute: [recipient]}), recipient)
                self.assertIsNone(channel.recipient({channel.recipient_attribute: [recipient, recipient]}))
                self.assertIsNone(channel.recipient({channel.recipient_attribute: SLACK_DM}))
                self.assertEqual(channel.capabilities, {'operation', 'expiry', 'approval'})
                self.assertFalse(channel.supports_office_links)

        config._config['notifications']['office']['slack']['bot_token'] = 'xoxp-not-a-bot-token'
        with self.assertRaises(ConfigurationError) as caught:
            validate_office_notifications(config, 'default')
        self.assertNotIn('xoxp-not-a-bot-token', str(caught.exception))


class SlackMessageTests(SimpleTestCase):
    def setUp(self):
        self.adapter = SlackMessageAdapter(SLACK_CREDENTIALS)

    def test_sends_to_a_verified_bot_dm(self):
        auth, lookup, conversation, send = [response_connection(payload) for payload in (
            SLACK_AUTH, SLACK_LOOKUP, SLACK_CONVERSATION, SLACK_SENT,
        )]
        with patch(HTTPS, side_effect=(auth, lookup, conversation, send)) as https:
            self.assertEqual(self.adapter.deliver(SLACK_USER, MESSAGE), ('accepted', ''))
        self.assertEqual(https.call_args_list, [call('slack.com', timeout=5)] * 4)
        req = [connection.request.call_args for connection in (auth, lookup, conversation, send)]
        self.assertEqual([item.args for item in req], [
            ('POST', '/api/auth.test'), ('GET', f'/api/users.info?user={SLACK_USER}'),
            ('POST', '/api/conversations.open'), ('POST', '/api/chat.postMessage'),
        ])
        for item in req:
            self.assertEqual(item.kwargs['headers']['Authorization'], 'Bearer xoxb-test-token')
        self.assertEqual(json.loads(req[2].kwargs['body']), {'users': SLACK_USER, 'return_im': True})
        self.assertEqual(json.loads(req[3].kwargs['body']), {
            'channel': SLACK_DM, 'text': MESSAGE, 'mrkdwn': False, 'unfurl_links': False, 'unfurl_media': False,
        })

    def test_rejects_invalid_targets_before_contacting_slack(self):
        for address in (SLACK_DM, 'C00GENERAL', 'G00GROUP', f'{SLACK_USER},U00OTHER', 'USLACKBOT'):
            with self.subTest(address=address), patch(HTTPS) as https:
                self.assertEqual(self.adapter.deliver(address, MESSAGE), ('failed', 'configuration'))
                https.assert_not_called()

    def test_rejects_workspace_mismatch_nonbot_identity_and_enterprise_token(self):
        for identity in ({**SLACK_AUTH, 'team_id': 'T00OTHER'}, {**SLACK_AUTH, 'bot_id': None},
                         {**SLACK_AUTH, 'is_enterprise_install': True}):
            with self.subTest(identity=identity), patch(HTTPS, return_value=response_connection(identity)) as https:
                self.assertEqual(self.adapter.deliver(SLACK_USER, MESSAGE), ('failed', 'rejected'))
                https.assert_called_once()

    def test_rejects_a_foreign_or_ineligible_member_before_opening_a_dm(self):
        for overrides in ({'team_id': 'T00OTHER'}, {'is_stranger': True}, {'is_external': True}, {'deleted': True},
                          {'is_bot': True}, {'id': 'U00OTHER'}):
            lookup = {**SLACK_LOOKUP, 'user': {**SLACK_MEMBER, **overrides}}
            with self.subTest(overrides=overrides), patch(HTTPS, side_effect=(response_connection(SLACK_AUTH),
                                                                             response_connection(lookup))) as https:
                self.assertEqual(self.adapter.deliver(SLACK_USER, MESSAGE), ('failed', 'rejected'))
                self.assertEqual(https.call_count, 2)

    def test_does_not_send_to_unverified_conversation(self):
        for overrides in ({'id': 'C00PUBLIC'}, {'is_im': False}, {'user': 'U00OTHER'}):
            conversation = {**SLACK_CONVERSATION, 'channel': {**SLACK_CONVERSATION['channel'], **overrides}}
            with self.subTest(overrides=overrides), patch(HTTPS, side_effect=[response_connection(body) for body in (
                    SLACK_AUTH, SLACK_LOOKUP, conversation)]) as https:
                self.assertEqual(self.adapter.deliver(SLACK_USER, MESSAGE), ('failed', 'invalid_response'))
                self.assertEqual(https.call_count, 3)

    def test_message_failures_are_normalized_without_retry_or_logging(self):
        for connection, expected in (
            (response_connection({'ok': False, 'error': 'missing_scope'}), ('failed', 'rejected')),
            (response_connection({'ok': False, 'error': 'internal_error'}), ('unknown', 'transport')),
            (response_connection({**SLACK_SENT, 'channel': 'D00WRONG'}), ('unknown', 'invalid_response')),
            (response_connection(response_error=TimeoutError(MESSAGE)), ('unknown', 'transport')),
            (response_connection(connect_error=TimeoutError(SLACK_CREDENTIALS['bot_token'])), ('failed', 'transport')),
            (response_connection(b'x' * (_MAX_RESPONSE + 1)), ('unknown', 'invalid_response')),
            (response_connection(status=429), ('failed', 'rejected')),
            (response_connection(status=503), ('unknown', 'transport')),
        ):
            preflight = [response_connection(body) for body in (SLACK_AUTH, SLACK_LOOKUP, SLACK_CONVERSATION)]
            with self.subTest(expected=expected), patch(HTTPS, side_effect=[*preflight, connection]) as https:
                with self.assertNoLogs(level='WARNING'):
                    self.assertEqual(self.adapter.deliver(SLACK_USER, MESSAGE), expected)
                self.assertEqual(https.call_count, 4)


class TeamsMessageTests(SimpleTestCase):
    def setUp(self):
        _CONVERSATIONS.clear()
        self.addCleanup(_CONVERSATIONS.clear)
        self.adapter = TeamsMessageAdapter(TEAMS_CREDENTIALS)

    def test_calls_the_single_tenant_token_and_personal_bot_connector_endpoints(self):
        auth, conversation, send = [response_connection(body) for body in (TEAMS_TOKEN, TEAMS_CONVERSATION, TEAMS_SENT)]
        with patch(HTTPS, side_effect=(auth, conversation, send)) as https:
            self.assertEqual(self.adapter.deliver(TEAMS_USER, MESSAGE), ('accepted', ''))
        self.assertEqual(https.call_args_list, [call('login.microsoftonline.com', timeout=5),
                                               call('smba.trafficmanager.net', timeout=5),
                                               call('smba.trafficmanager.net', timeout=5)])
        token_request = auth.request.call_args
        self.assertEqual(token_request.args, ('POST', f'/{TENANT}/oauth2/v2.0/token'))
        self.assertEqual(token_request.kwargs['headers']['Content-Type'], 'application/x-www-form-urlencoded')
        self.assertEqual(parse_qs(token_request.kwargs['body'].decode('ascii')), {
            'grant_type': ['client_credentials'], 'client_id': [APP], 'client_secret': ['test-secret&encoded'],
            'scope': ['https://api.botframework.com/.default'],
        })
        self.assertEqual(conversation.request.call_args.args, ('POST', '/teams/v3/conversations'))
        self.assertEqual(json.loads(conversation.request.call_args.kwargs['body']), {
            'isGroup': False, 'bot': {'id': f'28:{APP}'}, 'members': [{'id': TEAMS_USER}],
            'tenantId': TENANT, 'channelData': {'tenant': {'id': TENANT}},
        })
        send_request = send.request.call_args
        self.assertEqual(send_request.args, ('POST', '/emea/v3/conversations/a%3Asample-personal-chat/activities'))
        self.assertEqual(send_request.kwargs['headers']['Authorization'], 'Bearer test-connector-token')
        self.assertEqual(json.loads(send_request.kwargs['body']), {
            'type': 'message', 'text': MESSAGE, 'textFormat': 'plain',
        })

    def test_reuses_the_issued_route_for_the_same_destination_and_evicts_an_unavailable_chat(self):
        auth, conversation, send = [response_connection(body) for body in (TEAMS_TOKEN, TEAMS_CONVERSATION, TEAMS_SENT)]
        stale = response_connection(status=404)
        renewed = response_connection(TEAMS_CONVERSATION)
        with patch(HTTPS, side_effect=(auth, conversation, send, auth, stale, auth, renewed, send)) as https:
            self.assertEqual(self.adapter.deliver(TEAMS_USER, MESSAGE), ('accepted', ''))
            self.assertEqual(self.adapter.deliver(TEAMS_USER, MESSAGE), ('failed', 'rejected'))
            self.assertEqual(stale.request.call_args.args, send.request.call_args.args)
            self.assertEqual(https.call_count, 5)
            self.assertEqual(self.adapter.deliver(TEAMS_USER, MESSAGE), ('accepted', ''))
            self.assertEqual(renewed.request.call_args.args, ('POST', '/teams/v3/conversations'))

    def test_rejects_unsafe_service_urls_or_nonpersonal_ids_before_sending(self):
        for overrides in (
            {'serviceUrl': 'https://outside.example.invalid/teams/'},
            {'serviceUrl': 'https://smba.trafficmanager.net@outside.example.invalid/teams/'},
            {'serviceUrl': 'http://smba.trafficmanager.net/teams/'},
            {'serviceUrl': 'https://smba.trafficmanager.net/../teams/'},
            {'serviceUrl': 'https://smba.trafficmanager.net/teams/?redirect=outside.example.invalid'},
            {'id': '19:group-id@thread.tacv2'}, {'id': 'a:invalid/path'},
        ):
            conversation = {**TEAMS_CONVERSATION, **overrides}
            with self.subTest(overrides=overrides), patch(HTTPS, side_effect=[response_connection(body) for body in (
                    TEAMS_TOKEN, conversation)]) as https:
                self.assertEqual(self.adapter.deliver(TEAMS_USER, MESSAGE), ('failed', 'invalid_response'))
                self.assertEqual(https.call_count, 2)

    def test_does_not_follow_redirects_or_repeat_an_uncertain_send(self):
        redirect = response_connection(status=307)
        redirect.getresponse.return_value.getheader.return_value = 'https://outside.example.invalid/'
        with patch(HTTPS, side_effect=[response_connection(body) for body in (TEAMS_TOKEN, TEAMS_CONVERSATION)]
                   + [redirect]) as https:
            self.assertEqual(self.adapter.deliver(TEAMS_USER, MESSAGE), ('unknown', 'transport'))
            self.assertEqual(https.call_count, 3)
            redirect.getresponse.return_value.read.assert_not_called()
        with patch(HTTPS, side_effect=[response_connection(TEAMS_TOKEN), response_connection(b'{malformed')]) as https:
            self.assertEqual(self.adapter.deliver(TEAMS_USER, MESSAGE), ('unknown', 'invalid_response'))
            self.assertEqual(https.call_count, 2)

    def test_token_failure_is_definite_and_prevents_contact_with_the_connector(self):
        invalid = {**TEAMS_TOKEN, 'access_token': 'injected\r\nheader: value'}
        with patch(HTTPS, return_value=response_connection(invalid)) as https:
            self.assertEqual(self.adapter.deliver(TEAMS_USER, MESSAGE), ('failed', 'invalid_response'))
            https.assert_called_once_with('login.microsoftonline.com', timeout=5)
        with patch(HTTPS) as https:
            self.assertEqual(self.adapter.deliver('employee@example.invalid', MESSAGE), ('failed', 'configuration'))
            https.assert_not_called()
