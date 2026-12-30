"""Short-lived inbox for independent recovery codes generated in Mock mode."""

import json
import re
from base64 import urlsafe_b64encode
from datetime import datetime, timezone
from math import ceil, isfinite
from random import random
from secrets import token_hex
from time import sleep, time

from cryptography.fernet import Fernet, InvalidToken
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.utils.crypto import salted_hmac

from apps.password_manager.mock_scope import mock_identity_allowed
from utils.config import get_config
from utils.config.mock import mock_channel, mock_enabled
from utils.config.realms import current_realm
from utils.config.recovery import recovery_policy
from utils.rate_limiter import cache_supports_atomic_operations
from utils.sms.code_manager import DeliveryCodeManager


_CHANNELS = ('email', 'sms')
_PURPOSES = ('reset', 'unlock')
_WINDOW_SECONDS = 600
_MESSAGE_LIMIT = 50
_CHALLENGE_PATTERN = re.compile(r'mock-recovery-(email|sms):challenge:[A-Za-z0-9_-]{1,64}')
_MESSAGE_PATTERN = re.compile(r'([0-9]{1,14})-([0-9]{1,14})-[0-9a-f]{16}')


class MockInboxUnavailable(RuntimeError):
    """The available cache cannot safely maintain the Mock inbox."""


def _key(kind, *parts):
    data = json.dumps(parts, separators=(',', ':'))
    digest = salted_hmac(f'sspp.mock-inbox.{kind}', data, algorithm='sha256').hexdigest()
    return f'mock-inbox:{kind}:{digest}'


def _cipher():
    key = salted_hmac('sspp.mock-inbox.encryption', '', algorithm='sha256').digest()
    return Fernet(urlsafe_b64encode(key))


def _retention():
    minutes = get_config().get('mock.inbox.retention_minutes', 5)
    if type(minutes) is not int or not 1 <= minutes <= 10:
        raise MockInboxUnavailable
    return minutes * 60


def _eligible_scope(identity, channel, purpose):
    return (
        mock_enabled() and isinstance(identity, dict)
        and identity.get('realm') == current_realm()
        and channel in _CHANNELS and mock_channel(channel, identity['realm'])
        and purpose in _PURPOSES and any(channel in group for group in recovery_policy(purpose))
        and all(isinstance(identity.get(field), str) and identity[field] for field in ('username', 'stable_id', 'dn'))
    )


def _challenge_matches(challenge_key, channel=None):
    match = _CHALLENGE_PATTERN.fullmatch(challenge_key) if isinstance(challenge_key, str) else None
    return bool(match and (channel is None or match.group(1) == channel))


def _active_key(identity, channel, purpose):
    return _key('active', identity['realm'], identity['stable_id'], channel, purpose)


def verify_active_mock_code(identity, channel, purpose, challenge_key):
    """Verify that a scoped challenge has not been superseded. The caller checks group membership."""
    return bool(
        _eligible_scope(identity, channel, purpose) and _challenge_matches(challenge_key, channel)
        and cache.get(_active_key(identity, channel, purpose)) == challenge_key
    )


def forget_mock_code(challenge_key):
    if _challenge_matches(challenge_key):
        cache.delete(_key('body', challenge_key))


def _metadata_key(realm, bucket, sequence):
    return _key('metadata', realm, bucket, sequence % _MESSAGE_LIMIT)


def _store_metadata(identity, channel, purpose, *, verification=None):
    now = time()
    retention = _retention()
    realm = identity['realm']
    bucket = int(now // _WINDOW_SECONDS)
    counter = _key('counter', realm, bucket)
    cache.add(counter, 0, ceil((bucket + 1) * _WINDOW_SECONDS + retention - now))
    sequence = cache.incr(counter)
    identifier = f'{bucket}-{sequence}-{token_hex(8)}'
    entry = {
        'id': identifier,
        'channel': channel,
        'purpose': purpose,
        'recipient': '测试账号-' + _key('recipient', realm, identity['stable_id']).rsplit(':', 1)[1][:8],
        'status': 'delivered' if verification else 'failed',
        'created_at': now,
        'expires_at': None,
    }
    if verification:
        entry.update(verification, active=_active_key(identity, channel, purpose))
    cache.set(_metadata_key(realm, bucket, sequence), entry, retention)


def deliver_mock_code(manager, *, identity, channel, purpose, username, authorization_code, expires_at):
    """Generate a code inside a dedicated Mock namespace. Real delivery codes cannot be supplied."""
    if (
        not _eligible_scope(identity, channel, purpose)
        or not isinstance(manager, DeliveryCodeManager) or manager.realm != identity['realm']
        or manager.namespace != f'mock-recovery-{channel}'
        or not isinstance(username, str) or username.casefold() != identity['username'].casefold()
        or not isinstance(authorization_code, str) or not authorization_code
        or type(expires_at) not in (int, float) or not isfinite(expires_at) or expires_at <= time()
        or not cache_supports_atomic_operations() or not mock_identity_allowed(identity)
    ):
        return False

    config = get_config()
    delay = config.get(f'mock.{channel}.delay_seconds', 0)
    failure = config.get(f'mock.{channel}.failure_rate', 0)
    if not (type(delay) in (int, float) and isfinite(delay) and delay >= 0
            and type(failure) in (int, float) and 0 <= failure <= 1):
        return False

    challenge_key = None
    try:
        subject = identity['stable_id']
        authorization_key = manager._authorization_key(username, subject, authorization_code)
        active_key = _active_key(identity, channel, purpose)
        challenge_key = manager.start_challenge(username, subject, authorization_code, expires_at)
        if not _challenge_matches(challenge_key, channel):
            return False
        previous = cache.get(active_key)
        cache.set(active_key, challenge_key, ceil(expires_at - time()))
        if previous != challenge_key and _challenge_matches(previous, channel):
            cache.delete_many((previous, f'{previous}:attempts', _key('body', previous)))

        if delay < expires_at - time():
            if delay:
                sleep(delay)
            failed = failure == 1 or (failure > 0 and random() < failure)
            if not failed and expires_at > time():
                return _record_code(manager, identity, channel, purpose, challenge_key, authorization_key, expires_at)

        _store_metadata(identity, channel, purpose)
        return False
    except Exception:
        if _challenge_matches(challenge_key, channel):
            try:
                cache.delete_many((challenge_key, f'{challenge_key}:attempts', _key('body', challenge_key)))
            except Exception:
                pass
        return False


def _record_code(manager, identity, channel, purpose, challenge_key, authorization_key, expires_at):
    if (not verify_active_mock_code(identity, channel, purpose, challenge_key)
            or cache.get(authorization_key) != challenge_key):
        return False
    code = manager.generate_code()
    expires_at = min(expires_at, time() + _retention())
    manager.record_delivery(challenge_key, 'mock-inbox', code, expires_at)
    # A persisted Redis snapshot may contain the short-lived ciphertext, never the code.
    deadline = cache.get(challenge_key)['expires_at']
    subject = {field: identity[field] for field in ('realm', 'username', 'stable_id', 'dn')}
    encrypted = _cipher().encrypt(json.dumps({'code': code, 'identity': subject}).encode())
    cache.set(_key('body', challenge_key), encrypted, max(1, ceil(deadline - time())))
    _store_metadata(identity, channel, purpose, verification={
        'challenge': challenge_key, 'authorization': authorization_key, 'expires_at': deadline,
        'max_attempts': manager.verify_max_attempts,
    })
    return True


def _require_reader(realm, tester):
    from apps.control.permissions import roles_for

    if (not mock_enabled() or realm != current_realm()
            or not any(mock_channel(channel, realm) for channel in _CHANNELS)
            or not getattr(tester, 'is_authenticated', False)
            or 'tester' not in roles_for(tester)[1].get(realm, ())):
        raise PermissionDenied
    if not cache_supports_atomic_operations():
        raise MockInboxUnavailable


def _metadata_is_recent(entry, realm):
    return (isinstance(entry, dict) and mock_channel(entry['channel'], realm)
            and time() - entry['created_at'] < _retention())


def _is_live(entry):
    challenge_key = entry.get('challenge')
    if not challenge_key or entry['expires_at'] <= time():
        return False
    challenge = cache.get(challenge_key)
    attempts = cache.get(f'{challenge_key}:attempts')
    return bool(
        challenge and challenge['recipient'] == 'mock-inbox' and challenge['expires_at'] > time()
        and type(attempts) is int and attempts < entry['max_attempts']
        and cache.get(entry['active']) == challenge_key and cache.get(entry['authorization']) == challenge_key
        and cache.has_key(_key('body', challenge_key))
    )


def _public_metadata(entry):
    return {
        **{field: entry[field] for field in ('id', 'recipient', 'channel', 'purpose', 'status')},
        'created_at': datetime.fromtimestamp(entry['created_at'], tz=timezone.utc),
        'expires_at': datetime.fromtimestamp(entry['expires_at'], tz=timezone.utc) if entry['expires_at'] else None,
        'available': _is_live(entry),
    }


def list_messages(realm, *, tester):
    """List recent masked metadata. No message body is decrypted or returned."""
    _require_reader(realm, tester)
    bucket = int(time() // _WINDOW_SECONDS)
    keys = [
        _metadata_key(realm, window, slot)
        for window in (bucket, bucket - 1)
        for slot in range(_MESSAGE_LIMIT)
    ]
    entries = [entry for entry in cache.get_many(keys).values() if _metadata_is_recent(entry, realm)]
    entries.sort(key=lambda entry: entry['created_at'], reverse=True)
    return [_public_metadata(entry) for entry in entries[:_MESSAGE_LIMIT]]


def get_message(realm, message_id, *, tester):
    """Reveal one live Mock code after checking the current test group membership."""
    _require_reader(realm, tester)
    match = _MESSAGE_PATTERN.fullmatch(message_id) if isinstance(message_id, str) else None
    if not match:
        return None
    bucket, sequence = map(int, match.groups())
    current = int(time() // _WINDOW_SECONDS)
    if bucket not in (current, current - 1):
        return None
    entry = cache.get(_metadata_key(realm, bucket, sequence))
    if not _metadata_is_recent(entry, realm) or entry['id'] != message_id or not _is_live(entry):
        return None
    encrypted = cache.get(_key('body', entry['challenge']))
    if not isinstance(encrypted, bytes):
        return None
    try:
        payload = json.loads(_cipher().decrypt(encrypted, ttl=_WINDOW_SECONDS))
    except (InvalidToken, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get('code'), str):
        return None
    identity = payload.get('identity')
    if (not _eligible_scope(identity, entry['channel'], entry['purpose'])
            or _active_key(identity, entry['channel'], entry['purpose']) != entry['active']
            or not mock_identity_allowed(identity)):
        return None
    message = _public_metadata(entry)
    if not message['available']:
        return None
    return {**message, 'code': payload['code']}
