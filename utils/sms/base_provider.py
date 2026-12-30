# -*- coding: utf-8 -*-
"""
短信提供商抽象基类

所有短信提供商都应继承此类并实现所有抽象方法
"""
from abc import ABC, abstractmethod
from typing import Tuple, Dict, Any, Optional
from utils.config import get_config
from utils.logger_factory import get_logger

logger = get_logger(__name__)


class BaseSMSProvider(ABC):
    """
    短信提供商抽象基类
    
    所有短信提供商（阿里云、腾讯云、华为云等）都应继承此类
    """
    
    def __init__(self):
        """初始化提供商"""
        self.logger = logger
        self.config = get_config()
    
    @property
    @abstractmethod
    def provider_name(self) -> str:
        """
        提供商名称
        
        Returns:
            提供商显示名称（如：阿里云、腾讯云）
        """
        pass
    
    @property
    @abstractmethod
    def provider_type(self) -> str:
        """
        提供商类型标识
        
        Returns:
            提供商类型（如：aliyun、tencent、huawei）
        """
        pass
    
    @abstractmethod
    def send_verification_code(
        self, 
        mobile: str, 
        code: str,
        template_params: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, str]:
        """
        发送验证码短信
        
        Args:
            mobile: 手机号（已格式化，如：13800138000）
            code: 验证码
            template_params: 模板参数（可选），如：{"product": "密码服务", "expire": "5"}
            
        Returns:
            Tuple[成功状态, 消息ID或错误信息]
            
            成功: (True, "message_id_12345")
            失败: (False, "错误描述")
            
        Raises:
            SMSException: 发送失败时抛出异常
            
        Example:
            >>> provider = AliyunSMSProvider()
            >>> success, msg_id = provider.send_verification_code("13800138000", "123456")
            >>> if success:
            >>>     print(f"发送成功，消息ID: {msg_id}")
        """
        pass
    
    @abstractmethod
    def query_send_status(self, message_id: str) -> Tuple[bool, str]:
        """
        查询短信发送状态
        
        Args:
            message_id: 短信消息ID（send_verification_code返回的ID）
            
        Returns:
            Tuple[查询成功, 状态描述]
            
            成功查询: (True, "已送达")
            查询失败: (False, "查询失败原因")
            
        Note:
            某些提供商可能不支持状态查询，可以返回 (True, "不支持状态查询")
        """
        pass
    
    def validate_config(self) -> Tuple[bool, str]:
        """
        验证提供商配置是否完整
        
        Returns:
            Tuple[配置有效, 错误消息]
            
        Note:
            子类应重写此方法以验证必需的配置项
        """
        return True, "配置验证通过"
    
    def get_send_params(
        self, 
        mobile: str, 
        code: str,
        template_params: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        构建发送参数（可被子类重写）
        
        Args:
            mobile: 手机号
            code: 验证码
            template_params: 模板参数
            
        Returns:
            发送参数字典
        """
        return {
            'mobile': mobile,
            'code': code,
            'template_params': template_params or {}
        }
    
    def format_mobile(self, mobile: str) -> str:
        """
        格式化手机号（可被子类重写）
        
        Args:
            mobile: 原始手机号
            
        Returns:
            格式化后的手机号
            
        Note:
            默认去除空格和短横线，子类可以根据提供商要求重写
        """
        return mobile.replace(' ', '').replace('-', '').strip()

    def _log_send_success(self):
        self.logger.info("[%s] 验证码发送成功", self.provider_name)

    def _log_send_failure(self):
        self.logger.warning("[%s] 验证码发送失败", self.provider_name)
