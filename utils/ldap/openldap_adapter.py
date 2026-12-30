# -*- coding: utf-8 -*-
"""
OpenLDAP适配器实现
将OpenLDAP操作封装为统一的LDAP接口
"""

from datetime import datetime, timedelta, timezone
from ldap3 import BASE, Connection, MODIFY_REPLACE, MODIFY_DELETE
from ldap3.operation.search import compile_filter, parse_filter
from ldap3.protocol.controls import build_control
from ldap3.protocol.formatters.formatters import format_time
import re
import hashlib
import base64
import os
from typing import Tuple, List, Dict, Optional
from .ldap_escape import LDAPEscape
from .adapter import ACCOUNT_NOT_LOCKED_MESSAGE, LDAPAdapter
from .errors import LDAPException, LDAPErrorCode
from .error_messages import (
    get_ldap_error_message,
    category_to_error_code
)
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.logger_factory import get_logger
logger = get_logger(__name__)


class OpenLDAPAdapter(LDAPAdapter):
    """OpenLDAP适配器"""

    label = 'OpenLDAP'
    capabilities = frozenset({'query', 'lock_status', 'change', 'reset', 'unlock', 'directory_roles'})
    group_object_classes = ('groupOfNames', 'groupOfUniqueNames')
    group_member_attributes = ('member', 'uniqueMember')
    stable_id_attr = 'entryUUID'
    expiry_attributes = ('pwdPolicySubentry', 'pwdChangedTime', 'pwdReset')

    def __init__(self, *, read_only=False, config=None):
        """初始化OpenLDAP适配器"""
        super().__init__(read_only=read_only)
        
        config = get_config() if config is None else config
        self.ldap_type = 'openldap'
        try:
            self.lock_detection_configs = self._lock_rules(config)
        except ConfigurationError as error:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, str(error)) from None
        
        # 通用LDAP配置
        self.ldap_host = config.get('ldap.host')
        self.use_ssl = config.get('ldap.use_ssl', True)
        self.port = config.get('ldap.port', 636)
        self.base_dn = config.get('ldap.base_dn', '')
        self.connection_timeout = config.get('ldap.connection_timeout', 10)
        self.response_timeout = config.get('ldap.response_timeout', 30)
        
        # 服务账号凭据
        self.login_user = config.get('ldap.login_user')
        self.login_password = config.get('ldap.login_password')
        
        self.authentication = self._load_authentication(config)
        
        # OpenLDAP属性映射 (支持配置化)
        attr_config = config.get('ldap.openldap.attributes', {})
        self.password_attr = attr_config.get('password', 'userPassword')
        self.username_attr = attr_config.get('username', 'uid')
        self.lockout_attr = attr_config.get('lockout_time', 'pwdAccountLockedTime')
        self.member_of_attr = attr_config.get('member_of', 'memberOf')
        self.object_class = attr_config.get('object_class', 'inetOrgPerson')
        
        # 密码hash算法 (支持配置化)
        self.password_hash = config.get('ldap.openldap.password_hash', 'ssha').upper()
        
        # 搜索过滤器 (支持配置化，支持多 objectClass)
        # 默认支持 inetOrgPerson、posixAccount、shadowAccount 三种 objectClass
        # 格式: (|(&(objectClass=inetOrgPerson)(uid={}))(&(objectClass=posixAccount)(uid={}))(&(objectClass=shadowAccount)(uid={})))
        self.search_filter = config.get('ldap.search_filter') or (
            f'(|(&(objectClass=inetOrgPerson)({self.username_attr}={{}}))(&(objectClass=posixAccount)({self.username_attr}={{}}))(&(objectClass=shadowAccount)({self.username_attr}={{}})))'
        )
        self.search_attributes = config.get(
            'ldap.search_attributes',
            [self.username_attr, 'mail', 'cn', 'displayName']
        )
        
        # 用户DN模板 (可选)
        self.user_dn_template = config.get('ldap.user_dn_template', '')
        
        # ppolicy配置
        ppolicy_config = config.get('ldap.openldap.ppolicy', {})
        self.ppolicy_enabled = ppolicy_config.get('enabled', True)
        self.ppolicy_dn = ppolicy_config.get('policy_dn', '')
        self.detect_user_policy = ppolicy_config.get('detect_user_policy', True)
        
        # memberOf overlay检测
        self.memberof_overlay = config.get('ldap.openldap.memberof_overlay', True)
        self.use_member_of = self.memberof_overlay
        self.groups_base_dn = config.get('ldap.groups_base_dn') or f'ou=groups,{self.base_dn}'
        
        # 账号状态配置（与AD使用统一结构）
        account_status = config.get('ldap.openldap.account_status', {})
        
        # =======================================================================
        # 新版多机制检测配置
        # =======================================================================
        
        # 禁用检测配置（按优先级尝试）
        self.disable_detection_configs = account_status.get('disable_detection', [
            {
                'attribute': 'nsAccountLock',
                'mechanism': '389ds',
                'check': 'value',
                'disabled_values': ['true', 'TRUE', '1']
            }
        ])
        
        # 密码属性配置
        password_config = account_status.get('password', {})
        self.password_attributes = password_config.get('attributes', ['userPassword'])
        self.password_auto_add = password_config.get('auto_add', True)
        self.password_hash_algorithm = password_config.get('hash_algorithm', 'ssha').upper()
        
        # 是否启用自动检测机制
        self.auto_detect_mechanism = account_status.get('auto_detect_mechanism', True)
        
        # =======================================================================
        # 向后兼容配置（旧版本配置格式）
        # =======================================================================
        self.enabled_codes = account_status.get('enabled', [])  # OpenLDAP通常无统一启用标志
        self.disabled_codes = account_status.get('disabled', ['true'])  # 禁用标志值列表
        self.locked_codes = account_status.get('locked', ['exists'])  # 锁定检查方式
        self.password_expired_codes = account_status.get('password_expired', [])  # 通常依赖ppolicy
        
        # 属性配置（向后兼容）
        self.disabled_attribute = account_status.get('disabled_attribute', 'nsAccountLock')
        self.locked_attribute = account_status.get('locked_attribute', 'pwdAccountLockedTime')
        
        # 如果新配置为空，使用旧配置构建默认值
        if 'disable_detection' not in account_status and (
                self.disabled_attribute != 'nsAccountLock' or 'disabled' in account_status):
            # 使用旧配置构建禁用检测配置
            self.disable_detection_configs = [
                {
                    'attribute': self.disabled_attribute,
                    'mechanism': 'legacy',
                    'check': 'value',
                    'disabled_values': self.disabled_codes
                }
            ] if self.disabled_codes else []

        self._validate_state_rules(self.lock_detection_configs, lock=True)
        self._validate_state_rules(self.disable_detection_configs, lock=False)
        self.state_attributes = tuple(rule['attribute'] for rule in [
            *self.lock_detection_configs, *self.disable_detection_configs,
        ])
        self._load_target_protection(config)
        
        # TLS配置（与AD使用相同的加载逻辑）
        self.tls_config = self._load_tls_config(config)
        self._load_read_hosts(config)

    @staticmethod
    def _lock_rules(config):
        status_field = 'ldap.openldap.account_status'
        status = config.get(status_field, {})
        if not isinstance(status, dict):
            raise ConfigurationError(status_field, '此项必须为映射。')
        ppolicy_field = 'ldap.openldap.ppolicy'
        ppolicy = config.get(ppolicy_field, {})
        if not isinstance(ppolicy, dict):
            raise ConfigurationError(ppolicy_field, '此项必须为映射。')
        if 'lock_detection' in status:
            if not isinstance(status['lock_detection'], list):
                raise ConfigurationError(f'{status_field}.lock_detection', '锁定检测规则必须为列表。')
            return status['lock_detection']
        attribute = status.get('locked_attribute', 'pwdAccountLockedTime')
        if attribute != 'pwdAccountLockedTime' or 'locked' in status:
            values = status.get('locked', ['exists'])
            if not values:
                return []
            if not isinstance(values, (list, str)):
                raise ConfigurationError(f'{status_field}.locked', '锁定值必须为列表。')
            return [{
                'attribute': attribute,
                'mechanism': 'legacy',
                'check': 'exists' if 'exists' in values else 'value',
                'locked_values': values,
                'unlock_action': 'delete',
            }]
        if not ppolicy.get('enabled', True):
            return []
        return [{'attribute': attribute, 'mechanism': 'ppolicy', 'check': 'exists', 'unlock_action': 'delete'}]

    @classmethod
    def supports(cls, operation, config):
        if operation in {'lock_status', 'unlock', 'directory_roles'}:
            try:
                return super().supports(operation, config) and bool(cls._lock_rules(config))
            except ConfigurationError:
                return False
        return super().supports(operation, config)

    @classmethod
    def validate_configuration(cls, config):
        cls._lock_rules(config)

    def _validate_state_rules(self, rules, *, lock):
        if not isinstance(rules, list):
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "OpenLDAP 账号状态规则必须是列表")
        for rule in rules:
            if not isinstance(rule, dict) or not re.fullmatch(
                r'[a-zA-Z][a-zA-Z0-9-]*', str(rule.get('attribute', ''))
            ):
                raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "OpenLDAP 状态规则的属性无效")
            check = rule.get('check', 'value')
            if check not in ({'exists', 'value'} if lock else {'exists', 'value', 'expire_date'}):
                raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "OpenLDAP 状态规则的检查类型无效")
            if check == 'value':
                values = rule.get('locked_values' if lock else 'disabled_values')
                if not isinstance(values, list) or not values:
                    raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "OpenLDAP 状态规则缺少匹配值")
            if lock and rule.get('unlock_action', 'delete') not in {'delete', 'set_value'}:
                raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "OpenLDAP 解锁操作配置无效")

    def _matching_rule(self, entry, rules, *, lock):
        if not self.auto_detect_mechanism:
            rules = rules[:1]
        for rule in rules:
            attr = rule['attribute']
            check = rule.get('check', 'value')
            if check == 'exists':
                if self._values(entry, attr, raw=True):
                    return rule
                continue
            if check == 'expire_date':
                expiry = self._integer(entry, attr)
                if expiry is not None and 0 < expiry <= int(datetime.now(timezone.utc).timestamp() // 86400):
                    return rule
                continue
            key = 'locked_values' if lock else 'disabled_values'
            expected = {str(value).casefold() for value in rule[key]}
            try:
                if any(self._text(value).casefold() in expected for value in self._values(entry, attr, raw=True)):
                    return rule
            except (UnicodeDecodeError, TypeError) as error:
                raise self._error(LDAPErrorCode.SEARCH_FAILED, "OpenLDAP 账号状态属性无效") from error
        return None

    def _account_state(self, entry):
        lock = self._matching_rule(entry, self.lock_detection_configs, lock=True)
        disabled = self._matching_rule(entry, self.disable_detection_configs, lock=False)
        return {
            'exists': True,
            'locked': bool(lock) if self.lock_detection_configs else None,
            'disabled': bool(disabled),
            'expired': bool(disabled and disabled.get('check') == 'expire_date'),
            'password_expired': False,
            'lock_mechanism': lock.get('mechanism') if lock else None,
            'disable_mechanism': disabled.get('mechanism') if disabled else None,
            'warnings': [] if self.lock_detection_configs else ['LOCK_DETECTION_NOT_SUPPORTED'],
            'details': {},
        }

    def detect_lock_mechanism(self, username: str) -> Optional[Dict]:
        entry, _, _ = self._target(username, allow_ineligible=True)
        return self._matching_rule(entry, self.lock_detection_configs, lock=True)

    def detect_disable_mechanism(self, username: str) -> Optional[Dict]:
        entry, _, _ = self._target(username, allow_ineligible=True)
        return self._matching_rule(entry, self.disable_detection_configs, lock=False)

    def connect(self) -> Tuple[bool, str]:
        return self._connect(Connection)

    def authenticate(self, username: str, password: str) -> Tuple[bool, str]:
        self._require_primary()
        _, identity, _ = self._target(username)
        with self._user_connection(Connection, identity, password):
            return True, "认证成功"

    def _user_bind_error(self, error, username):
        try:
            if self.is_account_locked(username)[1]:
                return self._error(LDAPErrorCode.ACCOUNT_LOCKED)
        except LDAPException:
            pass
        return super()._user_bind_error(error, username)

    def _write_rejected(self, code, diagnostic, message):
        if isinstance(code, int):
            info = get_ldap_error_message(code, lang='zh')
            if info:
                return self._error(category_to_error_code(info['category']), info['message'])
        return super()._write_rejected(code, diagnostic, message)

    def _assertion_control(self, identity):
        # RFC 4528 使检查和修改作用在同一个目录对象上。
        guard = f'(entryUUID={identity["stable_id"]})'
        filt = parse_filter(guard, None, False, False, None, False).elements[0]
        return build_control('1.3.6.1.1.12', True, compile_filter(filt))

    def reset_password(self, username: str, new_password: str,
                       old_password: str = None) -> Tuple[bool, str]:
        if old_password is not None:
            return self.change_password(username, old_password, new_password)
        password = self._hash_password(new_password)
        _, identity, _ = self._write_target(username)
        return self._write(
            self.conn, self.conn.modify, message="密码重置成功", dn=identity['dn'],
            changes={self.password_attr: [(MODIFY_REPLACE, [password])]},
            controls=[self._assertion_control(identity)],
        )

    def change_password(self, username: str, old_password: str,
                        new_password: str) -> Tuple[bool, str]:
        _, identity, status = self._write_target(username)
        if status['locked']:
            raise self._error(LDAPErrorCode.ACCOUNT_LOCKED)
        old_value = old_password.encode('utf-8')
        new_value = new_password.encode('utf-8')
        if not old_value or not new_value:
            raise self._error(LDAPErrorCode.INVALID_PARAMETER, "密码不能为空")
        with self._user_connection(Connection, identity, old_value) as user:
            _, _, status = self._write_target(username)
            if status['locked']:
                raise self._error(LDAPErrorCode.ACCOUNT_LOCKED)
            return self._write(
                user, user.extend.standard.modify_password, message="密码修改成功",
                old_password=old_value, new_password=new_value,
            )

    def _hash_password(self, password: str) -> str:
        """
        hash密码
        
        支持的hash算法:
        - SSHA: Salted SHA-1 (推荐)
        - SHA: SHA-1
        - MD5: MD5 (不推荐)
        - ARGON2: Argon2 (现代安全哈希，推荐)
        - BCRYPT: bcrypt (现代安全哈希，推荐)
        - CRYPT: Unix crypt
        - PLAIN: 明文 (仅测试用)
        """
        algorithm = self.password_hash.upper()
        
        if algorithm == 'SSHA':
            return self._ssha_hash(password)
        elif algorithm == 'SHA':
            return self._sha_hash(password)
        elif algorithm == 'MD5':
            return self._md5_hash(password)
        elif algorithm == 'PLAIN':
            return password  # 明文,不推荐
        elif algorithm == 'ARGON2':
            # ARGON2 - 现代安全哈希算法
            try:
                import argon2
                hasher = argon2.PasswordHasher()
                return hasher.hash(password)
            except ImportError:
                logger.warning("argon2-cffi 未安装，降级使用 SSHA")
                return self._ssha_hash(password)
        elif algorithm == 'BCRYPT':
            # BCRYPT - 现代安全哈希算法
            try:
                import bcrypt
                return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
            except ImportError:
                logger.warning("bcrypt 未安装，降级使用 SSHA")
                return self._ssha_hash(password)
        else:
            # 默认使用SSHA
            logger.warning(f"未知的hash算法 {self.password_hash}, 使用SSHA")
            return self._ssha_hash(password)
    
    def _ssha_hash(self, password: str) -> str:
        """生成SSHA hash"""
        # 生成随机salt
        salt = os.urandom(4)
        
        # SHA-1 hash
        hash_obj = hashlib.sha1(password.encode('utf-8'))
        hash_obj.update(salt)
        digest = hash_obj.digest()
        
        # Base64编码 (digest + salt)
        encoded = base64.b64encode(digest + salt).decode('utf-8')
        
        return f'{{SSHA}}{encoded}'
    
    def _sha_hash(self, password: str) -> str:
        """生成SHA hash"""
        hash_obj = hashlib.sha1(password.encode('utf-8'))
        digest = hash_obj.digest()
        encoded = base64.b64encode(digest).decode('utf-8')
        return f'{{SHA}}{encoded}'
    
    def _md5_hash(self, password: str) -> str:
        """生成MD5 hash"""
        hash_obj = hashlib.md5(password.encode('utf-8'))
        digest = hash_obj.digest()
        encoded = base64.b64encode(digest).decode('utf-8')
        return f'{{MD5}}{encoded}'
    
    # ========== 账号管理 ==========
    
    def unlock_account(self, username: str) -> Tuple[bool, str]:
        entry, identity, status = self._write_target(username)
        if status['locked'] is None:
            raise self._error(LDAPErrorCode.OPERATION_NOT_SUPPORTED, "未配置 OpenLDAP 锁定状态检查")
        if not status['locked']:
            return True, ACCOUNT_NOT_LOCKED_MESSAGE

        rule = self._matching_rule(entry, self.lock_detection_configs, lock=True)
        remaining = [configured for configured in self.lock_detection_configs if configured != rule]
        if self._matching_rule(entry, remaining, lock=True) and self.auto_detect_mechanism:
            raise self._error(LDAPErrorCode.OPERATION_NOT_SUPPORTED, "账号存在多个锁定标志")
        action = rule.get('unlock_action', 'delete')
        change = ((MODIFY_REPLACE, [rule.get('unlock_value', 'false')])
                  if action == 'set_value' else (MODIFY_DELETE, []))
        return self._write(
            self.conn, self.conn.modify, message="账号解锁成功", dn=identity['dn'],
            changes={rule['attribute']: [change]}, controls=[self._assertion_control(identity)],
        )

    def _groups_for_entry(self, entry):
        if self.use_member_of:
            return super()._groups_for_entry(entry)
        dn = LDAPEscape.escape_filter_value(entry.entry_dn)
        username = self._one_value(entry, self.username_attr)
        match_uid = f'(memberUid={LDAPEscape.escape_filter_value(self._text(username))})' if username else ''
        group_filter = f'(|(member={dn})(uniqueMember={dn}){match_uid})'
        groups = self._search_entries(self.groups_base_dn, group_filter, [])
        return [group.entry_dn for group in groups]

    def _password_expiry(self, entry, status):
        result = {'password_expiry_known': False, 'password_expires_at': None}
        if not self.ppolicy_enabled:
            return result
        if self._text(self._one_value(entry, 'pwdReset', raw=True)).casefold() == 'true':
            result['password_expired'] = True
            return result

        user_policy = self._one_value(entry, 'pwdPolicySubentry') if self.detect_user_policy else None
        policy_dn = self._text(user_policy) if user_policy is not None else self.ppolicy_dn
        if not policy_dn:
            return result
        policies = self._search_entries(policy_dn, '(objectClass=pwdPolicy)', ['pwdMaxAge'], scope=BASE)
        if len(policies) != 1:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "无法确认 OpenLDAP 密码策略")
        max_age = self._integer(policies[0], 'pwdMaxAge')
        changed_at = self._one_value(entry, 'pwdChangedTime', raw=True)
        if max_age == 0:
            result['password_expiry_known'] = True
        elif max_age and changed_at is not None:
            try:
                changed_at = format_time(changed_at)
                if not isinstance(changed_at, datetime) or changed_at.tzinfo is None or max_age < 0:
                    raise ValueError
                expiry = changed_at + timedelta(seconds=max_age)
            except (ValueError, TypeError, OverflowError) as error:
                raise self._error(LDAPErrorCode.SEARCH_FAILED, "OpenLDAP 密码有效期无效") from error
            result.update(
                password_expires_at=expiry,
                password_expiry_known=True,
                password_expired=expiry <= datetime.now(timezone.utc),
            )
        return result

    def extract_group_name(self, group_dn: str) -> str:
        """从组DN中提取组名"""
        # OpenLDAP格式: cn=admins,ou=groups,dc=company,dc=com
        # 提取第一个cn的值
        match = re.match(r'^cn=([^,]+)', group_dn, re.IGNORECASE)
        if match:
            return match.group(1)
        return group_dn
    
    # ========== 密码策略管理 ==========
    
    def get_password_policy(self, username: str = None) -> Dict:
        """读取用户或默认 ppolicy 的密码策略。"""
        if not self.ppolicy_enabled:
            return {}
        attr_mapping = {
            'pwdMinLength': ('min_length', int),
            'pwdMaxAge': ('max_age', int),
            'pwdMinAge': ('min_age', int),
            'pwdInHistory': ('history_length', int),
            'pwdCheckQuality': ('check_quality', int),
            'pwdMaxFailure': ('max_failure', int),
            'pwdLockout': ('lockout_enabled', self._policy_bool),
            'pwdLockoutDuration': ('lockout_duration', int),
            'pwdFailureCountInterval': ('failure_count_interval', int),
            'pwdExpireWarning': ('expire_warning', int),
            'pwdGraceAuthNLimit': ('grace_auth_limit', int),
            'pwdMustChange': ('must_change', self._policy_bool),
            'pwdAllowUserChange': ('allow_user_change', self._policy_bool),
            'pwdSafeModify': ('safe_modify', self._policy_bool),
        }
        try:
            policy_dn = self.ppolicy_dn
            if username and self.detect_user_policy:
                entry = self._read_user_entry(username, ['pwdPolicySubentry'])
                user_policy = self._one_value(entry, 'pwdPolicySubentry')
                if user_policy is not None:
                    policy_dn = self._text(user_policy)
            if not policy_dn:
                return {}
            entries = self._search_entries(policy_dn, '(objectClass=pwdPolicy)', list(attr_mapping), scope=BASE)
            if len(entries) != 1:
                return {}
            policy = {}
            for name, (key, convert) in attr_mapping.items():
                value = self._one_value(entries[0], name, raw=True)
                if value is not None:
                    policy[key] = convert(value)
            return policy
        except (LDAPException, TypeError, ValueError) as error:
            logger.warning("无法读取 OpenLDAP 密码策略，类型 %s", type(error).__name__)
            return {}

    def _policy_bool(self, value):
        return self._text(value).upper() in {'TRUE', '1', 'YES'}

    def get_user_password_attrs(self, username: str) -> Dict:
        """读取用户密码策略的操作属性。"""
        attrs = [
            'pwdChangedTime', 'pwdFailureTime', 'pwdAccountLockedTime', 'pwdReset',
            'pwdPolicySubentry', 'pwdGraceUseTime', 'pwdExpireWarningSent',
        ]
        try:
            entry = self._read_user_entry(username, attrs)
            result = {}
            for attr in attrs:
                values = self._values(entry, attr)
                if values:
                    content = [self._text(value) for value in values]
                    result[attr] = content if attr in {'pwdFailureTime', 'pwdGraceUseTime'} else content[0]
            return result
        except (LDAPException, TypeError, ValueError) as error:
            logger.warning("无法读取 OpenLDAP 用户密码属性，类型 %s", type(error).__name__)
            return {}

    def get_password_requirements(self, username: str = None) -> Dict:
        """
        获取密码要求（用于前端显示）
        
        将密码策略转换为前端友好的格式，包含描述文本和验证规则。
        
        Args:
            username: 用户名（可选，用于获取用户特定策略）
            
        Returns:
            格式化的密码要求字典，包含：
            - min_length: 最小长度
            - max_length: 最大长度（通常为空或不限制）
            - history_count: 密码历史数量
            - requirements: 要求列表，每项包含：
                - key: 要求标识
                - label: 显示文本
                - value: 配置值
            - rules: 前端验证规则（可用于表单验证）
        """
        # 获取密码策略
        policy = self.get_password_policy(username)
        
        # 构建密码要求
        requirements = []
        
        # 最小长度
        if 'min_length' in policy:
            requirements.append({
                'key': 'min_length',
                'label': f"密码长度至少 {policy['min_length']} 个字符",
                'value': policy['min_length']
            })
        
        # 密码历史
        if 'history_length' in policy and policy['history_length'] > 0:
            requirements.append({
                'key': 'history',
                'label': f"不能使用最近 {policy['history_length']} 次使用过的密码",
                'value': policy['history_length']
            })
        
        # 密码质量检查
        if 'check_quality' in policy:
            quality_map = {
                0: "不检查密码质量",
                1: "检查密码质量（建议）",
                2: "严格检查密码质量"
            }
            quality = policy['check_quality']
            if quality > 0:
                requirements.append({
                    'key': 'quality',
                    'label': "密码需满足复杂度要求",
                    'value': quality,
                    'description': quality_map.get(quality, "")
                })
        
        # 密码过期
        if 'max_age' in policy and policy['max_age'] > 0:
            days = policy['max_age'] // 86400
            if days > 0:
                requirements.append({
                    'key': 'max_age',
                    'label': f"密码有效期为 {days} 天",
                    'value': policy['max_age']
                })
        
        # 账户锁定策略
        if policy.get('lockout_enabled') and 'max_failure' in policy:
            requirements.append({
                'key': 'lockout',
                'label': f"连续 {policy['max_failure']} 次密码错误将锁定账户",
                'value': policy['max_failure']
            })
        
        # 构建验证规则
        rules = {}
        
        if 'min_length' in policy:
            rules['minLength'] = policy['min_length']
        
        if 'history_length' in policy and policy['history_length'] > 0:
            rules['historyCount'] = policy['history_length']
        
        # 构建返回结果
        result = {
            'min_length': policy.get('min_length', 0),
            'max_length': None,  # OpenLDAP 通常不限制最大长度
            'history_count': policy.get('history_length', 0),
            'requirements': requirements,
            'rules': rules,
            'policy_source': 'ppolicy' if policy else None
        }
        
        # 添加原始策略数据（供高级用途）
        result['raw_policy'] = policy
        
        logger.debug(f"密码要求: {result}")
        return result
