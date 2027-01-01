# -*- coding: utf-8 -*-
"""
OAuth工厂 - 创建和管理OAuth提供商实例
"""
from dataclasses import replace
from typing import Dict, Type
from utils.config import get_config
from utils.config.extensions import _valid_extension, add_provider
from utils.oauth.base_provider import BaseOAuthProvider
from utils.oauth.login import LoginDeclarationError, OAuthLogin, validate_client_marker_declaration
from utils.plugins import provider_classes
import logging

logger = logging.getLogger(__name__)


class OAuthFactory:
    """
    OAuth提供商工厂
    
    根据配置动态创建相应的OAuth提供商实例
    
    Example:
        factory = OAuthFactory()
        provider = factory.create_provider('example')
        status, user_id, user_info = provider.get_user_detail(code, redirect_uri)
    """
    
    # 提供商映射表（提供商类型 -> 提供商类）
    rejected = {}
    _providers: Dict[str, Type[BaseOAuthProvider]] = {}
    
    @classmethod
    def register_provider(cls, provider_type: str, provider_class: Type[BaseOAuthProvider]) -> None:
        """
        注册OAuth提供商
        
        Args:
            provider_type: 提供商类型（ding、wework等）
            provider_class: 提供商类
        """
        name = provider_type.lower()
        if name in ('auto', 'local', 'directory', 'recovery', 'unavailable'):
            raise LoginDeclarationError('登录标识为系统保留名称')
        attributes = vars(provider_class) if isinstance(provider_class, type) else {}
        login = getattr(provider_class, 'login', None)
        if login is not None:
            if not isinstance(login, OAuthLogin):
                raise LoginDeclarationError('未正确声明 OAuthLogin')
            login.validate_declaration()
            office_client_markers = attributes.get('office_client_markers', ())
            validate_client_marker_declaration(office_client_markers)
            if office_client_markers and login.client_markers:
                raise LoginDeclarationError('客户端标识格式错误或重复')
            office_markers = cls.office_client_marker_map()
            if any(office_markers.get(marker.lower(), name) != name for marker in office_client_markers):
                raise LoginDeclarationError('办公客户端标识与其他登录方式重复')
            login.validate_directory_binding_owner(name)
        plugin = attributes.get('__plugin__')
        extension = attributes.get('config_extension')
        if plugin is not None:
            from utils.config.authentication_schema import (
                AuthenticationSchemaCredentials, AuthenticationSchemaExtension, authentication_schema,
            )

            if login is None or plugin.kind != 'authentication' or plugin.id != name or 'login' not in plugin.capabilities:
                raise LoginDeclarationError('认证插件须声明与插件 ID 一致的登录入口。')
            if isinstance(extension, AuthenticationSchemaCredentials):
                if extension.validate_schema is not None:
                    login = replace(login, validate_schema=extension.validate_schema, validate_in_development=True)
            elif not isinstance(extension, AuthenticationSchemaExtension):
                login, extension = authentication_schema(name, login, directory=plugin.path)
        if extension is not None or 'config_extension' in attributes:
            if not _valid_extension(extension, kind='oauth'):
                raise LoginDeclarationError('配置字段或凭据目标声明无效')
        if plugin is not None:
            provider_class.login = login
            if extension is not None:
                provider_class.config_extension = extension
        add_provider(cls._providers, name, provider_class, BaseOAuthProvider)
        cls.rejected.pop(name, None)
        logger.info(f"已注册OAuth提供商: {provider_type}")
    
    @classmethod
    def create_provider(cls, provider_type: str) -> BaseOAuthProvider:
        """
        创建OAuth提供商实例
        
        Args:
            provider_type: 提供商类型
            
        Returns:
            提供商实例
            
        Raises:
            ValueError: 提供商类型不支持或未注册
        """
        provider_type = provider_type.lower()
        
        if provider_type not in cls._providers:
            raise ValueError(f"不支持的OAuth提供商类型: {provider_type}")
        
        provider_class = cls._providers[provider_type]
        provider = provider_class()
        logger.debug(f"创建了{provider.provider_name}提供商实例")
        return provider
    
    @classmethod
    def default_provider_type(cls) -> str:
        return get_config().get('auth.provider', '')

    @classmethod
    def get_current_provider(cls) -> BaseOAuthProvider:
        """
        获取当前配置的OAuth提供商实例
        
        Returns:
            提供商实例
            
        Raises:
            ValueError: 配置中的提供商类型不支持
        """
        return cls.create_provider(cls.default_provider_type())
    
    @classmethod
    def is_provider_registered(cls, provider_type: str) -> bool:
        """
        检查提供商是否已注册
        
        Args:
            provider_type: 提供商类型
            
        Returns:
            是否已注册
        """
        return provider_type.lower() in cls._providers
    
    @classmethod
    def get_registered_providers(cls) -> list:
        """获取所有已注册的提供商类型"""
        return list(cls._providers.keys())

    @classmethod
    def login_providers(cls):
        return {
            name: provider.login for name, provider in cls._providers.items()
            if isinstance(getattr(provider, 'login', None), OAuthLogin)
        }

    @classmethod
    def office_client_marker_map(cls):
        # Each registered provider declares its own office identity. Derived
        # providers may reuse login metadata without taking over that identity.
        return {
            marker.lower(): name for name in cls.login_providers()
            for marker in vars(cls._providers[name]).get('office_client_markers', ())
        }

    @classmethod
    def validate_client_markers(cls, providers):
        office_markers = cls.office_client_marker_map()
        owners = {}
        for name in providers:
            for marker in cls.login_for(name).client_markers:
                marker = marker.lower()
                if marker in office_markers or owners.setdefault(marker, name) != name:
                    raise ValueError('客户端标识与内置客户端或本组织其他登录方式重复')

    @classmethod
    def login_for(cls, name):
        provider = cls.provider_class(name)
        login = getattr(provider, 'login', None)
        return login if isinstance(login, OAuthLogin) else None

    @classmethod
    def provider_class(cls, name):
        return cls._providers.get(name)

    @classmethod
    def login_label(cls, name, *, admin=False):
        login = cls.login_for(name)
        return ((login.admin_label if admin else '') or login.label) if login else name


def _register_builtin_providers() -> None:
    def failed(name):
        OAuthFactory.rejected[name] = '请检查模块依赖，并确保只定义一个适配器'

    for name, provider in provider_classes('authentication', BaseOAuthProvider, on_error=failed):
        try:
            OAuthFactory.register_provider(name, provider)
        except LoginDeclarationError as exc:
            OAuthFactory.rejected[name] = str(exc)
            logger.warning('OAuth login declaration rejected for %s', name)
        except (Exception, SystemExit):
            # Adapter-defined attributes may raise. Never display their exception text.
            OAuthFactory.rejected[name] = '请检查适配器类型、名称冲突和字段声明'
            logger.warning('OAuth provider registration rejected for %s', name)


# 全局工厂单例
_oauth_factory = OAuthFactory()


def get_oauth_factory() -> OAuthFactory:
    """获取OAuth工厂实例"""
    return _oauth_factory


_register_builtin_providers()
