"""Compatibility imports for OAuth providers installed as authentication plugins."""

from importlib import import_module


_PROVIDERS = {'DingTalkProvider': 'ding_provider', 'WeWorkProvider': 'wework_provider'}
__all__ = list(_PROVIDERS)


def __getattr__(name):
    if name not in _PROVIDERS:
        raise AttributeError(name)
    try:
        module = import_module(f'.{_PROVIDERS[name]}', __name__)
    except ImportError:
        raise AttributeError(name) from None
    return getattr(module, name)
