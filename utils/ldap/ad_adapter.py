# -*- coding: utf-8 -*-
"""
Active Directory适配器实现
将AD特有的操作封装为统一的LDAP接口
"""

from datetime import datetime, timedelta, timezone
import ldap3
from ldap3 import BASE, Connection, NTLM, SIMPLE, MODIFY_REPLACE, MODIFY_DELETE, MODIFY_ADD
from ldap3.protocol.formatters.formatters import format_sid
from ldap3.utils.dn import parse_dn
import re
from typing import Tuple, List, Dict, Optional
from .adapter import ACCOUNT_NOT_LOCKED_MESSAGE, LDAPAdapter
from .channel_binding import channel_binding_enabled
from .errors import LDAPErrorCode
from .ldap_escape import LDAPEscape
from .error_messages import (
    get_ad_error_message,
    parse_ad_error_from_string,
    get_ldap_error_message,
    category_to_error_code
)
from utils.config import get_config
from utils.config.ldap_scope import _ad_domain
from utils.logger_factory import get_logger

logger = get_logger(__name__)


class ADAdapter(LDAPAdapter):
    """Active Directory适配器"""

    label = 'Active Directory'
    authentication_methods = ('simple', 'ntlm')
    requires_domain = True
    capabilities = frozenset({'query', 'lock_status', 'change', 'reset', 'unlock', 'directory_roles'})
    group_object_classes = ('group',)
    group_member_attributes = ('member',)
    group_name_attributes = ('cn', 'sAMAccountName')
    group_validation_attributes = ('groupType',)
    stable_id_attr = 'objectGUID'
    use_member_of = True
    computed_control_attr = 'msDS-User-Account-Control-Computed'
    expiry_attributes = ('msDS-UserPasswordExpiryTimeComputed',)
    search_controls = [('1.2.840.113556.1.4.1339', True, None)]
    
    def __init__(self, *, read_only=False, config=None):
        """初始化AD适配器"""
        super().__init__(read_only=read_only)
        
        config = get_config() if config is None else config
        self.ldap_type = 'ad'
        
        # 通用LDAP配置
        self.ldap_host = config.get('ldap.host')
        self.use_ssl = config.get('ldap.use_ssl', True)
        self.port = config.get('ldap.port', 636)
        self.base_dn = config.get('ldap.base_dn', '')
        self.connection_timeout = config.get('ldap.connection_timeout', 10)
        self.response_timeout = config.get('ldap.response_timeout', 30)
        
        # AD专用配置
        _domain = config.get('ldap.domain')
        # 如果domain是域名格式(company.com),只提取DOMAIN部分
        self.domain = _domain.split('.')[0] if _domain else None
        
        # 服务账号凭据
        self.login_user = config.get('ldap.login_user')
        self.login_password = config.get('ldap.login_password')
        self.service_account_base_dn = config.get('ldap.security.service_account_base_dn', '')
        
        self.authentication = self._load_authentication(config)
        try:
            if channel_binding_enabled(config, authentication=self.authentication):
                self._channel_binding = ldap3.TLS_CHANNEL_BINDING
        except ValueError as error:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, str(error)) from None
        
        # AD属性映射 (支持配置化)
        attr_config = config.get('ldap.ad.attributes', {})
        self.password_attr = attr_config.get('password', 'unicodePwd')
        self.username_attr = attr_config.get('username', 'sAMAccountName')
        self.lockout_attr = attr_config.get('lockout_time', 'lockoutTime')
        self.account_control_attr = attr_config.get('account_control', 'userAccountControl')
        self.member_of_attr = attr_config.get('member_of', 'memberOf')
        self.object_class = attr_config.get('object_class', 'user')
        self.state_attributes = (
            self.account_control_attr, self.lockout_attr, self.computed_control_attr,
            'accountExpires', 'adminCount', 'objectSid',
        )
        if self.authentication == NTLM and self.username_attr.casefold() != 'samaccountname':
            self.state_attributes += ('sAMAccountName',)
        
        # 搜索过滤器 (支持配置化)
        _search_filter = config.get('ldap.search_filter', '')
        self.search_filter = _search_filter if _search_filter else \
            f'(&(objectclass={self.object_class})({self.username_attr}={{}}))'
        self.search_attributes = config.get(
            'ldap.search_attributes',
            [self.username_attr, 'mail', self.account_control_attr]
        )
        
        # 用户 DN 模板用于校验查询结果。
        self.user_dn_template = config.get('ldap.user_dn_template', '')
        
        # 账号状态配置（从ad配置段读取）
        account_status = config.get('ldap.ad.account_status', {})
        self.enabled_codes = account_status.get('enabled', [512])
        self.disabled_codes = account_status.get('disabled', [514, 66050, 66082])
        self.locked_codes = account_status.get('locked', [8388608])
        self.password_expired_codes = account_status.get('password_expired', [8388608])
        self._load_target_protection(config)
        
        # 加载TLS配置
        self.tls_config = self._load_tls_config(config)
        self._load_read_hosts(config)

    def connect(self) -> Tuple[bool, str]:
        return self._connect(Connection)

    def authenticate(self, username: str, password: str) -> Tuple[bool, str]:
        self._require_primary()
        entry, identity, _ = self._target(username)
        with self._user_connection(Connection, self._bind_identity(entry, identity), password):
            return True, "认证成功"

    def _bind_identity(self, entry, identity):
        if self.authentication != NTLM or self.username_attr.casefold() == 'samaccountname':
            return identity
        account = self._text(self._one_value(entry, 'sAMAccountName', required=True))
        return {**identity, 'username': account}

    def _user_bind_error(self, error, username):
        diagnostic = error.message if isinstance(error.message, str) else ''
        info = parse_ad_error_from_string(diagnostic, lang='zh')
        if info:
            return self._error(category_to_error_code(info['category']), info['message'])
        return super()._user_bind_error(error, username)

    @staticmethod
    def _password_value(password):
        return f'"{password}"'.encode('utf-16-le')

    @staticmethod
    def _guid_dn(identity):
        return f"<GUID={identity['stable_id']}>"

    def _write_rejected(self, code, diagnostic, message):
        info = parse_ad_error_from_string(diagnostic or '', lang='zh')
        if info is None and isinstance(code, int):
            info = get_ldap_error_message(code, lang='zh')
        if info:
            return self._error(category_to_error_code(info['category']), info['message'])
        return super()._write_rejected(code, diagnostic, message)

    def reset_password(self, username: str, new_password: str,
                       old_password: str = None) -> Tuple[bool, str]:
        if old_password is not None:
            return self.change_password(username, old_password, new_password)
        password = self._password_value(new_password)
        _, identity, _ = self._write_target(username)
        return self._write(
            self.conn, self.conn.modify, message="密码重置成功",
            dn=self._guid_dn(identity),
            changes={self.password_attr: [(MODIFY_REPLACE, [password])]},
        )

    def change_password(self, username: str, old_password: str,
                        new_password: str) -> Tuple[bool, str]:
        entry, identity, status = self._write_target(username)
        if status['locked']:
            raise self._error(LDAPErrorCode.ACCOUNT_LOCKED)
        old_value = self._password_value(old_password)
        new_value = self._password_value(new_password)
        with self._user_connection(Connection, self._bind_identity(entry, identity), old_password) as user:
            _, identity, status = self._write_target(username)
            if status['locked']:
                raise self._error(LDAPErrorCode.ACCOUNT_LOCKED)
            return self._write(
                user, user.modify, message="密码修改成功",
                dn=self._guid_dn(identity),
                changes={self.password_attr: [(MODIFY_DELETE, [old_value]), (MODIFY_ADD, [new_value])]},
            )

    def unlock_account(self, username: str) -> Tuple[bool, str]:
        _, identity, status = self._write_target(username)
        if not status['locked']:
            return True, ACCOUNT_NOT_LOCKED_MESSAGE
        return self._write(
            self.conn, self.conn.modify, message="账号解锁成功",
            dn=self._guid_dn(identity), changes={self.lockout_attr: [(MODIFY_REPLACE, [0])]},
        )

    @staticmethod
    def _filetime(value):
        return datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=value // 10)

    def _account_state(self, entry):
        control = self._integer(entry, self.account_control_attr, required=True)
        computed = self._integer(entry, self.computed_control_attr)
        lockout = self._integer(entry, self.lockout_attr)
        expires = self._integer(entry, 'accountExpires')
        if any(value is not None and value < 0 for value in (control, computed, lockout, expires)):
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "AD 账号状态属性无效")
        if computed is None and lockout != 0:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "无法确认 AD 账号的锁定状态")
        try:
            expired = expires not in (None, 0, 2**63 - 1) and self._filetime(expires) <= datetime.now(timezone.utc)
        except OverflowError as error:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "AD 账号有效期无效") from error
        return {
            'exists': True,
            'locked': bool((computed or 0) & 0x10),
            'disabled': bool(control & 0x2) or control in self.disabled_codes,
            'expired': expired,
            'password_expired': bool((computed or control) & 0x800000) or control in self.password_expired_codes,
            'details': {'userAccountControl': control, 'lockoutTime': lockout},
        }

    def _protected_target(self, entry, identity):
        control = self._integer(entry, self.account_control_attr, required=True)
        if control & 0x3800 or self._integer(entry, 'adminCount') == 1:
            return True
        if identity['username'].casefold() in {'administrator', 'krbtgt'}:
            return True
        sid = self._object_sid(entry)
        if sid is not None and sid.rsplit('-', 1)[-1] in {'500', '502'}:
            return True
        return super()._protected_target(entry, identity)

    def _object_sid(self, entry, *, required=False):
        raw = self._one_value(entry, 'objectSid', raw=True, required=required)
        if raw is None:
            return None
        if isinstance(raw, bytes) and raw[:1] == b'\x01':
            if len(raw) < 12 or raw[1] > 15 or len(raw) != 8 + 4 * raw[1]:
                raise self._error(LDAPErrorCode.SEARCH_FAILED, "AD 账号安全标识无效")
        try:
            sid = self._text(format_sid(raw))
        except (TypeError, ValueError) as error:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "AD 账号安全标识无效") from error
        if not re.fullmatch(r'S-1-(?:[0-9]+|0x[0-9a-f]{9,12})(?:-[0-9]+){1,15}', sid, re.IGNORECASE):
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "AD 账号安全标识无效")
        return sid

    def _service_entry(self, attributes):
        attributes = list(dict.fromkeys([*attributes, 'adminCount']))
        if not self.login_user:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "未配置 LDAP 服务账号")
        if self.authentication == SIMPLE and '=' in self.login_user:
            entry = super()._service_entry(attributes)
        else:
            entry = self._find_ad_service_account(attributes)
        if self._integer(entry, 'adminCount') == 1:
            raise self._error(LDAPErrorCode.INSUFFICIENT_PERMISSION, "AD 服务账号受管理权限保护")
        return entry

    def _find_ad_service_account(self, attributes):
        principal = self.login_user.rsplit('\\', 1)[-1]
        attr = 'userPrincipalName' if '@' in principal else 'sAMAccountName'
        value = LDAPEscape.escape_filter_value(principal)
        try:
            scope = self.service_account_base_dn or self._domain_root_dn()
            scope_key = self._dn_key(scope)
        except ValueError as error:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "AD 服务账号搜索范围无效") from error
        entries = self._search_entries(
            scope, f'(&(objectClass=user)({attr}={value}))', [attr], size_limit=2,
        )
        if len(entries) != 1:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "AD 服务账号必须唯一可见")
        entry = entries[0]
        try:
            name = self._text(self._one_value(entry, attr, required=True))
            dn = self._dn_key(entry.entry_dn)
        except ValueError as error:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "AD 服务账号对象格式无效") from error
        if name.casefold() != principal.casefold() or dn[-len(scope_key):] != scope_key:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "AD 服务账号与绑定身份不匹配")

        principal_attr = 'msDS-PrincipalName'
        bound = self._search_entries('', '(objectClass=*)', [principal_attr], scope=BASE, size_limit=1)
        accounts = self._search_entries(
            entry.entry_dn, f'({attr}={value})', [principal_attr, 'objectSid', *attributes],
            scope=BASE, size_limit=1,
        )
        if len(bound) != 1 or len(accounts) != 1:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "无法复核 AD 服务账号的绑定身份")
        bound_name = self._text(self._one_value(bound[0], principal_attr, required=True))
        if bound_name.upper().startswith('S-1-'):
            directory_name = self._object_sid(accounts[0], required=True)
        else:
            directory_name = self._text(self._one_value(accounts[0], principal_attr, required=True))
        if not bound_name or bound_name.casefold() != directory_name.casefold():
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "AD 服务账号与绑定身份不匹配")
        return accounts[0]

    def _domain_root_dn(self):
        components = []
        for attr, value, separator in reversed(parse_dn(self.base_dn, strip=True)):
            if attr.casefold() != 'dc' or separator == '+':
                break
            components.append(f'{attr}={value}')
        return ','.join(reversed(components))

    def group_search_base(self):
        return self._domain_root_dn()

    def group_dn_allowed(self, dn, base):
        return _ad_domain(dn) == _ad_domain(base)

    def group_identifier_filter_value(self, stable_id):
        return ''.join(f'\\{byte:02x}' for byte in stable_id.bytes_le)

    def group_entry_allowed(self, entry):
        group_type = self._integer(entry, 'groupType', required=True)
        return -(1 << 31) <= group_type < (1 << 32) and bool(group_type & (1 << 31))

    def _password_expiry(self, entry, status):
        expires = self._integer(entry, self.expiry_attributes[0])
        result = {'password_expiry_known': expires is not None, 'password_expires_at': None}
        if expires == 0:
            result['password_expired'] = True
        elif expires not in (None, 2**63 - 1):
            try:
                if expires < 0:
                    raise ValueError
                result['password_expires_at'] = self._filetime(expires)
            except (OverflowError, ValueError) as error:
                raise self._error(LDAPErrorCode.SEARCH_FAILED, "AD 密码有效期无效") from error
        return result

    def extract_group_name(self, group_dn: str) -> str:
        """从组DN中提取组名"""
        # AD格式: CN=Domain Admins,CN=Users,DC=company,DC=com
        # 提取第一个CN的值
        match = re.match(r'^CN=([^,]+)', group_dn, re.IGNORECASE)
        if match:
            return match.group(1)
        return group_dn
    
    # ========== 密码策略诊断 ==========
    
    def get_domain_password_policy(self) -> Dict:
        """读取 AD 域根的密码策略属性。"""
        attributes = [
            'minPwdAge', 'pwdHistoryLength', 'minPwdLength', 'pwdProperties',
            'maxPwdAge', 'lockoutThreshold', 'lockoutDuration',
        ]
        entries = self._search_entries(self._domain_root_dn(), '(objectClass=domain)', attributes, scope=BASE)
        if len(entries) != 1:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "无法读取 AD 域密码策略")
        values = {attr: self._integer(entries[0], attr) for attr in attributes}
        return {attr: value for attr, value in values.items() if value is not None}

    def get_user_password_attrs(self, username: str) -> Dict:
        """读取密码诊断所需的用户属性。"""
        attributes = ['pwdLastSet', 'badPwdCount', 'lockoutTime', 'userAccountControl']
        entry = self._read_user_entry(username, attributes)
        return {attr: self._integer(entry, attr) or 0 for attr in attributes}

    def diagnose_password_error(self, username: str, new_password: str) -> str:
        """
        诊断密码错误的具体原因
        
        当密码修改失败（特别是0000052D错误）时，调用此方法分析具体原因。
        
        Args:
            username: 用户名
            new_password: 新密码（用于本地检查）
        
        Returns:
            精确的错误消息字符串
        """
        try:
            from .password_diagnostics import PasswordDiagnostics
            
            # 获取域密码策略
            policy = self.get_domain_password_policy()
            if not policy:
                logger.warning("无法获取域密码策略，使用通用错误消息")
                return "新密码不符合域密码策略要求，请检查密码是否符合复杂度、长度和历史记录要求。"
            
            # 获取用户密码属性
            user_attrs = self.get_user_password_attrs(username)
            if not user_attrs:
                logger.warning("无法读取 AD 用户密码诊断属性")
                return "新密码不符合域密码策略要求，请检查密码是否符合复杂度、长度和历史记录要求。"
            
            # 执行诊断
            title, detail = PasswordDiagnostics.diagnose_52d_error(
                user_attrs, policy, new_password
            )
            
            # 格式化返回消息
            return PasswordDiagnostics.format_diagnosis_result(title, detail)
            
        except Exception as error:
            logger.warning("AD 密码诊断异常，类型 %s", type(error).__name__)
            # 诊断失败时返回通用消息
            return "新密码不符合域密码策略要求，请检查密码是否符合复杂度、长度和历史记录要求。"
