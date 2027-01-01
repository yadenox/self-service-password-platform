# -*- coding: utf-8 -*-
"""
SMS providers package

提供多种SMS服务提供商实现
"""
from importlib import import_module

from utils.plugins import load_legacy_provider

_LEGACY_EXPORTS = {
    'MockSMSProvider': 'mock_provider',
    'AliyunSMSProvider': 'aliyun_provider',
    'TencentSMSProvider': 'tencent_provider',
    'HuaweiSMSProvider': 'huawei_provider',
}
__all__ = list(_LEGACY_EXPORTS)


def _load_legacy_sms_provider(name):
    load_legacy_provider(name)
    # SMS registration binds the adapter's configuration contract.
    import_module('utils.sms.factory')


def __getattr__(name):
    if name in _LEGACY_EXPORTS:
        return getattr(import_module('.' + _LEGACY_EXPORTS[name], __name__), name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
