import hashlib
import hmac
import json
import socket
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.control.webhook_models import WebhookDelivery
from apps.password_manager import webhooks
from utils.audit_logger import get_audit_logger
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.realms import use_realm


SUBSCRIPTION_SECRET = 'test-webhook-signing-key-of-at-least-32-bytes'


def subscription(host):
    return {
        'name': 'audit-sink', 'url': f'https://{host}/audit', 'secret': SUBSCRIPTION_SECRET,
        'events': ['ldap_operation'],
    }


def config_data():
    return {
        'notifications': {'webhooks': {'subscriptions': [subscription('global.example')]}},
        'realms': {
            'east': {'notifications': {'webhooks': {'subscriptions': [subscription('east.example')]}}},
            'west': {'notifications': {'webhooks': {'subscriptions': [subscription('west.example')]}}},
            'empty': {},
        },
    }


class WebhookEndpointTests(SimpleTestCase):
    def test_config_rejects_unsafe_urls_and_keeps_the_error_redacted(self):
        data = config_data()
        config = ConfigManager()
        config._config = data
        settings = data['realms']['east']['notifications']['webhooks']['subscriptions'][0]
        for url in (
            'http://west.example/audit', 'https://user:do-not-log@west.example/audit',
            'https://127.0.0.1/private', 'https://[::1]/private', 'https://[64:ff9b::a9fe:a9fe]/private',
            'https://catchall.example/private#fragment',
        ):
            with self.subTest(url=url):
                settings['url'] = url
                with self.assertRaises(ConfigurationError) as captured:
                    webhooks.webhook_subscriptions(config, 'east')
                self.assertNotIn(url, str(captured.exception))
        self.assertEqual(webhooks.webhook_subscriptions(config, 'empty'), {})

    def test_dns_rejects_mixed_public_and_private_answers(self):
        results = [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('93.184.216.34', 443)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('169.254.169.254', 443)),
        ]
        with patch.object(webhooks.socket, 'getaddrinfo', return_value=results):
            with self.assertRaises(webhooks.WebhookEndpointError):
                webhooks._resolve_host('collector.example', 443)

    def test_pins_connection_and_returns_redirect_status_without_following_it(self):
        with patch.object(webhooks, '_resolve_host', return_value='93.184.216.34') as resolve:
            with patch.object(webhooks, '_PinnedHTTPSConnection') as connection:
                connection.return_value.getresponse.return_value.status = 307
                self.assertEqual(webhooks._post('https://collector.example/events?source=sspp', b'{}', {}), 307)
        resolve.assert_called_once_with('collector.example', 443)
        connection.assert_called_once_with('collector.example', 443, '93.184.216.34')
        connection.return_value.request.assert_called_once_with('POST', '/events?source=sspp', body=b'{}', headers={})
        connection.return_value.close.assert_called_once()

    def test_pinned_socket_preserves_the_hostname_for_tls_verification(self):
        connection = webhooks._PinnedHTTPSConnection('collector.example', 443, '93.184.216.34')
        self.assertEqual(connection.host, 'collector.example')
        self.assertTrue(connection._context.check_hostname)
        with patch.object(webhooks.socket, 'create_connection') as dial:
            connection._create_connection(('collector.example', 443), 5, None)
        dial.assert_called_once_with(('93.184.216.34', 443), 5, None)


@override_settings(CONTROL_ENABLED=True)
class WebhookOutboxTests(TestCase):
    def setUp(self):
        self.config = config_data()
        self.enterContext(patch.object(get_config(), '_config', self.config))
        self.payload = {
            'realm': 'east', 'event': 'ldap_operation', 'event_id': uuid4().hex,
            'created_at': timezone.now().isoformat(), 'actor_id': 'do-not-send', 'credential': 'do-not-send',
        }

    def test_committed_audit_event_enqueues_through_the_normal_logger(self):
        with use_realm('east'):
            with patch.object(webhooks, '_post') as post:
                with self.captureOnCommitCallbacks(execute=True):
                    get_audit_logger().log_ldap_operation('change_password', 'staff1', 'success')
                    self.assertFalse(WebhookDelivery.objects.exists())
        post.assert_not_called()
        queued = WebhookDelivery.objects.get()
        self.assertEqual(queued.realm, 'east')
        self.assertEqual(queued.event_type, 'ldap_operation')

    def test_enqueues_without_network_and_delivers_only_the_scoped_signed_metadata(self):
        with patch.object(webhooks, '_post', return_value=204) as post:
            webhooks.dispatch_audit_event(self.payload)
            webhooks.dispatch_audit_event(self.payload)
            webhooks.dispatch_audit_event(dict(self.payload, realm='west'))
            webhooks.dispatch_audit_event(dict(self.payload, realm='empty'))
            webhooks.dispatch_audit_event(dict(self.payload, event='oauth_success'))
            post.assert_not_called()
            self.assertEqual(WebhookDelivery.objects.count(), 2)

            with self.assertRaisesMessage(CommandError, '请用 --realm 指定有效的目录域'):
                call_command('dispatch_webhooks')
            call_command('dispatch_webhooks', '--realm', 'east', stdout=StringIO())
            call_command('dispatch_webhooks', '--realm', 'east', stdout=StringIO())
        post.assert_called_once()

        url, body, headers = post.call_args.args
        self.assertEqual(url, 'https://east.example/audit')
        self.assertEqual(json.loads(body), {key: self.payload[key] for key in ('realm', 'event', 'event_id', 'created_at')})
        signed = headers['X-Webhook-Timestamp'].encode('ascii') + b'.' + body
        expected = hmac.new(SUBSCRIPTION_SECRET.encode(), signed, hashlib.sha256).hexdigest()
        self.assertEqual(headers['X-Webhook-Signature'], 'v1=' + expected)
        self.assertEqual(headers['Idempotency-Key'], self.payload['event_id'])
        self.assertEqual(WebhookDelivery.objects.get(realm='east').state, 'delivered')
        self.assertEqual(WebhookDelivery.objects.get(realm='west').state, 'pending')

    def test_changed_subscription_destination_discards_queued_events(self):
        webhooks.dispatch_audit_event(self.payload)
        self.config['realms']['east']['notifications']['webhooks']['subscriptions'][0]['url'] = 'https://west.example/audit'
        with patch.object(webhooks, '_post') as post:
            counts = webhooks.deliver_webhooks('east', 10)
        post.assert_not_called()
        self.assertEqual(counts['discarded'], 1)
        self.assertEqual(WebhookDelivery.objects.get().state, 'discarded')

    def test_transient_failure_retries_and_claim_prevents_concurrent_duplicate(self):
        webhooks.dispatch_audit_event(self.payload)

        def respond(*_args):
            self.assertEqual(webhooks.deliver_webhooks('east', 10), {})
            return 503

        with patch.object(webhooks, '_post', side_effect=respond) as post:
            self.assertEqual(webhooks.deliver_webhooks('east', 10)['retry'], 1)
        post.assert_called_once()
        row = WebhookDelivery.objects.get()
        self.assertEqual(row.state, 'pending')
        self.assertEqual(row.attempts, 1)
        self.assertGreater(row.next_attempt_at, timezone.now())
        WebhookDelivery.objects.filter(pk=row.pk).update(next_attempt_at=timezone.now())
        with patch.object(webhooks, '_post', return_value=302):
            self.assertEqual(webhooks.deliver_webhooks('east', 10)['failed'], 1)
        row.refresh_from_db()
        self.assertEqual(row.state, 'failed')
        self.assertEqual(row.attempts, 2)
