import hashlib
import hmac
import http.client
import ipaddress
import json
import logging
import re
import socket
import ssl
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from queue import Empty, Queue
from threading import BoundedSemaphore, Thread, Timer
from urllib.parse import urlsplit
from uuid import UUID

from django.conf import settings
from django.db.models import F
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from utils.config import get_config
from utils.config.config_manager import ConfigurationError


logger = logging.getLogger(__name__)
_NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,62}\Z')
_HOST_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z', re.ASCII)
_IPV6_UNICAST = ipaddress.ip_network('2000::/3')
_DNS_SLOTS = BoundedSemaphore(4)
_TIMEOUT = 5
_LEASE_SECONDS = 90
_MAX_ATTEMPTS = 5


class WebhookEndpointError(ValueError):
    pass


@dataclass(frozen=True)
class Subscription:
    name: str
    url: str = field(repr=False)
    secret: str = field(repr=False)
    events: frozenset

    @property
    def endpoint_hash(self):
        return hashlib.sha256(self.url.encode('ascii')).hexdigest()


def _split_endpoint(url):
    if (not isinstance(url, str) or not 1 <= len(url) <= 2048
            or any(not 33 <= ord(char) <= 126 for char in url) or '\\' in url or '#' in url):
        raise WebhookEndpointError('Webhook 地址无效')
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise WebhookEndpointError('Webhook 地址无效') from None
    if (parts.scheme != 'https' or not host or parts.username is not None
            or parts.password is not None or port == 0 or '%' in host):
        raise WebhookEndpointError('Webhook 必须使用无用户凭据的 HTTPS 地址')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split('.')
        if len(labels) < 2 or len(host) > 253 or any(not _HOST_LABEL.fullmatch(label) for label in labels):
            raise WebhookEndpointError('Webhook 主机名无效') from None
    else:
        if not _public_address(address):
            raise WebhookEndpointError('Webhook 仅支持公网地址')
    return parts


def _public_address(address):
    if not address.is_global or address.is_multicast or address.is_reserved:
        return False
    if address.version == 6:
        # Restrict to global unicast and exclude transition mechanisms that embed an IPv4 address.
        return address in _IPV6_UNICAST and address.sixtofour is None and address.teredo is None
    return True


def webhook_subscriptions(config, realm):
    """Validate and return subscriptions admitted to exactly this realm, without network I/O."""
    if realm not in config.realm_names():
        return {}
    root = f'realms.{realm}.' if config.has_realms else ''
    field = 'notifications.webhooks.subscriptions'
    entries = config.get(root + field, [])
    if not isinstance(entries, list):
        raise ConfigurationError(field, '此项必须为订阅列表')
    if not entries:
        return {}
    from utils.audit_logger import AUDIT_EVENT_TYPES

    subscriptions = {}
    for index, entry in enumerate(entries):
        item = f'{field}[{index}]'
        if not isinstance(entry, dict):
            raise ConfigurationError(item, '订阅必须为映射')
        name, url, secret, events = (entry.get(key) for key in ('name', 'url', 'secret', 'events'))
        if not isinstance(name, str) or not _NAME.fullmatch(name) or name in subscriptions:
            raise ConfigurationError(f'{item}.name', '此项必须为唯一的订阅名称')
        try:
            _split_endpoint(url)
        except WebhookEndpointError as error:
            raise ConfigurationError(f'{item}.url', str(error)) from None
        if not isinstance(secret, str) or len(secret.encode('utf-8')) < 32 or not secret.strip():
            raise ConfigurationError(f'{item}.secret', '签名密钥需要至少 32 字节')
        if not isinstance(events, list) or not events or any(
            not isinstance(event, str) or event not in AUDIT_EVENT_TYPES for event in events
        ):
            raise ConfigurationError(f'{item}.events', '订阅必须指定已支持的审计事件')
        subscriptions[name] = Subscription(name, url, secret, frozenset(events))
    return subscriptions


def dispatch_audit_event(payload):
    """Enqueue a committed audit event. This path never contacts a subscriber."""
    try:
        realm = payload['realm']
        subscriptions = webhook_subscriptions(get_config(), realm)
        event_type = payload['event']
        matching = [item for item in subscriptions.values() if event_type in item.events]
        if not matching:
            return 0
        event_id, occurred_at = UUID(payload['event_id']), parse_datetime(payload['created_at'])
        if occurred_at is None or timezone.is_naive(occurred_at):
            return 0
        from apps.control.webhook_models import WebhookDelivery

        WebhookDelivery.objects.bulk_create([
            WebhookDelivery(
                realm=realm, subscription=item.name, endpoint_hash=item.endpoint_hash,
                event_id=event_id, event_type=event_type, occurred_at=occurred_at,
            ) for item in matching
        ], ignore_conflicts=True)
        return len(matching)
    except Exception:
        logger.warning('审计事件进入 Webhook 出箱失败')
        return 0


def _resolve_host(host, port):
    if not _DNS_SLOTS.acquire(blocking=False):
        raise TimeoutError('DNS resolver busy')
    result = Queue(maxsize=1)

    def resolve():
        try:
            result.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError as error:
            result.put(error)
        finally:
            _DNS_SLOTS.release()

    thread = Thread(target=resolve, daemon=True)
    try:
        thread.start()
    except Exception:
        _DNS_SLOTS.release()
        raise
    try:
        records = result.get(timeout=_TIMEOUT)
    except Empty:
        raise TimeoutError('DNS lookup timed out') from None
    if isinstance(records, OSError):
        raise records
    addresses = [ipaddress.ip_address(record[4][0]) for record in records]
    if not addresses or not all(_public_address(address) for address in addresses):
        raise WebhookEndpointError('Webhook DNS 包含非公网地址')
    return str(addresses[0])


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, hostname, port, address):
        super().__init__(hostname, port, timeout=_TIMEOUT, context=ssl.create_default_context())

        def connect_to_address(destination, timeout, source_address):
            return socket.create_connection((address, destination[1]), timeout, source_address)

        self._create_connection = connect_to_address


def _interrupt_connection(connection):
    connected = connection.sock
    if connected is not None:
        try:
            connected.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def _post(url, body, headers):
    endpoint = _split_endpoint(url)
    port = endpoint.port or 443
    address = _resolve_host(endpoint.hostname, port)
    connection = _PinnedHTTPSConnection(endpoint.hostname, port, address)
    target = endpoint.path or '/'
    if endpoint.query:
        target += '?' + endpoint.query
    deadline = Timer(_TIMEOUT, _interrupt_connection, args=(connection,))
    deadline.daemon = True
    deadline.start()
    try:
        connection.request('POST', target, body=body, headers=headers)
        return connection.getresponse().status
    finally:
        deadline.cancel()
        connection.close()


def _signed_request(delivery, subscription, now):
    event_id = delivery.event_id.hex
    body = json.dumps({
        'event': delivery.event_type,
        'event_id': event_id,
        'realm': delivery.realm,
        'created_at': delivery.occurred_at.isoformat(),
    }, separators=(',', ':'), sort_keys=True).encode('utf-8')
    timestamp = str(int(now.timestamp()))
    signature = hmac.new(subscription.secret.encode('utf-8'), timestamp.encode('ascii') + b'.' + body, 'sha256')
    return body, {
        'Content-Type': 'application/json',
        'Idempotency-Key': event_id,
        'X-Webhook-Timestamp': timestamp,
        'X-Webhook-Signature': 'v1=' + signature.hexdigest(),
    }


def deliver_webhooks(realm, limit):
    """Process due submissions in a realm and lease each row before attempting delivery."""
    from apps.control.webhook_models import WebhookDelivery

    state = WebhookDelivery.State
    subscriptions = webhook_subscriptions(get_config(), realm)
    if not subscriptions and not getattr(settings, 'CONTROL_ENABLED', False):
        return Counter()
    pending = WebhookDelivery.objects.filter(realm=realm, state=state.PENDING)
    ready = pending.filter(next_attempt_at__lte=timezone.now()).order_by('next_attempt_at', 'pk')
    counts = Counter()
    for delivery in list(ready[:limit]):
        candidate = pending.filter(pk=delivery.pk, attempts=delivery.attempts, next_attempt_at__lte=timezone.now())
        subscription = subscriptions.get(delivery.subscription)
        if (subscription is None or delivery.event_type not in subscription.events
                or subscription.endpoint_hash != delivery.endpoint_hash):
            counts['discarded'] += candidate.update(state=state.DISCARDED, finished_at=timezone.now())
            continue
        if delivery.attempts >= _MAX_ATTEMPTS:
            counts['failed'] += candidate.update(state=state.FAILED, finished_at=timezone.now())
            continue
        if not candidate.update(
            attempts=F('attempts') + 1, next_attempt_at=timezone.now() + timedelta(seconds=_LEASE_SECONDS),
        ):
            continue

        result = _send_delivery(delivery, subscription)
        attempts = delivery.attempts + 1
        leased = pending.filter(pk=delivery.pk, attempts=attempts)
        if result == 'retry' and attempts < _MAX_ATTEMPTS:
            counts['retry'] += leased.update(next_attempt_at=timezone.now() + timedelta(minutes=2 ** (attempts - 1)))
        else:
            terminal_state = state.DELIVERED if result == 'sent' else state.FAILED
            counts[terminal_state] += leased.update(state=terminal_state, finished_at=timezone.now())
    return counts


def _send_delivery(delivery, subscription):
    body, headers = _signed_request(delivery, subscription, timezone.now())
    try:
        status = _post(subscription.url, body, headers)
    except (WebhookEndpointError, ssl.SSLCertVerificationError):
        return 'failed'
    except (OSError, http.client.HTTPException):
        return 'retry'

    if 200 <= status < 300:
        return 'sent'
    if status in (408, 429) or 500 <= status < 600:
        return 'retry'
    return 'failed'
