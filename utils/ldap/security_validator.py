# -*- coding: utf-8 -*-
"""
LDAP安全验证器
验证服务账号的权限是否符合安全要求
"""

import re
from typing import Tuple, List, Optional
from .adapter import LDAPAdapter
from .errors import LDAPException, LDAPErrorCode
from utils.config import get_config
from utils.logger_factory import get_logger

logger = get_logger(__name__)


class LDAPSecurityValidator:
    """LDAP安全验证器"""
    
    def __init__(self, adapter: LDAPAdapter, *, config=None):
        """
        初始化安全验证器
        
        Args:
            adapter: LDAP适配器实例
        """
        self.adapter = adapter
        self.config = get_config() if config is None else config
        
        # 读取安全配置
        security_config = self.config.get('ldap.security', {})
        
        # 是否启用验证
        self.enabled = security_config.get('validate_permissions_on_startup', True)
        
        # 危险组配置 (列表,每项可以是字典或字符串)
        self.dangerous_groups = security_config.get('dangerous_groups', [])
        
        # 推荐组配置 (列表,每项可以是字典或字符串)
        self.recommended_groups = security_config.get('recommended_groups', [])
        
        # 是否强制要求推荐组
        self.require_recommended = security_config.get('require_recommended_group', False)
        
        # 验证模式: strict(严格), warning(警告), disabled(禁用)
        self.validation_mode = security_config.get('validation_mode', 'warning').lower()
        
        logger.debug(f"安全验证器初始化: mode={self.validation_mode}, "
                    f"dangerous_groups={len(self.dangerous_groups)}, "
                    f"recommended_groups={len(self.recommended_groups)}")
    
    def validate_service_account(self, username: Optional[str] = None) -> Tuple[bool, str]:
        """
        验证服务账号权限
        
        Args:
            username: 服务账号用户名,如果为None则从配置读取
            
        Returns:
            (是否通过验证, 消息)
            
        Raises:
            LDAPException: 验证过程中发生错误
        """
        # 检查是否启用验证
        if not self.enabled:
            logger.debug("安全验证已禁用")
            return True, "安全验证已禁用"
        
        # 检查验证模式
        if self.validation_mode == 'disabled':
            logger.debug("验证模式为disabled")
            return True, "验证模式为disabled"
        
        try:
            account = username or self.adapter.login_user
            if not account:
                raise LDAPException(LDAPErrorCode.CONFIGURATION_ERROR, "未配置 LDAP 服务账号")
            if self._is_system_admin(account):
                message = "LDAP 服务账号是系统级管理员账号"
                if self.validation_mode == 'strict':
                    logger.error(message)
                    return False, message
                logger.warning(message)
                return True, message

            if username is None:
                success, group_dns = self.adapter.get_service_account_groups()
            else:
                success, group_dns = self.adapter.get_user_groups(username)
            if not success:
                return False, "无法获取 LDAP 服务账号的组信息"
            group_names = [self.adapter.extract_group_name(dn).casefold() for dn in group_dns]

            if self._check_dangerous_groups(group_dns, group_names):
                msg = "LDAP 服务账号属于高危组"
                logger.error(msg)
                return False, msg
            
            # 检查推荐组
            if self.recommended_groups or self.require_recommended:
                in_recommended = self._check_recommended_groups(group_dns, group_names)
                
                if not in_recommended:
                    msg = "LDAP 服务账号不属于推荐组"
                    
                    if self.require_recommended:
                        # 强制要求推荐组
                        logger.error(f"{msg} (强制要求)")
                        return False, f"{msg}\n强制要求服务账号属于推荐组之一"
                    else:
                        # 仅警告
                        logger.warning(msg)
            
            # 验证通过
            msg = "服务账号权限检查通过"
            logger.info(msg)
            return True, msg
        
        except LDAPException as error:
            logger.error("LDAP 服务账号权限验证失败，错误码 %s", error.code)
            raise
        except Exception as error:
            logger.error("LDAP 服务账号权限验证异常，类型 %s", type(error).__name__)
            raise LDAPException(
                LDAPErrorCode.INTERNAL_ERROR,
                "LDAP 服务账号权限验证失败",
                self.adapter.ldap_type,
            ) from error
    
    def _is_system_admin(self, account: str) -> bool:
        admin_config = self.config.get('ldap.security.system_admins', {})
        exact = {value.casefold() for value in admin_config.get('exact_matches', [])}
        short_name = account.rsplit('\\', 1)[-1].split('@', 1)[0]
        if account.casefold() in exact or short_name.casefold() in exact:
            return True
        if self.adapter.ldap_type == 'ad' and short_name.casefold() in {'administrator', 'krbtgt'}:
            return True
        if '=' in account:
            account_dn = self.adapter._dn_key(account)
            if any(
                self.adapter._dn_key(name) == account_dn
                for name in admin_config.get('exact_matches', []) if '=' in name
            ):
                return True
        patterns = admin_config.get('patterns', [])
        if not exact and not patterns:
            patterns = [r'^cn=admin,dc=', r'^cn=Manager,dc=', r'^uid=root,']
        return any(re.search(pattern, account, re.IGNORECASE) for pattern in patterns)

    def _check_dangerous_groups(self, group_dns: List[str], group_names: List[str]) -> bool:
        return any(self._is_group_matched(group, group_dns, group_names) for group in self.dangerous_groups)

    def _check_recommended_groups(self, group_dns: List[str], group_names: List[str]) -> bool:
        return any(self._is_group_matched(group, group_dns, group_names) for group in self.recommended_groups)

    def _is_group_matched(self, group_config, group_dns: List[str], group_names: List[str]) -> bool:
        if isinstance(group_config, str):
            return group_config.casefold() in group_names
        if not isinstance(group_config, dict):
            return False
        if 'dn' in group_config:
            group = self.adapter._dn_key(group_config['dn'])
            return any(self.adapter._dn_key(dn) == group for dn in group_dns)
        if 'name' in group_config:
            return group_config['name'].casefold() in group_names
        if 'pattern' in group_config:
            pattern = re.compile(group_config['pattern'], re.IGNORECASE)
            return any(pattern.match(dn) for dn in group_dns)
        return False
