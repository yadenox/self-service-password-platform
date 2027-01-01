# -*- coding: utf-8 -*-
"""
密码验证器 - 统一的密码策略和验证逻辑
"""
import re
from pathlib import Path
from typing import Tuple, List, Optional
from dataclasses import dataclass, field
from utils.config import get_config
from utils.config.config_manager import ConfigurationError


@dataclass
class PasswordPolicy:
    """密码策略配置"""
    min_length: int = 8
    max_length: int = 30
    require_uppercase: bool = True
    require_lowercase: bool = True
    require_digits: bool = True
    require_special_chars: bool = True
    forbidden_patterns: List[str] = field(default_factory=list)
    forbidden_password_file: str = ""
    forbidden_regex: List[str] = field(default_factory=list)
    check_history: bool = False
    history_count: int = 3

    @classmethod
    def from_config(cls, config=None) -> 'PasswordPolicy':
        """从配置文件加载密码策略"""
        if config is None:
            config = get_config()
        policy_config = config.get_dict('password_policy')
        
        forbidden = policy_config.get('forbidden_patterns', [])
        forbidden_file = policy_config.get('forbidden_password_file', '')
        forbidden_regex = policy_config.get('forbidden_regex', [])
        
        return cls(
            min_length=policy_config.get('min_length', 8),
            max_length=policy_config.get('max_length', 30),
            require_uppercase=policy_config.get('require_uppercase', True),
            require_lowercase=policy_config.get('require_lowercase', True),
            require_digits=policy_config.get('require_digits', True),
            require_special_chars=policy_config.get('require_special_chars', True),
            forbidden_patterns=forbidden if forbidden is not None else [],
            forbidden_password_file=forbidden_file,
            forbidden_regex=forbidden_regex if forbidden_regex is not None else [],
            check_history=policy_config.get('check_history', False),
            history_count=policy_config.get('history_count', 3)
        )


class PasswordValidator:
    """
    密码验证器
    
    支持：
    - 基础格式验证（长度、字符类型）
    - 禁用模式验证（精确匹配、正则表达式）
    - 外部弱密码字典验证
    - 密码强度评估
    
    Example:
        validator = PasswordValidator()
        is_valid, message = validator.validate('NewPass123!@#')
        
        # 获取密码强度
        strength = validator.get_password_strength('NewPass123!@#')
    """
    
    def __init__(self, policy: Optional[PasswordPolicy] = None):
        """
        初始化验证器
        
        Args:
            policy: 密码策略，如果为None则从配置加载
        """
        self.policy = policy or PasswordPolicy.from_config()
        if self.policy.check_history:
            raise ConfigurationError('password_policy.check_history', '请在目录中配置密码历史策略')
        for field_name in ('forbidden_patterns', 'forbidden_regex'):
            patterns = getattr(self.policy, field_name)
            if not isinstance(patterns, list) or not all(isinstance(pattern, str) for pattern in patterns):
                raise ConfigurationError(f'password_policy.{field_name}', '此项必须为字符串列表')
        self._weak_passwords = self._load_weak_passwords()
        self._compiled_regex = self._compile_forbidden_regex()

    def _load_weak_passwords(self) -> List[str]:
        """从外部文件加载弱密码字典"""
        field_name = 'password_policy.forbidden_password_file'
        filename = self.policy.forbidden_password_file
        if filename is None:
            return []
        if not isinstance(filename, str):
            raise ConfigurationError(field_name, '此项必须为文件路径或空字符串')
        if not filename.strip():
            return []

        file_path = Path(__file__).resolve().parent.parent / filename
        weak_passwords = []
        try:
            with file_path.open(encoding='utf-8') as wordlist:
                for line in wordlist:
                    line = line.strip()
                    if line and not line.startswith('#'):
                        weak_passwords.append(line.lower())
        except (OSError, ValueError):
            raise ConfigurationError(field_name, '无法读取 UTF-8 弱密码字典文件') from None

        return weak_passwords
    
    def _compile_forbidden_regex(self) -> List[re.Pattern]:
        """编译禁用正则表达式列表"""
        try:
            return [re.compile(pattern, re.IGNORECASE) for pattern in self.policy.forbidden_regex]
        except (re.error, OverflowError, RecursionError):
            raise ConfigurationError('password_policy.forbidden_regex', '存在无法编译的正则表达式') from None

    def validate(self, password: str, *, translate=str) -> Tuple[bool, str]:
        """
        验证密码
        
        Args:
            password: 待验证的密码
            translate: 可选的展示文案翻译函数
            
        Returns:
            (是否有效, 错误消息)
        """
        # 检查长度
        if not password:
            return False, translate("密码不能为空")
        
        if len(password) < self.policy.min_length:
            return False, translate("密码长度不能少于%(length)s个字符") % {"length": self.policy.min_length}
        
        if len(password) > self.policy.max_length:
            return False, translate("密码长度不能超过%(length)s个字符") % {"length": self.policy.max_length}
        
        # 检查必需字符类型
        errors = []
        
        if self.policy.require_uppercase and not re.search(r'[A-Z]', password):
            errors.append(translate("需包含大写字母"))
        
        if self.policy.require_lowercase and not re.search(r'[a-z]', password):
            errors.append(translate("需包含小写字母"))
        
        if self.policy.require_digits and not re.search(r'\d', password):
            errors.append(translate("需包含数字"))
        
        if self.policy.require_special_chars and not re.search(r'[!@#$%^&*()_+\-=\[\]{};:\'",.<>?/\\|`~]', password):
            errors.append(translate("需包含特殊字符"))
        
        if errors:
            return False, translate("密码必须%(requirements)s") % {"requirements": translate(" 、").join(errors)}
        
        # 检查禁用模式
        for forbidden in self.policy.forbidden_patterns:
            if forbidden.lower() in password.lower():
                return False, translate("密码包含禁用词汇，请重新设置")
        
        # 检查弱密码字典
        if password.lower() in self._weak_passwords:
            return False, translate("密码过于简单或常见，请使用更复杂的密码")
        
        # 检查正则表达式规则
        for regex_pattern in self._compiled_regex:
            if regex_pattern.search(password):
                return False, translate("密码格式不符合安全要求，请重新设置")
        
        return True, ""

    def validate_format(self, password: str) -> Tuple[bool, str]:
        """验证格式（长度和字符类型）"""
        return self.validate(password)

    def validate_not_reused(self, new_password: str, old_password: str) -> Tuple[bool, str]:
        """
        检查新密码是否与旧密码相同
        
        Args:
            new_password: 新密码
            old_password: 旧密码
            
        Returns:
            (是否有效, 错误消息)
        """
        if new_password == old_password:
            return False, "新密码不能与当前密码相同。"
        return True, ""

    def validate_confirmation(self, password: str, confirmation: str) -> Tuple[bool, str]:
        """
        检查密码确认是否一致
        
        Args:
            password: 密码
            confirmation: 确认密码
            
        Returns:
            (是否有效, 错误消息)
        """
        if password != confirmation:
            return False, "两次输入的密码不一致"
        return True, ""

    def get_password_strength(self, password: str) -> str:
        """
        获取密码强度
        
        Args:
            password: 密码
            
        Returns:
            强度等级：weak, medium, strong
        """
        if not password:
            return "weak"
        
        score = 0
        
        # 长度评分
        if len(password) >= self.policy.min_length:
            score += 1
        if len(password) >= 12:
            score += 1
        if len(password) >= 16:
            score += 1
        
        # 字符类型评分
        if re.search(r'[a-z]', password):
            score += 1
        if re.search(r'[A-Z]', password):
            score += 1
        if re.search(r'\d', password):
            score += 1
        if re.search(r'[!@#$%^&*()_+\-=\[\]{};:\'",.<>?/\\|`~]', password):
            score += 1
        
        # 重复字符扣分
        if re.search(r'(.)\1{2,}', password):
            score -= 1
        
        # 顺序字符扣分
        if re.search(r'(abc|bcd|cde|123|234|345|qwe|wer|ert)', password.lower()):
            score -= 1
        
        # 判断强度
        if score >= 6:
            return "strong"
        elif score >= 4:
            return "medium"
        else:
            return "weak"

    def get_policy_description(self) -> str:
        """
        获取密码策略描述
        
        Returns:
            人类可读的密码策略描述
        """
        requirements = []
        requirements.append(f"{self.policy.min_length}到{self.policy.max_length}个字符")
        
        if self.policy.require_uppercase:
            requirements.append("包含大写字母")
        if self.policy.require_lowercase:
            requirements.append("包含小写字母")
        if self.policy.require_digits:
            requirements.append("包含数字")
        if self.policy.require_special_chars:
            requirements.append("包含特殊字符")
        
        return "，".join(requirements)

    @staticmethod
    def build_regex_pattern(policy: PasswordPolicy) -> str:
        """
        构建正则表达式模式
        
        Args:
            policy: 密码策略
            
        Returns:
            可用于HTML5 pattern属性的正则表达式
        """
        pattern = f"(?=.*[a-z])(?=.*[A-Z])(?=.*\\d)(?=.*[!@#$%^&*()_+\\-=\\[\\]{{}};:'\",.<>?/\\\\|`~]).{{{policy.min_length},{policy.max_length}}}"
        return pattern


# 全局密码验证器单例
_password_validator = None


def get_password_validator(policy: Optional[PasswordPolicy] = None) -> PasswordValidator:
    """获取全局密码验证器实例"""
    global _password_validator
    if _password_validator is None:
        _password_validator = PasswordValidator(policy)
    return _password_validator


def reset_password_validator() -> None:
    """Discard the cached policy after installing the effective startup configuration."""
    global _password_validator
    _password_validator = None
