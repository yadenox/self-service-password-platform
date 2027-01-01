# -*- coding: utf-8 -*-
""" 
响应处理器 - 统一构建API响应和错误处理
"""
import ipaddress
import secrets
import time
from enum import StrEnum
from hashlib import sha256
from typing import Dict, Any, Optional
from dataclasses import dataclass
from django.utils.translation import gettext, gettext_lazy, gettext_noop
from django.conf import settings
from django.core.cache import cache
from django.shortcuts import render
from django.http import HttpRequest, HttpResponse, JsonResponse
from utils.logger_factory import get_logger
from apps.password_manager.branding import employee_site_title
from apps.password_manager.error_codes import ErrorCode, get_error_message
from apps.password_manager.oauth_entry import office_client_providers, office_session_user_agent_matches
from django.utils.crypto import constant_time_compare
from utils.config import get_config
from utils.config.mock import mock_channel, mock_enabled
from utils.config.realms import REALM_SESSION_KEY, current_realm, directory_login_enabled, enabled_providers
from utils.config.recovery import recovery_policy
from utils.oauth import get_oauth_factory
from utils.rate_limiter import cache_supports_atomic_operations

logger = get_logger(__name__)
config = get_config()


class AuthorizationDenialReason(StrEnum):
    NO_SESSION_COOKIE = 'no_session_cookie'
    SESSION_GRANT_MISSING = 'session_grant_missing'
    SESSION_KEY_MISSING = 'session_key_missing'
    POLICY_REJECTED = 'policy_rejected'
    INVALID_GRANT = 'invalid_grant'
    GRANT_EXPIRED = 'grant_expired'
    CACHE_BACKEND_UNSUPPORTED = 'cache_backend_unsupported'
    IP_MISMATCH = 'ip_mismatch'
    USER_AGENT_MISMATCH = 'user_agent_mismatch'
    CACHE_MARKER_MISSING = 'cache_marker_missing'
    CACHE_MARKER_MISMATCH = 'cache_marker_mismatch'
    CACHE_READ_FAILED = 'cache_read_failed'
    DIRECTORY_IDENTITY_CHANGED = 'directory_identity_changed'


_EMPLOYEE_LANDING_ROUTES = frozenset(('serviceCenter', 'resetPassword', 'unlockAccount'))


def _log_landing_denial(request, reason):
    route = getattr(getattr(request, 'resolver_match', None), 'url_name', None)
    if (route not in _EMPLOYEE_LANDING_ROUTES or request.method != 'GET'
            or getattr(request, '_sspp_landing_denial_logged', False)):
        return
    if reason == AuthorizationDenialReason.NO_SESSION_COOKIE:
        if not office_client_providers(request.META.get('HTTP_USER_AGENT', '')):
            return

    request._sspp_landing_denial_logged = True
    logger.info('employee_landing_denied route=%s reason=%s', route, reason.value)


@dataclass
class ApiResponse:
    """API响应数据类"""
    success: bool
    message: str
    data: Optional[Dict[str, Any]] = None
    error_code: str = ""
    
    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            'success': self.success,
            'message': self.message,
            'data': self.data,
            'error_code': self.error_code
        }


class ResponseBuilder:
    """
    响应构建器 - 统一构建前端响应上下文
    """
    
    MSG_TEMPLATE = 'messages.html'
    
    @staticmethod
    def build_context(
        message: str,
        button_click: str = "window.location.href='/'",
        button_display: str = gettext_lazy("返回首页"),
        msg_type: str = "info"
    ) -> Dict[str, Any]:
        """
        构建通用响应上下文
        
        Args:
            message: 提示消息
            button_click: 按钮点击事件
            button_display: 按钮显示文本
            msg_type: 消息类型（info/success/warning/error）
            
        Returns:
            响应上下文字典
        """
        return {
            'global_title': employee_site_title(),
            'msg': message,
            'button_click': button_click,
            'button_display': button_display,
            'msg_type': msg_type
        }
    
    @staticmethod
    def success(
        message: str = gettext_lazy("操作成功"),
        button_click: str = "window.location.href='/'",
        button_display: str = gettext_lazy("返回首页"),
        data: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        构建成功响应
        
        Args:
            message: 成功消息
            button_click: 按钮点击事件
            button_display: 按钮显示文本
            data: 额外数据
            
        Returns:
            响应上下文
        """
        context = ResponseBuilder.build_context(message, button_click, button_display, "success")
        if data:
            context.update(data)
        return context
    
    @staticmethod
    def error(
        message: str = gettext_lazy("操作失败"),
        button_click: str = "window.location.href='/auth'",
        button_display: str = gettext_lazy("重新验证身份"),
        error_code: str = "",
        data: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        构建错误响应
        
        Args:
            message: 错误消息
            button_click: 按钮点击事件
            button_display: 按钮显示文本
            error_code: 错误代码（支持ErrorCode枚举或字符串）
            data: 额外数据
            
        Returns:
            响应上下文
        """
        # 如果传入的是ErrorCode枚举，自动获取错误消息
        if isinstance(error_code, ErrorCode):
            message = get_error_message(error_code)
            error_code = error_code.value
        elif error_code and not message:
            message = get_error_message(error_code, message)
        
        context = ResponseBuilder.build_context(message, button_click, button_display, "error")
        if error_code:
            context['error_code'] = error_code
        if data:
            context.update(data)
        return context
    
    @staticmethod
    def warning(
        message: str = gettext_lazy("警告"),
        button_click: str = "window.location.href='/auth'",
        button_display: str = gettext_lazy("重新验证身份"),
        data: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        构建警告响应
        
        Args:
            message: 警告消息
            button_click: 按钮点击事件
            button_display: 按钮显示文本
            data: 额外数据
            
        Returns:
            响应上下文
        """
        context = ResponseBuilder.build_context(message, button_click, button_display, "warning")
        if data:
            context.update(data)
        return context
    
    @staticmethod
    def render_success(
        request: HttpRequest,
        message: str = gettext_lazy("操作成功"),
        button_click: str = "window.location.href='/'",
        button_display: str = gettext_lazy("返回首页")
    ) -> HttpResponse:
        """
        直接渲染成功响应（简化视图代码）
        
        Args:
            request: Django请求对象
            message: 成功消息
            button_click: 按钮点击事件
            button_display: 按钮显示文本
            
        Returns:
            HttpResponse
        """
        context = ResponseBuilder.success(message, button_click, button_display)
        return render(request, ResponseBuilder.MSG_TEMPLATE, context)
    
    @staticmethod
    def render_error(
        request: HttpRequest,
        message: str = gettext_lazy("操作失败"),
        error_code: str = "",
        button_click: str = "window.location.href='/auth'",
        button_display: str = gettext_lazy("重新验证身份")
    ) -> HttpResponse:
        """
        直接渲染错误响应（简化视图代码）
        
        Args:
            request: Django请求对象
            message: 错误消息或ErrorCode枚举
            error_code: 错误代码
            button_click: 按钮点击事件
            button_display: 按钮显示文本
            
        Returns:
            HttpResponse
        """
        context = ResponseBuilder.error(message, button_click, button_display, error_code)
        return render(request, ResponseBuilder.MSG_TEMPLATE, context)
    
    @staticmethod
    def json_success(
        message: str = gettext_lazy("操作成功"),
        data: Optional[Dict[str, Any]] = None
    ) -> JsonResponse:
        """
        构建JSON成功响应
        
        Args:
            message: 成功消息
            data: 额外数据
            
        Returns:
            JsonResponse
        """
        response_data = {
            'success': True,
            'message': message,
            'data': data or {}
        }
        response = JsonResponse(response_data, json_dumps_params={'ensure_ascii': False})
        response.sspp_metric_outcome = ('success', '')
        return response
    
    @staticmethod
    def json_error(
        message: str = gettext_lazy("操作失败"),
        error_code: str = "",
        data: Optional[Dict[str, Any]] = None
    ) -> JsonResponse:
        """
        构建JSON错误响应
        
        Args:
            message: 错误消息
            error_code: 错误代码
            data: 额外数据
            
        Returns:
            JsonResponse
        """
        response_data = {
            'success': False,
            'message': message,
            'error_code': error_code,
            'data': data or {}
        }
        response = JsonResponse(response_data, json_dumps_params={'ensure_ascii': False})
        response.sspp_metric_outcome = ('failure', error_code)
        return response


class ErrorHandler:
    """
    错误处理器 - 统一的异常处理和错误消息映射
    """
    
    # 错误代码映射
    ERROR_MESSAGES = {
        'INVALID_CODE': gettext_noop('本次验证已失效，请重新开始。'),
        'SESSION_EXPIRED': gettext_noop('登录已过期，请重新登录。'),
        'AUTH_EXPIRED': gettext_noop('本次验证已过期，请重新验证身份。'),
        'INVALID_CREDENTIALS': gettext_noop('账号或密码不正确'),
        'ACCOUNT_LOCKED': gettext_noop('账号已被锁定'),
        'ACCOUNT_DISABLED': gettext_noop('账号已被禁用'),
        'PASSWORD_EXPIRED': gettext_noop('密码已过期'),
        'ACCOUNT_NOT_FOUND': gettext_noop('账号不存在'),
        'ACCOUNT_EXPIRED': gettext_noop('账号已过期'),
        'INVALID_PASSWORD': gettext_noop('密码格式不符合要求'),
        'PASSWORD_UNCHANGED': gettext_noop('新旧密码相同'),
        'PASSWORD_TOO_SHORT': gettext_noop('密码长度不足'),
        'PASSWORD_TOO_LONG': gettext_noop('密码长度超出限制'),
        'PASSWORD_WEAK': gettext_noop('密码强度不足'),
        'PASSWORD_HISTORY': gettext_noop('密码不能与最近使用过的密码相同'),
        'LDAP_CONNECTION_ERROR': gettext_noop('暂时无法连接账号服务，请稍后重试。'),
        'LDAP_TIMEOUT_ERROR': gettext_noop('账号服务响应超时，请稍后重试。'),
        'LDAP_SSL_ERROR': gettext_noop('暂时无法安全连接账号服务，请联系 IT 服务台。'),
        'LDAP_BIND_ERROR': gettext_noop('暂时无法验证身份，请稍后重试。'),
        'LDAP_SEARCH_ERROR': gettext_noop('暂时无法查询账号，请稍后重试。'),
        'LDAP_MODIFY_ERROR': gettext_noop('此次操作未完成，请联系 IT 服务台。'),
        'LDAP_INSUFFICIENT_RIGHTS': gettext_noop('权限不足，无法执行操作'),
        'LDAP_UNWILLING_TO_PERFORM': gettext_noop('服务器拒绝执行此操作'),
        'OAUTH_ERROR': gettext_noop('未能验证身份，请重试。'),
        'INTERNAL_ERROR': gettext_noop('系统内部错误'),
        'RATE_LIMIT_EXCEEDED': gettext_noop('操作过于频繁，请稍后重试'),
        'SMS_SEND_FAILED': gettext_noop('短信发送失败'),
        'SMS_VERIFY_FAILED': gettext_noop('短信验证失败'),
    }
    
    @staticmethod
    def get_error_message(error_code: str, default_message: str = "") -> str:
        """
        获取错误消息
        
        Args:
            error_code: 错误代码
            default_message: 默认错误消息
            
        Returns:
            错误消息
        """
        message = ErrorHandler.ERROR_MESSAGES.get(error_code)
        return gettext(message) if message else default_message or gettext("发生未知错误，请稍后重试")
    
    @staticmethod
    def handle_ldap_error(error_code: str, message: str = "") -> Dict[str, str]:
        """
        处理LDAP错误
        
        Args:
            error_code: LDAP错误代码
            message: 原始错误消息
            
        Returns:
            统一的错误消息字典
        """
        # AD 错误码映射 (Windows LDAP error codes)
        error_mapping = {
            # 认证相关错误
            '52e': 'INVALID_CREDENTIALS',     # 用户名或密码错误
            '525': 'ACCOUNT_NOT_FOUND',       # 用户不存在
            '530': 'ACCOUNT_NOT_FOUND',       # 不允许在此时间登录
            '531': 'ACCOUNT_NOT_FOUND',       # 不允许在此工作站登录
            '532': 'PASSWORD_EXPIRED',        # 密码已过期
            '533': 'ACCOUNT_DISABLED',        # 账号已禁用
            '701': 'ACCOUNT_EXPIRED',         # 账号已过期
            '773': 'PASSWORD_EXPIRED',        # 用户必须在下次登录时更改密码
            '775': 'ACCOUNT_LOCKED',          # 账号已锁定
            
            # 密码策略相关错误
            '19': 'PASSWORD_HISTORY',         # 密码历史限制
            '22': 'PASSWORD_TOO_SHORT',       # 密码太短
            '23': 'PASSWORD_TOO_LONG',        # 密码太长
            '24': 'PASSWORD_WEAK',            # 密码复杂度不足
            '25': 'PASSWORD_TOO_SHORT',       # 密码不满足长度要求
            '26': 'PASSWORD_WEAK',            # 密码不满足复杂度要求
            '27': 'PASSWORD_HISTORY',         # 密码在历史记录中
            
            # 操作权限错误
            '50': 'LDAP_INSUFFICIENT_RIGHTS', # 权限不足
            '53': 'LDAP_UNWILLING_TO_PERFORM', # 服务器拒绝执行
            
            # 连接相关错误
            '81': 'LDAP_CONNECTION_ERROR',    # 连接失败
            '85': 'LDAP_TIMEOUT_ERROR',       # 连接超时
            '91': 'LDAP_CONNECTION_ERROR',    # 无法连接到LDAP服务器
            '112': 'LDAP_SSL_ERROR',          # TLS/SSL错误
        }
        
        mapped_code = error_mapping.get(error_code, 'LDAP_CONNECTION_ERROR')
        error_message = ErrorHandler.get_error_message(mapped_code, message)
        
        logger.warning("LDAP 错误 code=%s", mapped_code)
        
        return {
            'error_code': mapped_code,
            'error_message': error_message,
            'original_message': message,
            'ldap_code': error_code
        }


class SessionManager:
    """管理浏览器身份、一次性操作授权和 OAuth 追加验证。"""

    OAUTH_STATE_SESSION_KEY = '_oauth_state'
    OAUTH_AUTH_SESSION_KEY = '_oauth_auth'
    SMS_SESSION_KEY = '_oauth_sms'
    WRITE_OPERATIONS = ('reset', 'unlock')
    RECOVERY_OTP_METHODS = ('email', 'sms')

    @staticmethod
    def authorization_timeout() -> int:
        return min(
            config.get('auth.session_timeout', 300),
            config.get('security.session.max_lifetime', 300),
            config.get('security.session.absolute_timeout', 1800),
        )

    @staticmethod
    def _cache_key(kind: str, realm: str, provider: str, secret: str) -> str:
        digest = sha256(f'{realm}\0{provider}\0{secret}'.encode('utf-8')).hexdigest()
        return f'password_manager:{kind}:{digest}'

    @classmethod
    def _grant_marker(cls, grant):
        code = grant['code']
        if 'write_scope' in grant:
            code = '\0'.join((code, grant['stable_id'], grant['write_scope']))
        if grant['provider'] == 'recovery':
            # 找回授权的缓存记录同时绑定目标和已完成的校验，限制在签发时的操作范围内。
            scope = (code, grant.get('stable_id', ''), grant.get('operation', ''), *grant.get('methods', ()))
            if grant.get('mock_delivery') is True:
                scope += ('mock-delivery',)
            code = '\0'.join(scope)
        return cls._cache_key('oauth_grant', grant['realm'], grant['provider'], code)

    @classmethod
    def _matches_recovery_policy(cls, operation, methods):
        if not isinstance(methods, list) or not methods or any(not isinstance(method, str) for method in methods):
            return False
        selected = set(methods)
        return len(selected) == len(methods) and any(selected == set(group) for group in recovery_policy(operation))

    @classmethod
    def recovery_uses_mock(cls, methods):
        return mock_enabled() and any(method in cls.RECOVERY_OTP_METHODS for method in methods)

    @classmethod
    def can_operate(cls, grant, operation):
        """判断当前目录域内的有效身份是否允许执行指定操作。"""
        if not isinstance(grant, dict) or grant.get('realm') != current_realm():
            return False
        provider = grant.get('provider')
        if provider == 'directory':
            return directory_login_enabled() and operation in ('query', 'manage_factors')
        if provider == 'recovery':
            intent = grant.get('operation')
            methods = grant.get('methods')
            if operation not in ('query', intent) or not cls._matches_recovery_policy(intent, methods):
                return False
            simulated = grant.get('mock_delivery', False)
            if simulated is not cls.recovery_uses_mock(methods):
                return False
            return not simulated or all(
                mock_channel(method, realm=grant['realm'])
                for method in methods if method in cls.RECOVERY_OTP_METHODS
            )
        if provider not in enabled_providers():
            return False
        if 'write_scope' in grant:
            scope = grant['write_scope']
            return operation == 'query' or (scope in cls.WRITE_OPERATIONS and operation in (scope, 'oauth_factors'))
        return operation in (*cls.WRITE_OPERATIONS, 'query', 'manage_factors', 'oauth_factors')

    @classmethod
    def begin_oauth(cls, request, provider: str, redirect_uri: str, destination: str, *, exchange=None) -> str:
        if not cache_supports_atomic_operations():
            raise RuntimeError('OAuth requires an atomic cache')
        if provider not in enabled_providers():
            raise ValueError('OAuth provider is not enabled in this realm')
        cls.clear_session(request)
        if request.session.session_key is None:
            request.session.create()

        realm = current_realm()
        state = secrets.token_hex(32)
        timeout = cls.authorization_timeout()
        marker = cls._cache_key('oauth_state', realm, provider, state)
        if not cache.add(marker, request.session.session_key, timeout=timeout):
            raise RuntimeError('Failed to save OAuth state')
        request.session[cls.OAUTH_STATE_SESSION_KEY] = {
            'state': state,
            'realm': realm,
            'provider': provider,
            'redirect_uri': redirect_uri,
            'destination': destination,
            'exchange': exchange,
        }
        return state

    @classmethod
    def consume_oauth_state(cls, request, state: str, redirect_uri: str):
        if not state or not cache_supports_atomic_operations():
            return None
        pending = request.session.get(cls.OAUTH_STATE_SESSION_KEY)
        if not isinstance(pending, dict) or (
            pending.get('realm') != current_realm()
            or pending.get('provider') not in enabled_providers()
            or pending.get('redirect_uri') != redirect_uri
            or not constant_time_compare(state, pending.get('state', ''))
        ):
            return None
        marker = cls._cache_key('oauth_state', pending['realm'], pending['provider'], state)
        if not request.session.session_key or cache.get(marker) != request.session.session_key:
            return None
        if not cache.delete(marker):
            return None
        request.session.pop(cls.OAUTH_STATE_SESSION_KEY, None)
        return pending

    @classmethod
    def reserve_upstream_code(cls, provider: str, code: str) -> bool:
        timeout = max(cls.authorization_timeout(), config.get('security.oauth_code.code_ttl', 600))
        marker = cls._cache_key('oauth_upstream', current_realm(), provider, code)
        return cache.add(marker, True, timeout=timeout)

    @classmethod
    def bind_oauth_identity(
        cls, request, username: str, stable_id: str, oauth_id: str,
        user_info: Dict[str, Any], *, provider: str | None = None, continuation=None,
    ) -> None:
        if not username or not stable_id or not oauth_id:
            raise ValueError('OAuth authorization requires a complete identity')
        if provider is None:
            provider = get_oauth_factory().default_provider_type()
        if provider not in enabled_providers():
            raise ValueError('OAuth provider is not enabled in this realm')
        scope = {}
        if continuation is not None:
            if (stable_id != continuation['stable_id'] or continuation['operation'] not in cls.WRITE_OPERATIONS
                    or continuation['expires_at'] <= time.time()):
                raise ValueError('Invalid operation continuation')
            scope.update(write_scope=continuation['operation'], expires_at=continuation['expires_at'])
        elif user_info.get('email_verified') is True:
            from utils.config.login_trust import oidc_console_scope
            trust = oidc_console_scope(config, provider)
            if trust:
                scope['oidc_console'] = trust
        cls._bind_identity(request, username, stable_id, provider, user_info=cls._sms_user_info(user_info), **scope)

    @classmethod
    def bind_directory_identity(cls, request, username: str, stable_id: str) -> None:
        if not directory_login_enabled():
            raise ValueError('Directory login is disabled in this realm')
        cls._bind_identity(request, username, stable_id, 'directory')

    @classmethod
    def bind_recovery_identity(
        cls, request, username: str, stable_id: str, operation: str, methods: list[str], *, mock_delivery=False,
    ) -> None:
        if not cls._matches_recovery_policy(operation, methods):
            raise ValueError('Recovery authorization requires a complete verification policy')
        if mock_delivery is not cls.recovery_uses_mock(methods):
            raise ValueError('Recovery delivery mode no longer matches the verification policy')
        cls._bind_identity(
            request, username, stable_id, 'recovery',
            operation=operation, methods=list(methods), mock_delivery=mock_delivery,
        )

    @classmethod
    def _bind_identity(cls, request, username, stable_id, provider, **scope):
        if not isinstance(username, str) or not username or not isinstance(stable_id, str) or not stable_id:
            raise ValueError('Authorization requires a complete directory identity')
        if not cache_supports_atomic_operations():
            raise RuntimeError('Authorization requires an atomic cache')
        realm = current_realm()
        cls.clear_session(request)
        request.session.cycle_key()

        timeout = cls.authorization_timeout()
        if provider == 'recovery':
            timeout = min(timeout, 300)
        grant = {
            'realm': realm,
            'provider': provider,
            'username': username,
            'stable_id': stable_id,
            'code': secrets.token_urlsafe(32),
            'expires_at': time.time() + timeout,
            'ip_address': cls.get_client_ip(request),
            'user_agent': request.META.get('HTTP_USER_AGENT', ''),
            **scope,
        }
        if 'write_scope' in grant:
            timeout = min(timeout, grant['expires_at'] - time.time())
            if timeout <= 0:
                raise ValueError('Expired operation continuation')
        if not cache.add(cls._grant_marker(grant), request.session.session_key, timeout=timeout):
            raise RuntimeError('Failed to save authorization')
        request.session[REALM_SESSION_KEY] = realm
        request.session[cls.OAUTH_AUTH_SESSION_KEY] = grant

    @classmethod
    def retain_unlock_identity(cls, request, previous):
        # Replace the spent write grant with a new, query-only marker. No MFA or console proof survives.
        if not previous or previous['provider'] in ('directory', 'recovery'):
            return False
        remaining = previous['expires_at'] - time.time()
        if remaining <= 0 or not request.session.session_key:
            return False
        identity = {key: previous.get(key) for key in (
            'realm', 'provider', 'username', 'stable_id', 'expires_at', 'ip_address', 'user_agent',
        )}
        identity.update(code=secrets.token_urlsafe(32), write_scope='query')
        try:
            if not cache.add(cls._grant_marker(identity), request.session.session_key, timeout=remaining):
                return False
        except Exception:
            logger.warning('解锁完成后未能保留员工登录状态')
            return False
        request.session[cls.OAUTH_AUTH_SESSION_KEY] = identity
        return True

    @staticmethod
    def _sms_user_info(user_info: Dict[str, Any]) -> Dict[str, Any]:
        if not config.get('sms.enabled', False):
            return {}
        sources = config.get('sms.mobile_mapping.sources', []) or [{'type': 'oauth', 'field': 'mobile'}]
        selected = {}
        for source in sources:
            if source.get('type') != 'oauth':
                continue
            fields = source.get('field', 'mobile').split('.')
            value = user_info
            for field in fields:
                value = value.get(field) if isinstance(value, dict) else None
            if not isinstance(value, str) or not value:
                continue
            destination = selected
            for field in fields[:-1]:
                destination = destination.setdefault(field, {})
            destination[fields[-1]] = value
        return selected

    @classmethod
    def get_authorization(cls, request) -> Optional[Dict[str, Any]]:
        grant, reason = cls.get_authorization_with_reason(request)
        if reason is not None:
            _log_landing_denial(request, reason)
        if reason == AuthorizationDenialReason.CACHE_READ_FAILED:
            logger.warning("读取授权缓存失败")
        return grant

    @classmethod
    def get_authorization_with_reason(
        cls, request
    ) -> tuple[Optional[Dict[str, Any]], Optional[AuthorizationDenialReason]]:
        reasons = AuthorizationDenialReason
        grant = request.session.get(cls.OAUTH_AUTH_SESSION_KEY)
        if not isinstance(grant, dict) or not request.session.session_key:
            if settings.SESSION_COOKIE_NAME not in getattr(request, 'COOKIES', {}):
                return None, reasons.NO_SESSION_COOKIE
            if not request.session.session_key:
                return None, reasons.SESSION_KEY_MISSING
            reason = reasons.SESSION_GRANT_MISSING if grant is None else reasons.INVALID_GRANT
            return None, reason
        if not cls.can_operate(grant, 'query'):
            return None, reasons.POLICY_REJECTED
        if not all(isinstance(grant.get(field), str) and grant[field] for field in ('username', 'stable_id', 'code')):
            return None, reasons.INVALID_GRANT
        if grant.get('expires_at', 0) <= time.time():
            return None, reasons.GRANT_EXPIRED
        if not cache_supports_atomic_operations():
            return None, reasons.CACHE_BACKEND_UNSUPPORTED
        if (config.get('security.session.strict_ip_check', False)
                and grant.get('ip_address') != cls.get_client_ip(request)):
            return None, reasons.IP_MISMATCH
        if config.get('security.session.check_user_agent', True):
            previous_ua = grant.get('user_agent')
            current_ua = request.META.get('HTTP_USER_AGENT', '')
            if previous_ua != current_ua and not office_session_user_agent_matches(grant['provider'], previous_ua, current_ua):
                return None, reasons.USER_AGENT_MISMATCH
        try:
            marker = cache.get(cls._grant_marker(grant))
            if marker == request.session.session_key:
                return grant, None
        except Exception:
            return None, reasons.CACHE_READ_FAILED
        reason = reasons.CACHE_MARKER_MISSING if marker is None else reasons.CACHE_MARKER_MISMATCH
        return None, reason

    @classmethod
    def verify_identity(cls, request, username: str) -> bool:
        grant = cls.get_authorization(request)
        return bool(grant and grant['username'] == username)

    @classmethod
    def verify_auth_code(cls, request, username: str, code: str) -> bool:
        grant = cls.get_authorization(request)
        return bool(
            grant and grant['username'] == username and code
            and constant_time_compare(grant['code'], code)
        )

    @classmethod
    def get_stable_id(cls, request) -> str:
        grant = cls.get_authorization(request)
        return grant['stable_id'] if grant else ''

    @classmethod
    def consume_authorization(cls, request, username: str, code: str, *, operation: str | None = None) -> bool:
        if not cls.verify_auth_code(request, username, code):
            return False
        grant = request.session[cls.OAUTH_AUTH_SESSION_KEY]
        if operation is None:
            if not cls.can_operate(grant, 'oauth_factors'):
                return False
        elif operation not in cls.WRITE_OPERATIONS or not cls.can_operate(grant, operation):
            return False
        try:
            # 缓存中的记录代表可用授权。记录过期或丢失时同样拒绝。
            if not cache.delete(cls._grant_marker(grant)):
                return False
        except Exception:
            logger.warning("消费操作授权失败")
            return False

        request.session.pop(cls.OAUTH_AUTH_SESSION_KEY, None)
        request.session.pop(cls.SMS_SESSION_KEY, None)
        return True

    @staticmethod
    def get_client_ip(request) -> str:
        if getattr(settings, 'TRUST_PROXY_HEADERS', False):
            forwarded_ip = request.META.get('HTTP_X_REAL_IP', '')
            try:
                return str(ipaddress.ip_address(forwarded_ip))
            except ValueError:
                pass
        return request.META.get('REMOTE_ADDR', '')

    @classmethod
    def clear_session(cls, request) -> None:
        grant = request.session.pop(cls.OAUTH_AUTH_SESSION_KEY, None)
        if isinstance(grant, dict) and grant.get('code') and 'realm' in grant and 'provider' in grant:
            cache.delete(cls._grant_marker(grant))
        pending = request.session.pop(cls.OAUTH_STATE_SESSION_KEY, None)
        if isinstance(pending, dict) and pending.get('state') and 'realm' in pending and 'provider' in pending:
            cache.delete(cls._cache_key('oauth_state', pending['realm'], pending['provider'], pending['state']))
        request.session.pop(cls.SMS_SESSION_KEY, None)
        for key in list(request.session.keys()):
            if key.startswith(('auth_', 'oauth_user_info_', 'sms_verified_', 'sms_mobile_')):
                del request.session[key]

    @classmethod
    def get_oauth_user_info(cls, request, username: str) -> Optional[Dict[str, Any]]:
        grant = cls.get_authorization(request)
        if cls.can_operate(grant, 'oauth_factors') and grant['username'] == username:
            return grant.get('user_info')
        return None

    @classmethod
    def store_sms_verification(cls, request, username: str, mobile: str, code: str) -> bool:
        grant = cls.get_authorization(request)
        if not (mobile and cls.can_operate(grant, 'oauth_factors') and grant['username'] == username and code
                and constant_time_compare(grant['code'], code)):
            return False
        request.session[cls.SMS_SESSION_KEY] = {
            'authorization': cls._cache_key('oauth_grant', grant['realm'], grant['provider'], code),
            'expires_at': min(grant['expires_at'], time.time() + config.get('sms.code.expire_seconds', 300)),
        }
        return True

    @classmethod
    def verify_sms_verification(cls, request, username: str) -> bool:
        grant = cls.get_authorization(request)
        sms = request.session.get(cls.SMS_SESSION_KEY)
        return bool(
            cls.can_operate(grant, 'oauth_factors') and grant['username'] == username and sms
            and sms['authorization'] == cls._cache_key('oauth_grant', grant['realm'], grant['provider'], grant['code'])
            and sms['expires_at'] > time.time()
        )
