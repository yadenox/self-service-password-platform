# -*- coding: utf-8 -*-
"""
错误码标准化模块
统一管理应用中所有错误码和对应的用户友好消息
"""
from django.utils.translation import gettext, gettext_noop

from enum import Enum
from typing import Dict, Optional


class ErrorCode(Enum):
    """
    应用错误码枚举
    
    命名规范：
    - CATEGORY_SPECIFIC_ERROR
    - 类别包括：FORM, AUTH, LDAP, OAUTH, SESSION, VALIDATION
    """
    
    # 表单验证错误 (1xxx)
    FORM_VALIDATION_ERROR = "FORM_VALIDATION_ERROR"
    FORM_PASSWORDS_MISMATCH = "FORM_PASSWORDS_MISMATCH"
    FORM_USERNAME_EMPTY = "FORM_USERNAME_EMPTY"
    
    # 认证相关错误 (2xxx)
    AUTH_INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    AUTH_ACCOUNT_LOCKED = "ACCOUNT_LOCKED"
    AUTH_ACCOUNT_DISABLED = "ACCOUNT_DISABLED"
    AUTH_ACCOUNT_NOT_FOUND = "ACCOUNT_NOT_FOUND"
    AUTH_PASSWORD_EXPIRED = "PASSWORD_EXPIRED"
    AUTH_ACCOUNT_EXPIRED = "ACCOUNT_EXPIRED"
    
    # LDAP操作错误 (3xxx)
    LDAP_CONNECTION_ERROR = "LDAP_CONNECTION_ERROR"
    LDAP_SEARCH_ERROR = "LDAP_SEARCH_ERROR"
    LDAP_MODIFY_ERROR = "LDAP_MODIFY_ERROR"
    LDAP_TIMEOUT_ERROR = "LDAP_TIMEOUT_ERROR"
    
    # OAuth相关错误 (4xxx)
    OAUTH_INVALID_CODE = "INVALID_CODE"
    OAUTH_GET_USER_FAILED = "OAUTH_GET_USER_FAILED"
    OAUTH_USER_INACTIVE = "OAUTH_USER_INACTIVE"
    OAUTH_NO_IDENTIFIER = "OAUTH_NO_IDENTIFIER"
    OAUTH_ERROR = "OAUTH_ERROR"
    
    # 会话相关错误 (5xxx)
    SESSION_EXPIRED = "SESSION_EXPIRED"
    SESSION_INVALID = "SESSION_INVALID"
    
    # 密码验证错误 (6xxx)
    VALIDATION_PASSWORD_TOO_SHORT = "PASSWORD_TOO_SHORT"
    VALIDATION_PASSWORD_TOO_LONG = "PASSWORD_TOO_LONG"
    VALIDATION_PASSWORD_WEAK = "PASSWORD_WEAK"
    VALIDATION_PASSWORD_FORBIDDEN = "PASSWORD_FORBIDDEN"
    VALIDATION_USERNAME_FORMAT = "USERNAME_FORMAT_ERROR"
    
    # 通用错误 (9xxx)
    INTERNAL_ERROR = "INTERNAL_ERROR"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    UNKNOWN_ERROR = "UNKNOWN_ERROR"


# 错误码对应的用户友好消息
ERROR_MESSAGES: Dict[str, str] = {
    # 表单验证
    ErrorCode.FORM_VALIDATION_ERROR.value: gettext_noop("请核对填写的信息后再试。"),
    ErrorCode.FORM_PASSWORDS_MISMATCH.value: gettext_noop("两次输入的密码不一致"),
    ErrorCode.FORM_USERNAME_EMPTY.value: gettext_noop("请输入企业账号。"),
    
    # 认证相关
    ErrorCode.AUTH_INVALID_CREDENTIALS.value: gettext_noop("账号或密码不正确，请重新输入"),
    ErrorCode.AUTH_ACCOUNT_LOCKED.value: gettext_noop("账号已锁定，请解锁账号或联系 IT 服务台。"),
    ErrorCode.AUTH_ACCOUNT_DISABLED.value: gettext_noop("账号已禁用，请联系 IT 服务台。"),
    ErrorCode.AUTH_ACCOUNT_NOT_FOUND.value: gettext_noop("未能确认企业账号，请核对后重试。"),
    ErrorCode.AUTH_PASSWORD_EXPIRED.value: gettext_noop("密码已过期，请验证身份后重置密码。"),
    ErrorCode.AUTH_ACCOUNT_EXPIRED.value: gettext_noop("账号已过期，请联系 IT 服务台。"),
    
    # LDAP操作
    ErrorCode.LDAP_CONNECTION_ERROR.value: gettext_noop("暂时无法连接账号服务，请稍后重试或联系 IT 服务台。"),
    ErrorCode.LDAP_SEARCH_ERROR.value: gettext_noop("暂时无法查询账号，请稍后重试。"),
    ErrorCode.LDAP_MODIFY_ERROR.value: gettext_noop("此次操作未完成，请稍后重试。"),
    ErrorCode.LDAP_TIMEOUT_ERROR.value: gettext_noop("账号服务响应超时，请稍后重试。"),
    
    # OAuth
    ErrorCode.OAUTH_INVALID_CODE.value: gettext_noop("本次验证已失效，请重新开始。"),
    ErrorCode.OAUTH_GET_USER_FAILED.value: gettext_noop("暂时无法获取账号信息，请重新验证身份。"),
    ErrorCode.OAUTH_USER_INACTIVE.value: gettext_noop("无法确认员工身份，请联系 IT 服务台。"),
    ErrorCode.OAUTH_NO_IDENTIFIER.value: gettext_noop("无法确认企业账号，请联系 IT 服务台。"),
    ErrorCode.OAUTH_ERROR.value: gettext_noop("未能验证身份，请重试。"),
    
    # 会话
    ErrorCode.SESSION_EXPIRED.value: gettext_noop("登录已过期，请重新登录。"),
    ErrorCode.SESSION_INVALID.value: gettext_noop("登录已失效，请重新登录。"),
    
    # 密码验证
    ErrorCode.VALIDATION_PASSWORD_TOO_SHORT.value: gettext_noop("密码长度不足，请使用更长的密码"),
    ErrorCode.VALIDATION_PASSWORD_TOO_LONG.value: gettext_noop("密码长度超出限制"),
    ErrorCode.VALIDATION_PASSWORD_WEAK.value: gettext_noop("密码强度不足，请使用更复杂的密码"),
    ErrorCode.VALIDATION_PASSWORD_FORBIDDEN.value: gettext_noop("密码包含禁用内容，请重新设置"),
    ErrorCode.VALIDATION_USERNAME_FORMAT.value: gettext_noop("请核对企业账号的格式。"),
    
    # 通用
    ErrorCode.INTERNAL_ERROR.value: gettext_noop("暂时无法完成操作，请联系 IT 服务台。"),
    ErrorCode.METHOD_NOT_ALLOWED.value: gettext_noop("请返回操作页面后重试。"),
    ErrorCode.UNKNOWN_ERROR.value: gettext_noop("暂时无法完成操作，请联系 IT 服务台。"),
}


def get_error_message(error_code: str, default: Optional[str] = None) -> str:
    """
    根据错误码获取用户友好的错误消息
    
    Args:
        error_code: 错误码（字符串或ErrorCode枚举值）
        default: 如果错误码不存在时的默认消息
        
    Returns:
        错误消息字符串
        
    Example:
        >>> msg = get_error_message(ErrorCode.AUTH_INVALID_CREDENTIALS)
        >>> msg = get_error_message("INVALID_CREDENTIALS")
    """
    if isinstance(error_code, ErrorCode):
        error_code = error_code.value
    
    message = ERROR_MESSAGES.get(error_code)
    return gettext(message) if message else default or gettext("暂时无法完成操作，请稍后重试。")


def get_ldap_error_code(ldap_result_code: str) -> ErrorCode:
    """
    将LDAP错误代码映射到应用错误码
    
    Args:
        ldap_result_code: LDAP返回的错误代码（如 '52e', '775' 等）
        
    Returns:
        对应的ErrorCode枚举值
        
    Reference:
        https://ldapwiki.com/wiki/Common%20Active%20Directory%20Bind%20Errors
    """
    ldap_error_mapping = {
        '52e': ErrorCode.AUTH_INVALID_CREDENTIALS,  # 用户名或密码错误
        '525': ErrorCode.AUTH_ACCOUNT_NOT_FOUND,    # 账号不存在
        '533': ErrorCode.AUTH_ACCOUNT_DISABLED,     # 账号已禁用
        '532': ErrorCode.AUTH_PASSWORD_EXPIRED,     # 密码已过期
        '701': ErrorCode.AUTH_ACCOUNT_EXPIRED,      # 账号已过期
        '773': ErrorCode.AUTH_PASSWORD_EXPIRED,     # 必须修改密码
        '775': ErrorCode.AUTH_ACCOUNT_LOCKED,       # 账号被锁定
    }
    
    return ldap_error_mapping.get(
        ldap_result_code,
        ErrorCode.LDAP_CONNECTION_ERROR
    )


def format_error_response(error_code: ErrorCode, details: Optional[str] = None) -> Dict:
    """
    格式化错误响应
    
    Args:
        error_code: 错误码枚举
        details: 额外的错误详情（可选，用于日志）
        
    Returns:
        标准化的错误响应字典
        
    Example:
        >>> response = format_error_response(ErrorCode.AUTH_ACCOUNT_LOCKED, "User: john")
        >>> # Returns: {'error_code': 'ACCOUNT_LOCKED', 'message': '...', 'details': 'User: john'}
    """
    response = {
        'error_code': error_code.value,
        'message': get_error_message(error_code),
    }
    
    if details:
        response['details'] = details
    
    return response
