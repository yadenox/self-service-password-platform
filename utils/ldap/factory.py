# -*- coding: utf-8 -*-
"""
LDAP适配器工厂
根据配置创建相应的LDAP适配器实例
"""

from itertools import chain

from .adapter import LDAPAdapter
from .errors import LDAPException, LDAPErrorCode
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.extensions import add_provider, discover_provider_classes
from utils.logger_factory import get_logger
from utils.plugins import provider_classes

logger = get_logger(__name__)
_BUILTIN_IDS = ('ad', 'openldap')


class LDAPFactory:
    """LDAP适配器工厂"""
    
    # 适配器注册表
    _adapters = {}
    rejected: dict[str, str] = {}

    @classmethod
    def adapter_type(cls, name):
        return cls._adapters.get(name) if isinstance(name, str) else None

    @classmethod
    def require_adapter_type(cls, name):
        adapter = cls.adapter_type(name)
        if adapter is None:
            if name in _BUILTIN_IDS:
                raise ConfigurationError('ldap.type', f'目录插件 {name} 不可用。请检查插件文件和依赖。')
            raise ConfigurationError('ldap.type', '请选择已安装的目录类型')
        return adapter

    @classmethod
    def configuration_extension(cls, name):
        adapter = cls.adapter_type(name)
        if adapter is not None:
            packaged = cls._packaged_extension(adapter, name)
            explicit = getattr(adapter, 'config_extension', None)
            if packaged is not None and (packaged.fields or packaged.realm_fields):
                return packaged
            return explicit or packaged
        return None

    @staticmethod
    def _packaged_extension(adapter, name):
        return vars(adapter).get('_schema_extensions', {}).get(name)

    @classmethod
    def validate_configuration(cls, name, config):
        adapter = cls.require_adapter_type(name)
        explicit = getattr(adapter, 'config_extension', None)
        packaged = cls._packaged_extension(adapter, name)
        if explicit is not None or packaged is not None:
            from .config_extension import validate_directory_extension

            for extension in (explicit, packaged):
                if extension is not None:
                    validate_directory_extension(config, name, extension, legacy=name in _BUILTIN_IDS)
        adapter.validate_configuration(config)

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
            supported_types = ', '.join(cls.get_supported_types())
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
        if not isinstance(ldap_type, str):
            raise ValueError('Invalid LDAP adapter ID')
        
        methods = adapter_class.authentication_methods
        if not isinstance(methods, tuple) or not methods or any(method not in ('simple', 'ntlm') for method in methods):
            raise ValueError('Invalid LDAP authentication methods')
        name = ldap_type.lower()
        extension = getattr(adapter_class, 'config_extension', None)
        if extension is not None:
            from .config_extension import validate_directory_declaration

            validate_directory_declaration(name, extension)
        plugin = vars(adapter_class).get('__plugin__')
        schema_extension = None
        if plugin is not None and plugin.kind == 'directory' and plugin.id == name:
            from .config_extension import directory_extension_from_schema, validate_directory_schema_compatibility

            schema_extension = directory_extension_from_schema(name, source=plugin.path / 'schema.json')
            if extension is not None:
                validate_directory_schema_compatibility(extension, schema_extension)
        add_provider(cls._adapters, name, adapter_class, LDAPAdapter)
        if schema_extension is not None:
            adapter_class._schema_extensions = {name: schema_extension}
        cls.rejected.pop(name, None)
        logger.info(f"注册LDAP适配器: {ldap_type} -> {adapter_class.__name__}")
    
    @classmethod
    def get_supported_types(cls) -> list:
        """获取支持的LDAP类型列表"""
        return [name for name in _BUILTIN_IDS if name in cls._adapters] + [
            name for name in cls._adapters if name not in _BUILTIN_IDS
        ]

    @classmethod
    def discover_adapters(cls):
        def failed(name):
            cls.rejected[name] = '请检查目录适配器模块及依赖。'

        candidates = chain(
            discover_provider_classes(
                'utils.ldap.adapters', LDAPAdapter, suffix='_adapter', exclude=_BUILTIN_IDS, on_error=failed,
            ),
            provider_classes('directory', LDAPAdapter, failed),
        )
        for name, adapter in candidates:
            if cls.adapter_type(name) is adapter:
                continue
            try:
                cls.register_adapter(name, adapter)
            except (TypeError, ValueError):
                cls.rejected[name] = '目录适配器标识重复或声明无效。'
                logger.warning('Invalid LDAP adapter %s', name)


LDAPFactory.discover_adapters()
