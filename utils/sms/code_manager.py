"""Manage SMS challenges for a single authenticated password operation."""

import json
import math
import secrets
import string
import time
from datetime import datetime, timedelta

from django.core.cache import cache
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from utils.config import get_config
from utils.config.realms import current_realm
from utils.rate_limiter import cache_supports_atomic_operations

from .errors import SMSException, SMSErrorCode


class DeliveryCodeManager:
    namespace = ''
    address_kind = ''
    config_address_kind = ''
    config_prefix = ''

    def __init__(self):
        config = get_config()
        self.realm = current_realm()
        prefix = self.config_prefix
        address = self.config_address_kind
        self.code_length = config.get(f'{prefix}.code.length', 6)
        self.code_expire_seconds = config.get(f'{prefix}.code.expire_seconds', 300)
        self.code_type = config.get(f'{prefix}.code.code_type', 'numeric')
        self.send_interval = config.get(f'{prefix}.rate_limiting.same_{address}_interval', 60)
        self.daily_limit = config.get(f'{prefix}.rate_limiting.same_{address}_daily_limit', 10)
        self.verify_max_attempts = config.get(f'{prefix}.rate_limiting.verify_max_attempts', 5)

        positive_integers = (
            self.code_length, self.code_expire_seconds, self.send_interval,
            self.daily_limit, self.verify_max_attempts,
        )
        if (not all(type(value) is int and value > 0 for value in positive_integers)
                or self.code_type not in ('numeric', 'alphanumeric')):
            raise SMSException(SMSErrorCode.CONFIGURATION_ERROR, '无效的验证码配置')
        if not cache_supports_atomic_operations():
            raise SMSException(SMSErrorCode.CONFIGURATION_ERROR, '缓存不支持验证码')

    def generate_code(self):
        alphabet = string.digits
        if self.code_type == 'alphanumeric':
            alphabet += 'ABCDEFGHJKLMNPQRSTUVWXYZ'
        return ''.join(secrets.choice(alphabet) for _ in range(self.code_length))

    def _digest(self, purpose, value):
        scope = json.dumps([self.realm, value], separators=(',', ':'))
        return salted_hmac(
            f'password-manager.{self.namespace}.{purpose}', scope, algorithm='sha256',
        ).hexdigest()

    def _authorization_key(self, username, stable_id, authorization_code):
        return f'{self.namespace}:authorization:' + self._digest(
            'authorization', [username, stable_id, authorization_code],
        )

    def reserve_send(self, recipient):
        """Reserve a send before calling the provider, including failed sends."""
        address_key = f'{self.namespace}:{self.address_kind}:' + self._digest(self.address_kind, recipient)
        cooldown_key = f'{address_key}:cooldown'
        if not cache.add(cooldown_key, time.time() + self.send_interval, self.send_interval):
            return max(1, math.ceil(cache.get(cooldown_key, time.time()) - time.time()))

        now = datetime.now(timezone.get_current_timezone())
        day_key = f'{address_key}:day:{now.date().isoformat()}'
        tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        # The date scopes the counter. Keep a small grace period for in-flight requests.
        cache.add(day_key, 0, max(1, math.ceil(tomorrow.timestamp() - now.timestamp())) + 60)
        if cache.incr(day_key) > self.daily_limit:
            raise SMSException(SMSErrorCode.SEND_DAILY_LIMIT, '今日发送次数已达上限')
        return 0

    def start_challenge(self, username, stable_id, authorization_code, authorization_expires_at):
        authorization_key = self._authorization_key(username, stable_id, authorization_code)
        if cache.get(f'{authorization_key}:used'):
            raise SMSException(SMSErrorCode.CODE_ALREADY_USED, '本次授权已完成短信验证')

        timeout = math.ceil(authorization_expires_at - time.time())
        if timeout <= 0:
            raise SMSException(SMSErrorCode.CODE_EXPIRED, '认证已过期，请重新授权')

        challenge_key = f'{self.namespace}:challenge:' + secrets.token_urlsafe(24)
        # Publish the new challenge before calling the provider. A stale response
        # can only populate its own record, never replace the current challenge.
        cache.set(authorization_key, challenge_key, timeout)
        return challenge_key

    def record_delivery(self, challenge_key, recipient, code, authorization_expires_at):
        expires_at = min(time.time() + self.code_expire_seconds, authorization_expires_at)
        timeout = math.ceil(expires_at - time.time())
        if timeout <= 0:
            raise SMSException(SMSErrorCode.CODE_EXPIRED, '认证已过期，请重新授权')
        cache.set(f'{challenge_key}:attempts', 0, timeout)
        cache.set(challenge_key, {
            'digest': self._digest(challenge_key, code),
            'recipient': recipient,
            'expires_at': expires_at,
        }, timeout)
        return timeout

    def verify_code(self, username, stable_id, authorization_code, authorization_expires_at, code):
        authorization_key = self._authorization_key(username, stable_id, authorization_code)
        challenge_key = cache.get(authorization_key)
        challenge = cache.get(challenge_key) if challenge_key else None
        if not challenge or challenge['expires_at'] <= time.time():
            raise SMSException(SMSErrorCode.CODE_NOT_FOUND, '验证码不存在或已过期')

        try:
            attempts = cache.incr(f'{challenge_key}:attempts')
        except ValueError:
            raise SMSException(SMSErrorCode.CODE_NOT_FOUND, '验证码不存在或已过期') from None
        if attempts > self.verify_max_attempts:
            raise SMSException(SMSErrorCode.TOO_MANY_ATTEMPTS, '验证次数过多，请重新获取验证码')

        if (len(code) != self.code_length
                or not constant_time_compare(challenge['digest'], self._digest(challenge_key, code))):
            raise SMSException(SMSErrorCode.CODE_INVALID, '验证码错误')

        timeout = math.ceil(authorization_expires_at - time.time())
        if (timeout <= 0 or challenge['expires_at'] <= time.time()
                or cache.get(authorization_key) != challenge_key):
            raise SMSException(SMSErrorCode.CODE_NOT_FOUND, '验证码不存在或已过期')

        # Cache deletion is atomic on both supported backends. The additional
        # authorization claim also handles a resend racing with this verification.
        if not cache.delete(challenge_key) or not cache.add(f'{authorization_key}:used', True, timeout):
            raise SMSException(SMSErrorCode.CODE_ALREADY_USED, '验证码已使用')
        return challenge['recipient']


class SMSCodeManager(DeliveryCodeManager):
    namespace = 'sms'
    address_kind = 'phone'
    config_address_kind = 'mobile'
    config_prefix = 'sms'
