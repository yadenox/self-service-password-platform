# -*- coding: utf-8 -*-
"""
SMS 提供商工厂

负责创建和管理不同的SMS服务提供商实例
"""
from inspect import getattr_static
from typing import Dict, Type, Optional
from utils.config import get_config
from utils.config.extensions import _valid_extension, add_provider, is_deferred_callback
from utils.config.sms_provider_contracts import (
    _supports_capability, accepts_arguments, configured_sms_capabilities, is_legacy_sms_provider, sms_constructor_kwargs,
    sms_provider_extension, validate_sms_provider,
)
from utils.logger_factory import get_logger
from utils.plugins import provider_classes
from .base_provider import BaseSMSProvider
from .errors import SMSException, SMSErrorCode

logger = get_logger(__name__)


# These keys belong to the shared SMS configuration, including deployment-only options.
_RESERVED_SECTIONS = frozenset({'enabled', 'provider', 'code', 'mobile_mapping', 'rate_limiting'})


class SMSFactory:
    """
    SMS 提供商工厂
    
    支持：
    1. 动态加载SMS提供商
    2. 提供商注册机制
    3. 根据配置创建提供商实例
    """
    
    # 提供商注册表（类级别）
    _providers: Dict[str, Type[BaseSMSProvider]] = {}
    rejected: Dict[str, str] = {}
    
    # 当前提供商实例缓存
    _current_provider: Optional[BaseSMSProvider] = None
    
    @classmethod
    def register_provider(cls, name: str, provider_class: Type[BaseSMSProvider]):
        """
        注册SMS提供商
        
        Args:
            name: 提供商名称（如 'mock', 'aliyun', 'tencent'）
            provider_class: 提供商类
        """
        if name in _RESERVED_SECTIONS:
            raise ValueError('短信模块标识与系统配置项重名')
        if isinstance(provider_class, type) and name not in cls._providers:
            declared = getattr_static(provider_class, 'provider_type', None)
            if isinstance(declared, str) and declared != name:
                raise ValueError('短信模块标识须与 provider_type 一致')
            for method in ('__init__', 'validate_config', 'send_verification_code', 'send_expiry_notice'):
                if is_deferred_callback(getattr(provider_class, method, None)):
                    raise ValueError(f'短信适配器 {method} 须为同步方法')
        if isinstance(provider_class, type):
            extension = vars(provider_class).get('config_extension')
            plugin = vars(provider_class).get('__plugin__')
            if plugin is not None:
                from utils.config.provider_schema import sms_extension_from_plugin

                extension = sms_extension_from_plugin(
                    plugin, validate_values=getattr(provider_class, 'validate_values', None),
                    field_validators=getattr(provider_class, 'field_validators', None),
                )
            if extension is not None and not _valid_extension(extension, kind='sms'):
                raise ValueError('短信配置声明无效')
            if plugin is not None:
                declared = frozenset(plugin.manifest['capabilities'])
                if (extension.capabilities != declared
                        or not all(_supports_capability(provider_class, capability, extension) for capability in declared)):
                    raise ValueError('短信插件的能力声明与实现不一致')
                provider_class.config_extension = extension
        add_provider(cls._providers, name, provider_class, BaseSMSProvider)
        cls.rejected.pop(name, None)
        logger.debug(f"SMS提供商已注册: {name}")
    
    @classmethod
    def create_provider(cls, provider_name: Optional[str] = None, *, capability=None, for_expiry=False) -> BaseSMSProvider:
        """
        创建SMS提供商实例
        
        Args:
            provider_name: 提供商名称（可选，默认从配置读取）
            
        Returns:
            SMS提供商实例
            
        Raises:
            SMSException: 创建失败时抛出
        """
        config = get_config()
        if for_expiry:
            capability = 'expiry'
        
        # 从配置获取提供商名称
        if provider_name is None:
            provider_name = config.get('sms.provider', 'mock')
        
        logger.debug(f"创建SMS提供商: {provider_name}")
        
        # 检查提供商是否已注册
        if provider_name not in cls._providers:
            logger.error(f"未注册的SMS提供商: {provider_name}")
            raise SMSException(
                SMSErrorCode.PROVIDER_NOT_FOUND,
                f"SMS提供商 '{provider_name}' 未注册",
                "create_provider"
            )
        
        # 获取提供商类
        provider_class = cls._providers[provider_name]
        
        # 创建实例
        try:
            if capability is not None and sms_provider_extension(provider_name, capability) is None:
                raise SMSException(SMSErrorCode.CONFIGURATION_ERROR, '短信服务商未实现该用途', 'create_provider')
            provider = provider_class(**sms_constructor_kwargs(provider_class, capability))
            if provider.provider_type != provider_name:
                raise SMSException(SMSErrorCode.CONFIGURATION_ERROR, '短信模块标识与 provider_type 不一致', 'create_provider')
            logger.info(f"SMS提供商创建成功: {provider_name}")
            return provider
        except SMSException:
            raise
        except Exception as e:
            logger.error("SMS提供商创建失败")
            raise SMSException(
                SMSErrorCode.CONFIGURATION_ERROR,
                "创建SMS提供商失败",
                "create_provider",
                e
            )
    
    @classmethod
    def get_current_provider(cls, *, capability=None) -> BaseSMSProvider:
        """
        获取当前配置的SMS提供商实例（单例模式）
        
        Returns:
            SMS提供商实例
            
        Raises:
            SMSException: 获取失败时抛出
        """
        if capability in ('expiry', 'contact_notice'):
            return cls.create_provider(capability=capability)
        if cls._current_provider is None:
            cls._current_provider = cls.create_provider(capability=capability)
        
        return cls._current_provider
    
    @classmethod
    def reset_current_provider(cls):
        """
        重置当前提供商实例（用于配置变更后重新加载）
        """
        cls._current_provider = None
        logger.debug("当前SMS提供商已重置")
    
    @classmethod
    def list_providers(cls) -> list:
        """
        列出所有已注册的提供商
        
        Returns:
            提供商名称列表
        """
        return list(cls._providers.keys())
    
    @classmethod
    def validate_provider_config(cls, provider_name: str, *, capability=None) -> bool:
        """
        验证指定提供商的配置
        
        Args:
            provider_name: 提供商名称
            
        Returns:
            配置是否有效
        """
        try:
            config = get_config()
            extension = sms_provider_extension(provider_name)
            if capability is not None:
                purposes = (capability,)
            elif extension is not None:
                purposes = configured_sms_capabilities(config) if provider_name == config.get('sms.provider') else ()
                purposes = purposes or (next(name for name in ('verification', 'recovery', 'expiry', 'contact_notice')
                                              if name in extension.capabilities),)
            elif is_legacy_sms_provider(provider_name):
                purposes = (None,)
            else:
                return False
            for purpose in purposes:
                if purpose is not None:
                    validate_sms_provider(config, purpose, provider_name=provider_name)
                provider = cls.create_provider(provider_name, capability=purpose)
                validate = provider.validate_config
                options = sms_constructor_kwargs(type(provider), purpose)
                result = validate(**options) if accepts_arguments(validate, **options) else validate()
                # The built-in adapters signal success by returning None.
                if not (result is None or result is True or isinstance(result, tuple) and result and result[0] is True):
                    return False
            return True
        except Exception:
            logger.error("SMS提供商配置验证失败")
            return False
    
    @classmethod
    def get_provider_info(cls, provider_name: str) -> dict:
        """
        获取提供商信息
        
        Args:
            provider_name: 提供商名称
            
        Returns:
            提供商信息字典
        """
        if provider_name not in cls._providers:
            return {
                'name': provider_name,
                'registered': False
            }
        
        provider_class = cls._providers[provider_name]
        
        return {
            'name': provider_name,
            'registered': True,
            'class': provider_class.__name__,
            'module': provider_class.__module__
        }

def _register_builtin_providers():
    def failed(name):
        SMSFactory.rejected[name] = '请检查模块依赖，并确保只定义一个适配器'

    for name, provider in provider_classes('sms', BaseSMSProvider, on_error=failed):
        try:
            SMSFactory.register_provider(name, provider)
        except Exception:
            # Do not expose module exceptions or configuration values in diagnostics.
            SMSFactory.rejected[name] = ('模块标识与系统配置项重名，请更换标识' if name in _RESERVED_SECTIONS
                                         else '请检查模块标识、provider_type、同步方法和字段声明')
            logger.warning('SMS provider registration rejected for %s', name)


# 便捷函数：获取当前SMS提供商实例
def get_sms_provider() -> BaseSMSProvider:
    """
    获取当前配置的SMS提供商实例（便捷函数）
    
    Returns:
        SMS提供商实例
    """
    return SMSFactory.get_current_provider()


# 模块导入时自动注册提供商
_register_builtin_providers()
