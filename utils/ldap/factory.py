# -*- coding: utf-8 -*-
"""
LDAP适配器工厂
根据配置创建相应的LDAP适配器实例
"""

from .adapter import LDAPAdapter
from .ad_adapter import ADAdapter
from .openldap_adapter import OpenLDAPAdapter
from .errors import LDAPException, LDAPErrorCode
from utils.config import get_config
from utils.config.extensions import add_provider, discover_provider_classes
from utils.logger_factory import get_logger

logger = get_logger(__name__)


class LDAPFactory:
    """LDAP适配器工厂"""
    
    # 适配器注册表
    _adapters = {
        'ad': ADAdapter,
        'openldap': OpenLDAPAdapter
    }

    @classmethod
    def adapter_type(cls, name):
        return cls._adapters.get(name) if isinstance(name, str) else None

    @classmethod
    def supports(cls, operation, config=None):
        config = get_config() if config is None else config
        adapter = cls.adapter_type(config.get('ldap.type', 'ad'))
        return adapter is not None and adapter.supports(operation, config)
    
    @classmethod
    def create_adapter(cls, ldap_type: str = None, *, read_only=False, config=None) -> LDAPAdapter:
        """
        创建LDAP适配器
        
        Args:
            ldap_type: LDAP类型 ('ad' 或 'openldap'),如果为None则从配置读取
            read_only: 仅执行查询，允许按配置尝试只读副本
            config: 可选配置来源，管理命令可以使用单独加载的配置
            
        Returns:
            LDAP适配器实例
            
        Raises:
            LDAPException: 如果LDAP类型不支持
        """
        selected_config = get_config() if config is None else config
        
        # 从配置读取LDAP类型
        if ldap_type is None:
            ldap_type = selected_config.get('ldap.type', 'ad')
        ldap_type = ldap_type.lower() if isinstance(ldap_type, str) else ''
        
        logger.debug(f"创建LDAP适配器: type={ldap_type}")
        
        # 检查是否支持
        if ldap_type not in cls._adapters:
            supported_types = ', '.join(cls._adapters.keys())
            error_msg = f"不支持的LDAP类型: {ldap_type} (支持: {supported_types})"
            logger.error(error_msg)
            raise LDAPException(
                LDAPErrorCode.CONFIGURATION_ERROR,
                error_msg,
                'factory'
            )
        
        # 创建适配器实例
        adapter_class = cls._adapters[ldap_type]
        if read_only or config is not None:
            adapter = adapter_class(read_only=read_only, config=config)
        else:
            adapter = adapter_class()
        
        logger.info(f"LDAP适配器创建成功: {ldap_type} -> {adapter_class.__name__}")
        return adapter
    
    @classmethod
    def register_adapter(cls, ldap_type: str, adapter_class: type):
        """
        注册新的适配器类型
        
        Args:
            ldap_type: LDAP类型标识
            adapter_class: 适配器类 (必须继承自LDAPAdapter)
        """
        if not isinstance(adapter_class, type) or not issubclass(adapter_class, LDAPAdapter):
            raise TypeError(f"适配器类必须继承自LDAPAdapter: {adapter_class}")
        
        methods = adapter_class.authentication_methods
        if not isinstance(methods, tuple) or not methods or any(method not in ('simple', 'ntlm') for method in methods):
            raise ValueError('Invalid LDAP authentication methods')
        add_provider(cls._adapters, ldap_type.lower(), adapter_class, LDAPAdapter)
        logger.info(f"注册LDAP适配器: {ldap_type} -> {adapter_class.__name__}")
    
    @classmethod
    def get_supported_types(cls) -> list:
        """获取支持的LDAP类型列表"""
        return list(cls._adapters.keys())


    @classmethod
    def discover_adapters(cls):
        for name, adapter in discover_provider_classes('utils.ldap.adapters', LDAPAdapter, suffix='_adapter'):
            try:
                cls.register_adapter(name, adapter)
            except (TypeError, ValueError):
                logger.warning('Invalid LDAP adapter %s', name)


LDAPFactory.discover_adapters()
