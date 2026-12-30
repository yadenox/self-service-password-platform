"""Exercise audit Webhooks against an ephemeral HTTPS receiver on WSL loopback."""

import hmac
import json
import os
import ssl
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from threading import Thread
from time import time
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.control.audit_models import AuditEvent
from apps.control.webhook_models import WebhookDelivery
from apps.password_manager import webhooks
from utils.audit_logger import get_audit_logger
from utils.config import get_config
from utils.config.realms import use_realm


HOSTNAME = 'webhook-receiver.example'
LOOPBACK = '127.0.0.1'
REALM = 'webhook-lab'


class ReceiverHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.paths.append(self.path)
        body = self.rfile.read(int(self.headers['Content-Length']))
        timestamp = self.headers.get('X-Webhook-Timestamp', '')
        idempotency_key = self.headers.get('Idempotency-Key')
        try:
            event = json.loads(body)
            fresh = abs(time() - int(timestamp)) <= 300
            expected = hmac.digest(self.server.secret, timestamp.encode('ascii') + b'.' + body, 'sha256')
        except (AttributeError, ValueError):
            self._reply(400)
            return

        if not fresh or not hmac.compare_digest(
            self.headers.get('X-Webhook-Signature', ''), 'v1=' + expected.hex(),
        ):
            self._reply(401)
            return
        if event['realm'] != REALM or idempotency_key != event['event_id']:
            self._reply(400)
            return

        self.server.verified_events.append(event)
        if self.path == '/redirect':
            self._reply(307, location=f'https://{HOSTNAME}:{self.server.server_port}/redirect-target')
            return

        first_delivery = idempotency_key not in self.server.accepted_events
        self.server.accepted_events.setdefault(idempotency_key, event)
        self._reply(503 if first_delivery and self.server.reject_first_ack else 204)

    def _reply(self, status, *, location=None):
        self.send_response(status)
        if location is not None:
            self.send_header('Location', location)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, _format, *_args):
        pass


@override_settings(CONTROL_ENABLED=True)
class LocalWebhookReceiverTests(TransactionTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        directory = Path(cls.enterClassContext(TemporaryDirectory(prefix='sspp-webhook-lab-')))
        cls.certificate = directory / 'receiver.pem'
        cls.private_key = directory / 'receiver.key'
        cls.empty_trust_dir = directory / 'empty-trust'
        cls.empty_trust_dir.mkdir()
        subprocess.run([
            'openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
            '-subj', f'/CN={HOSTNAME}', '-addext', f'subjectAltName=DNS:{HOSTNAME}',
            '-keyout', str(cls.private_key), '-out', str(cls.certificate),
        ], check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)

    def setUp(self):
        secret = token_hex(32)
        self.receiver = ThreadingHTTPServer((LOOPBACK, 0), ReceiverHandler)
        self.addCleanup(self.receiver.server_close)
        self.receiver.secret = secret.encode('ascii')
        self.receiver.paths = []
        self.receiver.verified_events = []
        self.receiver.accepted_events = {}
        self.receiver.reject_first_ack = False
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(self.certificate, self.private_key)
        self.receiver.socket = tls.wrap_socket(self.receiver.socket, server_side=True)
        thread = Thread(target=self.receiver.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, timeout=5)
        self.addCleanup(self.receiver.shutdown)

        self.subscription = {
            'name': 'local-receiver', 'url': self._url('/receive'), 'secret': secret, 'events': ['ldap_operation'],
        }
        self.enterContext(patch.object(get_config(), '_config', {
            'realms': {REALM: {'notifications': {'webhooks': {'subscriptions': [self.subscription]}}}},
        }))
        # Replace only DNS resolution for the synthetic name and the listener's ephemeral port.
        self.enterContext(patch.object(webhooks, '_resolve_host', side_effect=self._resolve_local))
        self.enterContext(patch.dict(os.environ, {
            'SSL_CERT_FILE': str(self.certificate), 'SSL_CERT_DIR': str(self.empty_trust_dir),
        }))

    def _url(self, path):
        return f'https://{HOSTNAME}:{self.receiver.server_port}{path}'

    def _resolve_local(self, hostname, port):
        self.assertEqual((hostname, port), (HOSTNAME, self.receiver.server_port))
        return LOOPBACK

    def _queue_audit_event(self):
        with use_realm(REALM):
            get_audit_logger().log_ldap_operation('change_password', 'synthetic-staff', 'success')
        row = WebhookDelivery.objects.get()
        self.assertTrue(AuditEvent.objects.filter(realm=REALM, event_id=row.event_id).exists())
        self.assertEqual(self.receiver.paths, [])
        return row

    def _dispatch(self):
        call_command('dispatch_webhooks', '--realm', REALM, stdout=StringIO())

    def test_delivers_the_committed_audit_event_with_a_valid_signature(self):
        row = self._queue_audit_event()
        self._dispatch()
        self._dispatch()

        row.refresh_from_db()
        self.assertEqual(row.state, WebhookDelivery.State.DELIVERED)
        self.assertEqual(row.attempts, 1)
        self.assertEqual(self.receiver.paths, ['/receive'])
        self.assertEqual(self.receiver.verified_events, [{
            'event': 'ldap_operation', 'event_id': row.event_id.hex, 'realm': REALM,
            'created_at': row.occurred_at.isoformat(),
        }])

    def test_retries_a_503_with_the_same_idempotency_key(self):
        self.receiver.reject_first_ack = True
        row = self._queue_audit_event()
        self._dispatch()

        row.refresh_from_db()
        self.assertEqual(row.state, WebhookDelivery.State.PENDING)
        self.assertEqual(row.attempts, 1)
        self.assertGreater(row.next_attempt_at, timezone.now())
        self._dispatch()
        self.assertEqual(self.receiver.paths, ['/receive'])

        WebhookDelivery.objects.filter(pk=row.pk).update(next_attempt_at=timezone.now())
        self._dispatch()

        row.refresh_from_db()
        self.assertEqual(row.state, WebhookDelivery.State.DELIVERED)
        self.assertEqual(row.attempts, 2)
        self.assertEqual(self.receiver.paths, ['/receive', '/receive'])
        first, retry = self.receiver.verified_events
        self.assertEqual(first, retry)
        self.assertEqual(self.receiver.accepted_events, {row.event_id.hex: first})

    def test_rejects_an_untrusted_certificate_before_sending_http(self):
        row = self._queue_audit_event()
        missing_certificate = self.empty_trust_dir / 'missing.pem'
        with patch.dict(os.environ, {'SSL_CERT_FILE': str(missing_certificate)}):
            with self.assertRaises(CommandError):
                self._dispatch()

        row.refresh_from_db()
        self.assertEqual(row.state, WebhookDelivery.State.FAILED)
        self.assertEqual(row.attempts, 1)
        self.assertEqual(self.receiver.paths, [])

    def test_does_not_follow_a_redirect_even_to_the_same_receiver(self):
        self.subscription['url'] = self._url('/redirect')
        row = self._queue_audit_event()
        with self.assertRaises(CommandError):
            self._dispatch()

        row.refresh_from_db()
        self.assertEqual(row.state, WebhookDelivery.State.FAILED)
        self.assertEqual(row.attempts, 1)
        self.assertEqual(self.receiver.paths, ['/redirect'])
        self.assertEqual(self.receiver.verified_events[0]['event_id'], row.event_id.hex)
