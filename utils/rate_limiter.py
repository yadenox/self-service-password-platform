# -*- coding: utf-8 -*-
"""基于 Django 默认缓存的请求限流。"""
from datetime import timedelta
from hashlib import sha256
from math import ceil
from typing import Optional, Tuple

from django.core.cache import DEFAULT_CACHE_ALIAS, cache, caches
from django.core.cache.backends.locmem import LocMemCache
from django.core.cache.backends.redis import RedisCache
from django.utils import timezone

from utils.config import get_config


def cache_supports_atomic_operations() -> bool:
    """判断默认缓存是否支持鉴权和限流所需的原子操作。"""
    return isinstance(caches[DEFAULT_CACHE_ALIAS], (LocMemCache, RedisCache))


class RateLimiter:
    def __init__(self):
        config = get_config()
        self.enabled = config.get('security.rate_limiting.enabled', True)
        attempts = config.get('security.rate_limiting.default_max_attempts', 5)
        window = config.get('security.rate_limiting.default_window_seconds', 300)
        if isinstance(attempts, dict):
            window = attempts.get('window_seconds', window)
            attempts = attempts.get('max_attempts', 5)
        self.default_max_attempts = int(attempts)
        self.default_window_seconds = int(window)

    @staticmethod
    def _window_key(identifier: str) -> str:
        digest = sha256(identifier.encode()).hexdigest()
        return f'rate_limit:v2:{digest}'

    @staticmethod
    def _counter_key(window_key: str, window: dict) -> str:
        return f"{window_key}:{window['first_attempt_time']}"

    def _record_attempt(self, identifier: str, window_seconds: int) -> Tuple[int, int]:
        if window_seconds <= 0:
            raise ValueError('限流窗口必须为正数')
        if not cache_supports_atomic_operations():
            raise RuntimeError('限流缓存不支持原子操作')

        window_key = self._window_key(identifier)
        window = cache.get(window_key)
        if window is None:
            initial_window = {
                'first_attempt_time': timezone.now().timestamp(),
                'window_seconds': window_seconds,
            }
            if cache.add(window_key, initial_window, timeout=window_seconds):
                window = initial_window
            else:
                window = cache.get(window_key)
                if window is None:
                    raise RuntimeError('无法读取限流窗口')

        expires_at = window['first_attempt_time'] + window['window_seconds']
        wait_seconds = max(1, ceil(expires_at - timezone.now().timestamp()))
        counter_key = self._counter_key(window_key, window)
        if cache.add(counter_key, 1, timeout=wait_seconds):
            return 1, wait_seconds
        count = cache.incr(counter_key)
        if count == 1:
            # Redis 计数器可能在 Django 检查存在和自增之间过期，自增会创建无过期时间的记录。
            cache.delete(counter_key)
            raise RuntimeError('限流窗口已结束')
        return count, wait_seconds

    def check_rate_limit(
        self,
        identifier: str,
        max_attempts: Optional[int] = None,
        window_seconds: Optional[int] = None,
    ) -> Tuple[bool, int, int]:
        """记录一次尝试，返回是否放行、剩余次数和重试等待秒数。"""
        if not self.enabled:
            return True, 999, 0

        max_attempts = int(max_attempts if max_attempts is not None else self.default_max_attempts)
        window_seconds = int(window_seconds if window_seconds is not None else self.default_window_seconds)
        count, wait = self._record_attempt(identifier, window_seconds)
        if count > max_attempts:
            return False, 0, wait
        return True, max_attempts - count, 0

    def reset(self, identifier: str) -> bool:
        window_key = self._window_key(identifier)
        window = cache.get(window_key)
        cache.delete(window_key)
        if window is not None:
            cache.delete(self._counter_key(window_key, window))
        return True

    def get_current_status(self, identifier: str) -> dict:
        window_key = self._window_key(identifier)
        window = cache.get(window_key)
        if window is None:
            return {
                'count': 0,
                'remaining': self.default_max_attempts,
                'wait_seconds': 0,
                'first_attempt_time': None,
                'status': 'clean',
            }

        count = cache.get(self._counter_key(window_key, window), 0)
        first_attempt_time = window['first_attempt_time']
        expires_at = first_attempt_time + window['window_seconds']
        return {
            'count': count,
            'remaining': max(0, self.default_max_attempts - count),
            'wait_seconds': max(0, ceil(expires_at - timezone.now().timestamp())),
            'first_attempt_time': first_attempt_time,
            'status': 'limited' if count >= self.default_max_attempts else 'active',
        }

    def increment(
        self,
        identifier: str,
        max_attempts: Optional[int] = None,
        window_seconds: Optional[int] = None,
    ) -> Tuple[bool, int]:
        if not self.enabled:
            return False, 0

        max_attempts = int(max_attempts if max_attempts is not None else self.default_max_attempts)
        window_seconds = int(window_seconds if window_seconds is not None else self.default_window_seconds)
        count, _ = self._record_attempt(identifier, window_seconds)
        return count >= max_attempts, count

    def get_lockout_info(self, identifier: str) -> Optional[dict]:
        status = self.get_current_status(identifier)
        if status['status'] != 'limited':
            return None

        wait = status['wait_seconds']
        return {
            'locked': True,
            'attempts': status['count'],
            'wait_seconds': wait,
            'wait_minutes': wait // 60,
            'unlock_time': timezone.now() + timedelta(seconds=wait),
        }


_rate_limiter = None


def get_rate_limiter() -> RateLimiter:
    global _rate_limiter
    if _rate_limiter is None:
        _rate_limiter = RateLimiter()
    return _rate_limiter


def check_rate_limit(identifier: str, max_attempts: int = 5, window_seconds: int = 300) -> Tuple[bool, int, int]:
    return get_rate_limiter().check_rate_limit(identifier, max_attempts, window_seconds)


def reset_rate_limit(identifier: str) -> bool:
    return get_rate_limiter().reset(identifier)
