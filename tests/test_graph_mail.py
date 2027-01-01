import base64
import json
from copy import deepcopy
from datetime import timedelta
from email import policy
from email.parser import BytesParser
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs

from django.core.mail import EmailMessage, EmailMultiAlternatives, send_mail
from django.test import SimpleTestCase, override_settings
from django.utils import timezone
from django.utils.translation import override as language_override

from apps.password_manager.notifications import Recipient, deliver_expiry_reminder, deliver_notification_test, notify_operation
from apps.password_manager.recovery_otp import send_otp
from tests.test_notifications import directory_adapter
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import _graph_mail_settings, build_runtime_settings
from utils.config.managed_runtime import managed_runtime_changes
from utils.graph_mail import GRAPH_BACKEND, GraphMailError


TENANT = '12db5120-846e-4656-9364-6ddae97ba496'
APP = '85689aae-28d5-4499-834e-2ce574c19ce4'
SENDER = 'passwords@example.invalid'
RECIPIENT = 'employee@example.invalid'
ENVIRONMENT = {
    'SSPP_EMAIL_BACKEND': 'graph', 'SSPP_GRAPH_TENANT_ID': TENANT, 'SSPP_GRAPH_CLIENT_ID': APP,
    'SSPP_GRAPH_CLIENT_SECRET': 'offline-client-secret~+/', 'SSPP_GRAPH_SENDER': SENDER,
}


class GraphMailSettingsTests(SimpleTestCase):
    def test_explicit_deployment_backend_keeps_smtp_default(self):
        self.assertEqual(_graph_mail_settings({}, debug=True, mock_enabled=False), {})
        self.assertEqual(_graph_mail_settings(
            {**ENVIRONMENT, 'SSPP_EMAIL_BACKEND': 'smtp'}, debug=True, mock_enabled=True,
        ), {})
        for field, value in (
            ('SSPP_EMAIL_BACKEND', 'some.module.EmailBackend'),
            ('SSPP_GRAPH_TENANT_ID', 'common'), ('SSPP_GRAPH_CLIENT_ID', '../token'),
            ('SSPP_GRAPH_CLIENT_SECRET', ''), ('SSPP_GRAPH_CLIENT_SECRET', 'private-fixture\nvalue'),
            ('SSPP_GRAPH_SENDER', f'Password Service <{SENDER}>'),
            ('SSPP_GRAPH_SENDER', 'passwords@localhost'),
        ):
            with self.subTest(field=field), self.assertRaises(ConfigurationError) as failure:
                _graph_mail_settings({**ENVIRONMENT, field: value}, debug=False, mock_enabled=False)
            self.assertEqual(failure.exception.field, field)
            self.assertNotIn('private-fixture', str(failure.exception))

    def test_rejects_graph_in_debug_mock_and_test_deployments(self):
        for kwargs in (
            {'debug': True, 'mock_enabled': False}, {'debug': False, 'mock_enabled': True},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ConfigurationError):
                _graph_mail_settings(ENVIRONMENT, **kwargs)
        for name in ('dev', 'test'):
            with self.subTest(environment=name), self.assertRaises(ConfigurationError):
                _graph_mail_settings({**ENVIRONMENT, 'APP_ENV': name}, debug=False, mock_enabled=False)

    def test_graph_runtime_enables_email_recovery_without_valid_smtp_credentials(self):
        config = ConfigManager()
        config._config = deepcopy(get_config().to_dict())
        config._config['app'].update(debug=False, allowed_hosts=['password.example.invalid'])
        config._config['auth'] = {'providers': [], 'directory_login': True}
        config._config['oauth']['home_url'] = 'https://password.example.invalid'
        config._config['ldap']['security'].update(validate_permissions_on_startup=True, validation_mode='strict')
        config._config['recovery'] = {'reset': ['email'], 'directory': {'email_attribute': 'mail'}}
        config._config['notifications']['email'].update(host_user='unused-smtp-user', host_password='')

        with self.assertRaisesMessage(ConfigurationError, 'notifications.email'):
            build_runtime_settings(config, {})
        baseline = build_runtime_settings(config, ENVIRONMENT)
        self.assertEqual(baseline['EMAIL_BACKEND'], GRAPH_BACKEND)
        self.assertEqual(baseline['DEFAULT_FROM_EMAIL'], SENDER)
        config._config['notifications']['email']['from_email'] = 'ignored-smtp@example.invalid'
        effective = build_runtime_settings(config, ENVIRONMENT)
        self.assertEqual(managed_runtime_changes(baseline, effective), {})


@override_settings(
    EMAIL_BACKEND=GRAPH_BACKEND, DEBUG=False, MOCK_ENABLED=False,
    DEFAULT_FROM_EMAIL=SENDER, SSPP_GRAPH_SENDER=SENDER, SSPP_GRAPH_TENANT_ID=TENANT,
    SSPP_GRAPH_CLIENT_ID=APP, SSPP_GRAPH_CLIENT_SECRET=ENVIRONMENT['SSPP_GRAPH_CLIENT_SECRET'],
    SSPP_NOTIFICATION_LANGUAGE='en',
)
class GraphMailTransportTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch('utils.graph_mail._token_cache', None))
        self.https = self.enterContext(patch('utils.graph_mail.http.client.HTTPSConnection'))
        self.connection = self.https.return_value
        self.sleep = self.enterContext(patch('utils.graph_mail.time.sleep'))

    def response(self, status, *, retry=None, raw=b''):
        response = Mock(status=status)
        response.getheader.return_value = retry
        response.read.return_value = raw
        return response

    def token(self, value='fixture.graph.token'):
        return self.response(200, raw=json.dumps({
            'access_token': value, 'expires_in': 3600, 'token_type': 'Bearer',
        }).encode('utf-8'))

    def email(self, request):
        return BytesParser(policy=policy.default).parsebytes(base64.b64decode(request.kwargs['body']))

    def test_recovery_otp_uses_fixed_public_endpoints_and_mime(self):
        accepted = self.response(202)
        self.connection.getresponse.side_effect = [self.token(), accepted]
        with language_override('en'):
            self.assertTrue(send_otp('email', RECIPIENT, '314159'))
        token, graph = self.connection.request.call_args_list
        self.assertEqual(self.https.call_args_list, [
            call('login.microsoftonline.com', timeout=5), call('graph.microsoft.com', timeout=5),
        ])
        self.assertEqual(token.args, ('POST', f'/{TENANT}/oauth2/v2.0/token'))
        self.assertEqual(parse_qs(token.kwargs['body'].decode('ascii')), {
            'client_id': [APP], 'client_secret': [ENVIRONMENT['SSPP_GRAPH_CLIENT_SECRET']],
            'grant_type': ['client_credentials'], 'scope': ['https://graph.microsoft.com/.default'],
        })
        self.assertEqual(graph.args, ('POST', '/v1.0/users/passwords%40example.invalid/sendMail'))
        self.assertEqual(graph.kwargs['headers'], {'Content-Type': 'text/plain', 'Authorization': 'Bearer fixture.graph.token'})
        message = self.email(graph)
        self.assertEqual(message['From'], SENDER)
        self.assertEqual(message['To'], RECIPIENT)
        self.assertIn('314159', message.get_content())
        accepted.read.assert_not_called()

    def test_notification_paths_share_token_and_report_accepted(self):
        self.connection.getresponse.side_effect = [self.token(), *(self.response(202) for _ in range(3))]
        with override_settings(PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=True), patch(
            'utils.ldap.factory.LDAPFactory.create_adapter', return_value=directory_adapter(),
        ):
            self.assertTrue(notify_operation('staff1', 'change', stable_id='entry-1'))
        recipient = Recipient(RECIPIENT)
        self.assertEqual(deliver_expiry_reminder(recipient, timezone.now() + timedelta(days=1)), ('accepted', ''))
        self.assertEqual(deliver_notification_test(recipient), 'accepted')
        requests = self.connection.request.call_args_list
        self.assertEqual(len(requests), 4)
        self.assertEqual([self.email(request)['Subject'] for request in requests[1:]], [
            'Password changed', 'Password expiry reminder', 'Self-Service Password Platform notification test',
        ])

    def test_supports_multipart_messages_without_changing_sender(self):
        self.connection.getresponse.side_effect = [self.token(), self.response(202)]
        message = EmailMultiAlternatives('Subject', 'Plain version', to=[RECIPIENT], bcc=['bcc@example.invalid'])
        message.attach_alternative('<p>HTML version</p>', 'text/html')
        self.assertEqual(message.send(), 1)
        sent = self.email(self.connection.request.call_args)
        self.assertEqual(sent['Bcc'], 'bcc@example.invalid')
        self.assertEqual(sent.get_body(preferencelist=('html',)).get_content().strip(), '<p>HTML version</p>')

    def test_rejects_other_from_and_debug_or_mock_without_network(self):
        for message in (
            EmailMessage('Subject', 'Body', 'alternate@example.invalid', [RECIPIENT]),
            EmailMessage('Subject', 'Body', to=[RECIPIENT], headers={'Sender': 'alternate@example.invalid'}),
        ):
            self.assertEqual(message.send(fail_silently=True), 0)
        for setting in ('DEBUG', 'MOCK_ENABLED'):
            with override_settings(**{setting: True}):
                self.assertEqual(send_mail('Subject', 'Private content', None, [RECIPIENT], fail_silently=True), 0)
        self.https.assert_not_called()

    def test_refreshes_rejected_token_and_respects_bounded_throttling(self):
        self.connection.getresponse.side_effect = [
            self.token(), self.response(401), self.token('another.fixture.token'),
            self.response(429, retry='2'), self.response(202),
        ]
        self.assertEqual(send_mail('Subject', 'Body', None, [RECIPIENT]), 1)
        self.sleep.assert_called_once_with(2)
        self.assertEqual(self.connection.request.call_count, 5)
        self.assertEqual(self.connection.request.call_args.kwargs['headers']['Authorization'], 'Bearer another.fixture.token')

    def test_rejection_and_ambiguous_results_are_not_retried(self):
        for status, retry, expected in (
            (403, None, ('failed', 'rejected')), (429, '120', ('failed', 'rejected')),
            (200, None, ('unknown', 'ambiguous')), (307, None, ('unknown', 'ambiguous')),
            (408, None, ('unknown', 'ambiguous')), (503, None, ('unknown', 'ambiguous')),
        ):
            with self.subTest(status=status), patch('utils.graph_mail._token_cache', None):
                self.connection.reset_mock()
                self.connection.getresponse.side_effect = [self.token(), self.response(status, retry=retry)]
                self.assertEqual(deliver_expiry_reminder(Recipient(RECIPIENT), timezone.now() + timedelta(days=1)), expected)
                self.assertEqual(self.connection.request.call_count, 2)
        self.sleep.assert_not_called()

    def test_transport_phase_distinguishes_connect_failure_from_unknown_submission(self):
        self.connection.connect.side_effect = [None, TimeoutError('private network error')]
        self.connection.getresponse.side_effect = [self.token()]
        self.assertEqual(deliver_expiry_reminder(
            Recipient(RECIPIENT), timezone.now() + timedelta(days=1),
        ), ('failed', 'transport'))
        self.connection.connect.side_effect = None
        self.connection.getresponse.side_effect = [TimeoutError('private network error')]
        self.assertEqual(deliver_expiry_reminder(
            Recipient(RECIPIENT), timezone.now() + timedelta(days=1),
        ), ('unknown', 'transport'))

    def test_invalid_token_response_does_not_leak_secrets_or_send_mail(self):
        self.connection.getresponse.side_effect = [self.token('fixture\nsecret-token')]
        with self.assertLogs('utils.graph_mail', 'WARNING') as logs, self.assertRaises(GraphMailError) as error:
            send_mail('Subject', 'Private content', None, [RECIPIENT])
        message = '\n'.join([*logs.output, str(error.exception)])
        for value in (SENDER, RECIPIENT, 'Private content', 'private', 'secret-token', ENVIRONMENT['SSPP_GRAPH_CLIENT_SECRET']):
            self.assertNotIn(value, message)
        self.https.assert_called_once_with('login.microsoftonline.com', timeout=5)
