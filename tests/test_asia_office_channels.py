import json
from unittest.mock import call, patch
from urllib.parse import parse_qs

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from django.test import SimpleTestCase

from apps.password_manager.office_message_providers.googlechat_provider import GoogleChatMessageAdapter
from apps.password_manager.office_message_providers.larksuite_provider import LarkSuiteMessageAdapter
from apps.password_manager.office_notifications import managed_office_message_fields, office_message_adapters
from tests.test_global_office_channels import HTTPS, response_connection
from utils.config.config_manager import ConfigManager


GOOGLE_USER = '123456789012345678901'
GOOGLE_DOMAIN = 'a01b2c3d'
GOOGLE_EMAIL = 'password-notice@workspace-notifications.iam.gserviceaccount.com'
GOOGLE_SCOPE = 'https://www.googleapis.com/auth/chat.bot'
GOOGLE_TOKEN = {'access_token': 'google-access-token', 'token_type': 'Bearer'}
GOOGLE_SPACE = {'name': 'spaces/AAA_Direct', 'spaceType': 'DIRECT_MESSAGE', 'singleUserBotDm': True}
GOOGLE_MEMBER = {'name': f'users/{GOOGLE_USER}', 'domainId': GOOGLE_DOMAIN, 'type': 'HUMAN'}
GOOGLE_MEMBERSHIP = {'state': 'JOINED', 'member': GOOGLE_MEMBER}
GOOGLE_MEMBERS = {'memberships': [GOOGLE_MEMBERSHIP]}
GOOGLE_SENT = {'name': 'spaces/AAA_Direct/messages/test.id'}

LARK_USER = 'ou_0123456789abc'
LARK_CREDENTIALS = {'tenant_key': 'tenant-1', 'app_id': 'cli_0123456789abcdef', 'app_secret': 'lark-test-secret'}
LARK_TOKEN = {'code': 0, 'tenant_access_token': 't-lark-tenant-token'}
LARK_TENANT = {'code': 0, 'data': {'tenant': {'tenant_key': LARK_CREDENTIALS['tenant_key']}}}
LARK_SENT = {'code': 0, 'data': {'message_id': 'om_0123456789abc'}}

MESSAGE = 'Password expires soon\nhttps://portal.example.invalid/'


class AsiaChannelConfigurationTests(SimpleTestCase):
    def test_new_channels_are_discovered_with_bound_secret_fields(self):
        adapters = office_message_adapters()
        self.assertIs(adapters['googlechat'], GoogleChatMessageAdapter)
        self.assertIs(adapters['larksuite'], LarkSuiteMessageAdapter)
        fields = {field.path: field for field in managed_office_message_fields(ConfigManager())}
        for name, secret, targets in (
            ('googlechat', 'service_account_key', ('workspace_domain_id', 'service_account_email')),
            ('larksuite', 'app_secret', ('tenant_key', 'app_id')),
        ):
            with self.subTest(channel=name):
                prefix = f'notifications.office.{name}.'
                self.assertTrue(fields[prefix + secret].secret)
                self.assertTrue(fields[prefix + secret].required_on_target_change)
                self.assertEqual(fields[prefix + secret].credential_targets, tuple(prefix + key for key in targets))
                self.assertEqual(fields[prefix + 'recipient_attribute'].default, '')
                self.assertEqual(adapters[name].message_extension.capabilities, {'operation', 'expiry'})


class GoogleChatMessageTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.private_key = generate_private_key(public_exponent=65537, key_size=2048)
        key_info = {
            'type': 'service_account', 'client_email': GOOGLE_EMAIL, 'private_key_id': 'a' * 40,
            'private_key': cls.private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode(),
            'token_uri': 'https://outside.example.invalid/token',
        }
        cls.credentials = {'workspace_domain_id': GOOGLE_DOMAIN, 'service_account_email': GOOGLE_EMAIL,
                           'service_account_key': json.dumps(key_info)}

    def setUp(self):
        self.adapter = GoogleChatMessageAdapter(self.credentials)

    def test_uses_a_signed_service_account_assertion_and_sends_to_the_verified_workspace_member(self):
        token, lookup, members, send = [response_connection(body) for body in (
            GOOGLE_TOKEN, GOOGLE_SPACE, GOOGLE_MEMBERS, GOOGLE_SENT,
        )]
        with patch(HTTPS, side_effect=(token, lookup, members, send)) as https:
            self.assertEqual(self.adapter.deliver(GOOGLE_USER, MESSAGE), ('accepted', ''))
        self.assertEqual(https.call_args_list, [call('oauth2.googleapis.com', timeout=5)]
                         + [call('chat.googleapis.com', timeout=5)] * 3)
        self.assertEqual(token.request.call_args.args, ('POST', '/token'))
        self.assertEqual(token.request.call_args.kwargs['headers']['Content-Type'], 'application/x-www-form-urlencoded')
        form = parse_qs(token.request.call_args.kwargs['body'].decode('ascii'))
        self.assertEqual(form['grant_type'], ['urn:ietf:params:oauth:grant-type:jwt-bearer'])
        assertion, = form['assertion']
        self.assertEqual(jwt.get_unverified_header(assertion)['kid'], 'a' * 40)
        claims = jwt.decode(assertion, self.private_key.public_key(), algorithms=['RS256'],
                            audience='https://oauth2.googleapis.com/token', issuer=GOOGLE_EMAIL)
        self.assertEqual(claims['scope'], GOOGLE_SCOPE)
        self.assertEqual(claims['exp'] - claims['iat'], 300)
        self.assertNotIn('sub', claims)
        self.assertEqual(lookup.request.call_args.args, ('GET', f'/v1/spaces:findDirectMessage?name=users%2F{GOOGLE_USER}'))
        self.assertEqual(members.request.call_args.args, ('GET', '/v1/spaces/AAA_Direct/members?pageSize=2'))
        self.assertEqual(send.request.call_args.args, ('POST', '/v1/spaces/AAA_Direct/messages'))
        for connection in (lookup, members, send):
            self.assertEqual(connection.request.call_args.kwargs['headers']['Authorization'], 'Bearer google-access-token')
        self.assertEqual(json.loads(send.request.call_args.kwargs['body']), {'text': MESSAGE})

    def test_rejects_non_numeric_recipients_and_a_key_bound_to_another_account(self):
        with patch(HTTPS) as https:
            for recipient in ('employee@example.invalid', 'spaces/AAA_Direct', '123&name=users/456'):
                with self.subTest(recipient=recipient):
                    self.assertEqual(self.adapter.deliver(recipient, MESSAGE), ('failed', 'configuration'))
            mismatched = {**self.credentials, 'service_account_email': 'foreign@project.iam.gserviceaccount.com'}
            self.assertEqual(GoogleChatMessageAdapter(mismatched).deliver(GOOGLE_USER, MESSAGE),
                             ('failed', 'configuration'))
            https.assert_not_called()

    def test_fails_when_google_does_not_return_an_existing_app_dm(self):
        invalid_spaces = ({**GOOGLE_SPACE, 'spaceType': 'SPACE'}, {**GOOGLE_SPACE, 'singleUserBotDm': False},
                          {**GOOGLE_SPACE, 'name': 'spaces/../AAA_Direct'})
        for lookup in [response_connection(body) for body in invalid_spaces] + [response_connection(status=404)]:
            with self.subTest(lookup=lookup), patch(HTTPS, side_effect=(response_connection(GOOGLE_TOKEN), lookup)) as https:
                self.assertEqual(self.adapter.deliver(GOOGLE_USER, MESSAGE), ('failed', 'rejected'))
                self.assertEqual(https.call_count, 2)

    def test_rejects_a_foreign_domain_or_other_human_or_unverified_membership(self):
        for members in (
            {'memberships': [{**GOOGLE_MEMBERSHIP, 'member': {**GOOGLE_MEMBER, 'domainId': 'foreign-domain'}}]},
            {'memberships': [{**GOOGLE_MEMBERSHIP, 'member': {**GOOGLE_MEMBER, 'name': 'users/987'}}]},
            {'memberships': [{**GOOGLE_MEMBERSHIP, 'member': {'name': f'users/{GOOGLE_USER}', 'type': 'HUMAN'}}]},
            {'memberships': [{**GOOGLE_MEMBERSHIP, 'state': 'INVITED'}]},
            {'memberships': [GOOGLE_MEMBERSHIP, GOOGLE_MEMBERSHIP]}, {**GOOGLE_MEMBERS, 'nextPageToken': 'page-2'},
        ):
            with self.subTest(members=members), patch(HTTPS, side_effect=[response_connection(body) for body in (
                    GOOGLE_TOKEN, GOOGLE_SPACE, members)]) as https:
                self.assertEqual(self.adapter.deliver(GOOGLE_USER, MESSAGE), ('failed', 'rejected'))
                self.assertEqual(https.call_count, 3)

    def test_definite_send_rejection_and_uncertain_outcomes(self):
        for send, expected in (
            (response_connection(status=403), ('failed', 'rejected')),
            (response_connection(response_error=TimeoutError(MESSAGE)), ('unknown', 'transport')),
            (response_connection({'name': 'spaces/some-other-space/messages/id'}), ('unknown', 'invalid_response')),
        ):
            prefix = [response_connection(body) for body in (GOOGLE_TOKEN, GOOGLE_SPACE, GOOGLE_MEMBERS)]
            with self.subTest(expected=expected), patch(HTTPS, side_effect=[*prefix, send]) as https:
                with self.assertNoLogs(level='WARNING'):
                    self.assertEqual(self.adapter.deliver(GOOGLE_USER, MESSAGE), expected)
                self.assertEqual(https.call_count, 4)


class LarkSuiteMessageTests(SimpleTestCase):
    def setUp(self):
        self.adapter = LarkSuiteMessageAdapter(LARK_CREDENTIALS)

    def test_sends_to_the_app_scoped_open_id_after_verifying_the_tenant(self):
        token, tenant, send = [response_connection(body) for body in (LARK_TOKEN, LARK_TENANT, LARK_SENT)]
        with patch(HTTPS, side_effect=(token, tenant, send)) as https:
            self.assertEqual(self.adapter.deliver(LARK_USER, MESSAGE), ('accepted', ''))
        self.assertEqual(https.call_args_list, [call('open.larksuite.com', timeout=5)] * 3)
        self.assertEqual(token.request.call_args.args, ('POST', '/open-apis/auth/v3/tenant_access_token/internal'))
        self.assertEqual(json.loads(token.request.call_args.kwargs['body']), {
            'app_id': LARK_CREDENTIALS['app_id'], 'app_secret': LARK_CREDENTIALS['app_secret'],
        })
        self.assertEqual(tenant.request.call_args.args, ('GET', '/open-apis/tenant/v2/tenant/query'))
        self.assertEqual(send.request.call_args.args, ('POST', '/open-apis/im/v1/messages?receive_id_type=open_id'))
        for connection in (tenant, send):
            self.assertEqual(connection.request.call_args.kwargs['headers']['Authorization'], 'Bearer t-lark-tenant-token')
        body = json.loads(send.request.call_args.kwargs['body'])
        self.assertEqual(body['receive_id'], LARK_USER)
        self.assertEqual(body['msg_type'], 'text')
        self.assertEqual(json.loads(body['content']), {'text': MESSAGE})

    def test_invalid_destinations_do_not_call_lark(self):
        with patch(HTTPS) as https:
            for address in ('oc_group123', 'employee@example.invalid', 'on_union789', f'{LARK_USER},ou_other'):
                with self.subTest(address=address):
                    self.assertEqual(self.adapter.deliver(address, MESSAGE), ('failed', 'configuration'))
            https.assert_not_called()

    def test_wrong_tenant_or_unknown_tenant_stops_before_sending(self):
        for payload in ({'code': 0, 'data': {'tenant': {'tenant_key': 'tenant-2'}}}, {'code': 0, 'data': {}}):
            with self.subTest(payload=payload), patch(HTTPS, side_effect=(response_connection(LARK_TOKEN),
                                                                         response_connection(payload))) as https:
                self.assertEqual(self.adapter.deliver(LARK_USER, MESSAGE), ('failed', 'rejected'))
                self.assertEqual(https.call_count, 2)

    def test_pending_and_unknown_outcomes_are_never_retried(self):
        for send, expected in (
            (response_connection({'code': 230049}, status=400), ('unknown', 'transport')),
            (response_connection({'code': 230049}), ('unknown', 'transport')),
            (response_connection({'code': 230038}, status=400), ('failed', 'rejected')),
            (response_connection(b'{incomplete', status=400), ('unknown', 'invalid_response')),
            (response_connection({'code': 230013}), ('failed', 'rejected')),
            (response_connection({'code': 999999}), ('unknown', 'transport')),
            (response_connection({'code': 0, 'data': {}}), ('unknown', 'invalid_response')),
            (response_connection(status=502), ('unknown', 'transport')),
            (response_connection(response_error=TimeoutError(MESSAGE)), ('unknown', 'transport')),
        ):
            prefix = [response_connection(body) for body in (LARK_TOKEN, LARK_TENANT)]
            with self.subTest(expected=expected), patch(HTTPS, side_effect=[*prefix, send]) as https:
                self.assertEqual(self.adapter.deliver(LARK_USER, MESSAGE), expected)
                self.assertEqual(https.call_count, 3)
