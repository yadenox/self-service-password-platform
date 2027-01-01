# -*- coding: utf-8 -*-
"""
短信服务模块

提供插件化的短信验证码发送和验证功能，支持多种短信提供商
"""
from .code_manager import SMSCodeManager
from .mobile_resolver import MobileResolver
from .errors import SMSException, SMSErrorCode

__all__ = [
    'SMSFactory',
    'get_sms_provider',
    'SMSCodeManager',
    'MobileResolver',
    'SMSException',
    'SMSErrorCode',
]


def __getattr__(name):
    if name in ('SMSFactory', 'get_sms_provider'):
        # A provider can import its base class without starting discovery mid-import.
        from . import factory

        return getattr(factory, name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
