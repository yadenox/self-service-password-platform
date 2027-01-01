# -*- coding: utf-8 -*-
"""
LDAP适配器抽象基类
定义所有LDAP操作的统一接口
"""

from abc import ABC, abstractmethod
from contextlib import contextmanager
from pathlib import Path
import re
import ssl
from typing import Tuple, List, Dict, Optional
from uuid import UUID

from ldap3 import ALL, BASE, DEREF_NEVER, NONE, NTLM, SIMPLE, SUBTREE, Server, Tls
from ldap3.core.exceptions import (
    LDAPException as Ldap3Exception, LDAPInvalidCredentialsResult, LDAPOperationResult, LDAPSocketOpenError,
)
from ldap3.core.results import RESULT_SUCCESS
from ldap3.utils.dn import escape_rdn

from .errors import LDAPErrorCode, LDAPException
from .ldap_escape import LDAPEscape
from utils.config.config_manager import ConfigurationError
from utils.config.django_runtime import ldap_authentication_method, validate_read_hosts
from utils.config.ldap_scope import dn_key, read_ldap_scope
from utils.logger_factory import get_logger

logger = get_logger(__name__)
ACCOUNT_NOT_LOCKED_MESSAGE = "账号当前未锁定"
_GUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
_FEDERATED_ID = re.compile(rf'{_GUID}:{_GUID}')
_NAMESPACED_FEDERATED_ID = re.compile(r'(?P<namespace>[a-z][a-z0-9_]{0,31}):[A-Za-z0-9_-]+:[A-Za-z0-9_-]+')


class _InitialNetworkFailure(Exception):
    pass


class _AccountLookupError(LDAPException):
    def __init__(self, reason, ldap_type):
        self.reason = reason
        if reason == 'ambiguous':
            super().__init__(LDAPErrorCode.SEARCH_FAILED, '目录账号不唯一', ldap_type)
        else:
            super().__init__(LDAPErrorCode.ACCOUNT_NOT_FOUND, ldap_type=ldap_type)


def _within(dn, base):
    return dn[-len(base):] == base


class LDAPAdapter(ABC):
    """LDAP操作抽象基类"""

    label = ''
    authentication_methods = ('simple',)
    requires_domain = False
    capabilities = frozenset()
    group_object_classes = ()
    group_member_attributes = ()
    group_name_attributes = ('cn',)
    group_validation_attributes = ()
    search_controls = None
    read_server_info = True
    _channel_binding = None
    
    def __init__(self, *, read_only=False):
        """初始化适配器"""
        self.conn = None
        self.server = None
        self.ldap_type = 'unknown'
        self._identity = None
        self._read_only = read_only
        self._read_hosts = ()
        self._endpoint_index = None
        self._connection_attempted = False

    def _error(self, code, message=None):
        return LDAPException(code, message, self.ldap_type)

    @classmethod
    def supports(cls, operation, config):
        return operation in cls.capabilities

    @classmethod
    def validate_configuration(cls, config):
        """Validate optional adapter-specific settings without connecting."""

    def group_search_base(self):
        return getattr(self, 'groups_base_dn', '')

    def group_dn_allowed(self, dn, base):
        return True

    def group_identifier_filter_value(self, stable_id):
        return str(stable_id)

    def group_entry_allowed(self, entry):
        return True

    def _load_authentication(self, config):
        try:
            method = ldap_authentication_method(config, ldap_type=self.ldap_type)
        except ConfigurationError as error:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, str(error)) from None
        return {'ntlm': NTLM, 'simple': SIMPLE}[method]

    def _load_tls_config(self, config):
        prefix = f'ldap.{self.ldap_type}.tls'
        mode = config.get(f'{prefix}.validate', 'required').lower()
        modes = {'required': ssl.CERT_REQUIRED, 'optional': ssl.CERT_OPTIONAL, 'none': ssl.CERT_NONE}
        if mode not in modes:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "LDAP 证书校验模式无效")
        tls = {'validate': modes[mode]}
        if mode != 'required':
            logger.warning("LDAP 证书校验模式为 %s", mode)

        for option in ('ca_certs_file', 'ca_certs_path', 'local_certificate_file', 'local_private_key_file'):
            value = config.get(f'{prefix}.{option}', '').strip()
            if not value:
                continue
            path = Path(value)
            if not path.is_absolute() and not re.match(r'^[a-zA-Z]:', value):
                path = Path(__file__).parent.parent.parent / path
            exists = path.is_dir() if option == 'ca_certs_path' else path.is_file()
            if not exists:
                raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, f"LDAP TLS 配置项 {option} 无法访问")
            tls[option] = str(path)

        if 'local_private_key_file' in tls:
            password = config.get(f'{prefix}.local_private_key_password', '').strip()
            if password:
                tls['local_private_key_password'] = password
        version = config.get(f'{prefix}.version', '').strip().upper()
        if version:
            versions = {
                'TLSV1': ssl.PROTOCOL_TLSv1, 'TLSV1.1': ssl.PROTOCOL_TLSv1_1,
                'TLSV1.2': ssl.PROTOCOL_TLSv1_2,
            }
            if version not in versions:
                raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "不支持指定的 LDAP TLS 版本")
            tls['version'] = versions[version]
        if not config.get(f'{prefix}.validate_hostname', True):
            tls['valid_names'] = ['*']
            logger.warning("LDAP 主机名校验已关闭")
        ciphers = config.get(f'{prefix}.ciphers', '').strip()
        if ciphers:
            tls['ciphers'] = ciphers
        return tls

    def _load_read_hosts(self, config):
        try:
            hosts = validate_read_hosts(config, ldap_type=self.ldap_type)
        except ConfigurationError as error:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, error.detail) from error
        if not hosts:
            return

        # 以 LDAP 客户端实际选用的协议、端口及校验参数为准。
        try:
            primary = Server(self.ldap_host, use_ssl=True, port=self.port)
        except (ValueError, TypeError, AttributeError, Ldap3Exception) as error:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "LDAP 主目录地址无效") from error
        if (not primary.ssl or primary.port != self.port or self.tls_config.get('validate') != ssl.CERT_REQUIRED
                or self.tls_config.get('valid_names')):
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "LDAP 只读故障切换需要验证证书和主机名的 LDAPS")
        self._read_hosts = tuple(hosts)

    def connection_info(self):
        """返回当前实例最后一次成功连接的目录角色。"""
        index = self._endpoint_index
        return {
            'role': None if index is None else ('primary' if index == 0 else 'replica'),
            'replica_index': index or None,
            'read_only': self._read_only,
        }

    def _require_primary(self):
        if self._read_only or self._endpoint_index not in (None, 0):
            raise self._error(LDAPErrorCode.OPERATION_NOT_SUPPORTED, "该操作需要主目录连接")

    def probe_base(self):
        """在只读连接上检查服务账号能否读取本目录的查询基准。"""
        if not self._read_only:
            raise self._error(LDAPErrorCode.OPERATION_NOT_SUPPORTED, "目录探测需要只读适配器")
        try:
            base_dn = self._dn_key(self.base_dn)
        except ValueError as error:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "LDAP 查询基准无效") from error
        entries = self._search_entries(self.base_dn, '(objectClass=*)', [], scope=BASE, size_limit=1)
        return len(entries) == 1 and self._dn_key(entries[0].entry_dn) == base_dn

    def _load_target_protection(self, config):
        self.protected_users = self._protection_list(config, 'protected_users')
        self.protected_groups = self._protection_list(config, 'protected_groups')
        try:
            self._protected_group_dns = {self._dn_key(group) for group in self.protected_groups}
        except ValueError as error:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "受保护组必须使用完整 DN") from error
        try:
            self._account_scope = read_ldap_scope(config)
            roots = [(root, self._dn_key(root)) for root in self._account_scope.allowed_ous]
            self._account_search_bases = tuple(
                (root, key) for root, key in roots
                if not any(len(other) < len(key) and _within(key, other) for _, other in roots)
            )
            self._excluded_account_ous = tuple(map(self._dn_key, self._account_scope.excluded_ous))
            self._allowed_account_groups = frozenset(map(self._dn_key, self._account_scope.allowed_groups))
            self._scope_membership_attributes = (
                (self.member_of_attr,) if self._allowed_account_groups and self.use_member_of else ()
            )
        except ConfigurationError as error:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, str(error)) from None
        except ValueError:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, 'LDAP 用户搜索范围无效') from None

    def _protection_list(self, config, key):
        values = config.get(f'ldap.security.{key}', [])
        if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, f"LDAP 配置 {key} 必须为非空字符串的列表")
        return [value.strip() for value in values]

    _dn_key = staticmethod(dn_key)

    @staticmethod
    def _values(entry, attribute, *, raw=False):
        attrs = entry.entry_raw_attributes if raw else entry.entry_attributes_as_dict
        return next((values for name, values in attrs.items() if name.casefold() == attribute.casefold()), [])

    def _one_value(self, entry, attribute, *, raw=False, required=False):
        values = self._values(entry, attribute, raw=raw)
        if len(values) == 1 and values[0] is not None:
            return values[0]
        if not values and not required:
            return None
        raise self._error(LDAPErrorCode.SEARCH_FAILED, f"无法确认目录属性 {attribute}")

    @staticmethod
    def _text(value):
        return value.decode('utf-8') if isinstance(value, bytes) else str(value)

    def _integer(self, entry, attribute, *, required=False):
        value = self._one_value(entry, attribute, raw=True, required=required)
        if value is None:
            return None
        try:
            return int(value)
        except (ValueError, TypeError) as error:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, f"无法解析目录属性 {attribute}") from error

    def _search_entries(self, base_dn, search_filter, attributes, *, scope=SUBTREE, size_limit=0):
        if not self.is_connected():
            self.connect()
        try:
            # LDAP 搜索成功且零匹配时，ldap3 的布尔返回值也可能为 False。
            self.conn.search(
                base_dn, search_filter, search_scope=scope, dereference_aliases=DEREF_NEVER,
                attributes=attributes or ['1.1'], size_limit=size_limit,
                controls=self.search_controls if base_dn else None,
            )
            if self.conn.result.get('result') != RESULT_SUCCESS:
                raise self._error(LDAPErrorCode.SEARCH_FAILED, "目录查询未完成")
            if any(item.get('type') == 'searchResRef' for item in (self.conn.response or [])):
                raise self._error(LDAPErrorCode.SEARCH_FAILED, "目录查询包含未检查的转介")
            return self.conn.entries
        except LDAPException:
            raise
        except Exception as error:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "目录查询失败") from error

    def _user_search_filter(self, escaped_value):
        configured_filter = re.sub(
            r'\{(?:username|0)?\}', lambda _: escaped_value, self.search_filter,
        )
        return f'(&({self.username_attr}={escaped_value}){configured_filter})'

    def _unique_account_entry(self, username, attributes, bases):
        if not isinstance(username, str) or not username.strip() or len(username) > 256:
            raise self._error(LDAPErrorCode.INVALID_PARAMETER, "用户名格式不正确")
        if not bases:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "LDAP 用户搜索范围为空")
        search_filter = self._user_search_filter(LDAPEscape.escape_filter_value(username))
        attrs = list(dict.fromkeys([self.username_attr, *attributes]))
        match = None
        for base, base_key in bases:
            entries = self._search_entries(base, search_filter, attrs, size_limit=2)
            if not entries:
                continue
            if len(entries) != 1 or match is not None:
                raise _AccountLookupError('ambiguous', self.ldap_type)
            entry = entries[0]
            name, actual_dn = self._checked_account_entry(entry, username, base_key)
            match = entry, name, actual_dn
        if match is None:
            raise _AccountLookupError('not_found', self.ldap_type)
        entry, name, actual_dn = match
        try:
            if self.user_dn_template and self._dn_key(
                self.user_dn_template.replace('{username}', escape_rdn(name)),
            ) != actual_dn:
                raise _AccountLookupError('outside_ou', self.ldap_type)
        except (ValueError, TypeError) as error:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, '无法确认目录账号的 DN 模板') from error
        return entry, actual_dn

    def _checked_account_entry(self, entry, username, base):
        try:
            name = self._text(self._one_value(entry, self.username_attr, required=True))
            actual_dn = self._dn_key(entry.entry_dn)
        except (ValueError, TypeError) as error:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, '无法确认目录账号的用户名或 DN') from error
        if name.casefold() != username.casefold() or not _within(actual_dn, base):
            raise self._error(LDAPErrorCode.SEARCH_FAILED, '目录查询对象与请求不匹配')
        return name, actual_dn

    def _account_group_allowed(self, entry):
        if not self._allowed_account_groups:
            return True
        try:
            if self.use_member_of:
                groups = {self._dn_key(group) for group in self._groups_for_entry(entry)}
                return bool(self._allowed_account_groups & groups)

            # With no memberOf overlay, check only the configured group entries.
            # A memberUid can name multiple objects and cannot prove DN membership.
            member = LDAPEscape.escape_filter_value(entry.entry_dn)
            direct = f'(|(member={member})(uniqueMember={member}))'
            for group in self._account_scope.allowed_groups:
                entries = self._search_entries(group, direct, [], scope=BASE, size_limit=1)
                if entries:
                    if len(entries) != 1 or self._dn_key(entries[0].entry_dn) != self._dn_key(group):
                        raise self._error(LDAPErrorCode.SEARCH_FAILED, '无法确认目录组的直接成员')
                    return True
        except (ValueError, TypeError) as error:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, '无法确认目录组的直接成员') from error
        return False

    def _find_user(self, username, attributes=()):
        entry, dn = self._unique_account_entry(
            username, [*attributes, *self._scope_membership_attributes], self._account_search_bases,
        )
        if self._account_ou(dn) == 'excluded':
            raise _AccountLookupError('excluded_ou', self.ldap_type)
        if not self._account_group_allowed(entry):
            raise _AccountLookupError('group_required', self.ldap_type)
        return entry

    def _account_ou(self, dn):
        if any(_within(dn, excluded) for excluded in self._excluded_account_ous):
            return 'excluded'
        if not any(_within(dn, base) for _, base in self._account_search_bases):
            return 'outside'
        if self._account_scope.allowed_ous == (self._account_scope.base_dn,) and not self._excluded_account_ous:
            return 'unrestricted'
        return 'allowed'

    def _stable_id(self, entry):
        value = self._one_value(entry, self.stable_id_attr, raw=True, required=True)
        try:
            if self.ldap_type == 'ad' and isinstance(value, bytes) and len(value) == 16:
                return str(UUID(bytes_le=value))
            return str(UUID(self._text(value)))
        except (ValueError, TypeError) as error:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "无法确认目录账号的稳定标识") from error

    def _entry_identity(self, entry):
        return {
            'username': self._text(self._one_value(entry, self.username_attr, required=True)),
            'dn': entry.entry_dn,
            'stable_id': self._stable_id(entry),
        }

    def _account_attributes(self):
        return [
            self.stable_id_attr, *self.state_attributes,
            *([self.member_of_attr] if self._protected_group_dns and self.use_member_of else []),
        ]

    def _protected_target(self, entry, identity):
        protected = [*self.protected_users, self.login_user]
        for account in filter(None, protected):
            if '=' in account:
                try:
                    if self._dn_key(account) == self._dn_key(identity['dn']):
                        return True
                except ValueError as error:
                    raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "受保护账号的 DN 格式无效") from error
            else:
                names = {account.casefold(), account.rsplit('\\', 1)[-1].split('@', 1)[0].casefold()}
                if identity['username'].casefold() in names:
                    return True
        if self._protected_group_dns:
            try:
                groups = self._groups_for_entry(entry)
                return any(self._dn_key(group) in self._protected_group_dns for group in groups)
            except ValueError as error:
                raise self._error(LDAPErrorCode.SEARCH_FAILED, "无法确认账号的组成员关系") from error
        return False

    def _target(self, username, attributes=(), *, allow_ineligible=False):
        entry = self._find_user(username, [*self._account_attributes(), *attributes])
        identity = self._entry_identity(entry)
        if self._identity is not None:
            expected = self._identity
            if (identity['username'].casefold() != expected['username'].casefold()
                    or identity['stable_id'] != expected['stable_id']
                    or self._dn_key(identity['dn']) != self._dn_key(expected['dn'])):
                raise self._error(LDAPErrorCode.SEARCH_FAILED, "目录对象已变化，请重新验证账号")
        status = self._account_state(entry)
        if not allow_ineligible or self._identity is not None:
            if status['disabled']:
                raise self._error(LDAPErrorCode.ACCOUNT_DISABLED)
            if status['expired']:
                raise self._error(LDAPErrorCode.ACCOUNT_EXPIRED)
            if self._protected_target(entry, identity):
                raise self._error(LDAPErrorCode.INSUFFICIENT_PERMISSION, "该账号受保护")
        return entry, identity, status

    def diagnose_scope(self, username):
        """Describe directory eligibility using only fixed labels and status flags."""
        if not self._read_only:
            raise self._error(LDAPErrorCode.OPERATION_NOT_SUPPORTED, '目录范围诊断需要只读适配器')
        report = dict(eligible=False, reason='directory_error', match='unknown', ou='unknown',
                      group='unknown', disabled=None, expired=None, locked=None, protected=None)
        try:
            root = self._account_scope.base_dn
            root_search = ((root, self._dn_key(root)),) if root else ()
            attributes = [*self._account_attributes(), *self._scope_membership_attributes]
            try:
                entry, dn = self._unique_account_entry(username, attributes, self._account_search_bases)
            except _AccountLookupError as error:
                if error.reason != 'not_found' or self._account_search_bases == root_search:
                    raise
                # The diagnostic can identify an out-of-scope match within this realm.
                # Only the boolean outcome leaves the adapter.
                _, dn = self._unique_account_entry(username, (), root_search)
                ou = self._account_ou(dn)
                if ou in ('excluded', 'outside'):
                    report.update(match='unique', ou=ou, reason=f'{ou}_ou')
                return report
            ou = self._account_ou(dn)
            report.update(match='unique', ou=ou)
            if ou == 'excluded':
                report['reason'] = 'excluded_ou'
                return report
            if not self._account_group_allowed(entry):
                report.update(group='required', reason='group_required')
                return report
            report['group'] = 'allowed' if self._allowed_account_groups else 'unrestricted'
            identity = self._entry_identity(entry)
            status = self._account_state(entry)
            report.update({key: status[key] for key in ('disabled', 'expired', 'locked')})
            report['protected'] = self._protected_target(entry, identity)
            reason = next((key for key in ('disabled', 'expired', 'protected', 'locked') if report[key]), 'eligible')
            report.update(eligible=reason == 'eligible', reason=reason)
        except _AccountLookupError as error:
            match = {'not_found': 'none', 'ambiguous': 'ambiguous', 'outside_ou': 'unique'}[error.reason]
            report.update(match=match, reason=error.reason)
            if error.reason == 'outside_ou':
                report['ou'] = 'outside'
        except (LDAPException, ValueError, TypeError):
            pass
        return report

    def resolve_identity(self, username: str, *, mail: str = None) -> Dict:
        """定位可操作的目录账号，并保留其稳定标识用于本实例的后续请求。"""
        entry, identity, _ = self._target(username, ['mail'] if mail is not None else [])
        if mail is not None:
            addresses = {self._text(value).casefold() for value in self._values(entry, 'mail')}
            if not isinstance(mail, str) or not mail or mail.casefold() not in addresses:
                raise self._error(LDAPErrorCode.ACCOUNT_NOT_FOUND, "目录账号与邮箱不匹配")
        self._identity = identity
        return identity.copy()

    def resolve_federated_identity(self, attribute: str, external_id: str, *, namespace: str | None = None) -> Dict:
        """Bind a directory account through one verified external identifier."""
        self._require_primary()
        if not isinstance(attribute, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9-]{0,63}', attribute):
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, '联合身份的目录属性名无效')
        if not isinstance(external_id, str) or len(external_id) > 256:
            raise self._error(LDAPErrorCode.INVALID_PARAMETER, '联合身份标识格式无效')
        if namespace is None:
            valid = _FEDERATED_ID.fullmatch(external_id) is not None
        else:
            match = _NAMESPACED_FEDERATED_ID.fullmatch(external_id)
            valid = match is not None and namespace != 'entra' and match['namespace'] == namespace
        if not valid:
            raise self._error(LDAPErrorCode.INVALID_PARAMETER, '联合身份标识格式无效')
        try:
            base = self._dn_key(self.base_dn)
        except ValueError:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, '联合身份需要有效的目录搜索范围') from None

        # Check uniqueness across the realm, including excluded employee OUs.
        escaped_id = LDAPEscape.escape_filter_value(external_id)
        attributes = list(dict.fromkeys([self.username_attr, self.stable_id_attr, attribute]))
        entries = self._search_entries(self.base_dn, f'({attribute}={escaped_id})', attributes, size_limit=2)
        if not entries:
            raise self._error(LDAPErrorCode.ACCOUNT_NOT_FOUND)
        if len(entries) != 1:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, '联合身份对应多个目录对象')

        entry = entries[0]
        try:
            candidate = self._entry_identity(entry)
            candidate_dn = self._dn_key(candidate['dn'])
        except (TypeError, ValueError):
            raise self._error(LDAPErrorCode.SEARCH_FAILED, '无法确认联合身份对应的目录对象') from None
        expected = external_id.encode('ascii')
        if (not _within(candidate_dn, base)
                or self._one_value(entry, attribute, raw=True, required=True) != expected):
            raise self._error(LDAPErrorCode.SEARCH_FAILED, '无法确认联合身份对应的目录对象')

        # Re-read the account using the existing scope, eligibility and binding checks.
        verified, identity, _ = self._target(candidate['username'], [attribute])
        if (identity['stable_id'] != candidate['stable_id'] or self._dn_key(identity['dn']) != candidate_dn
                or self._one_value(verified, attribute, raw=True, required=True) != expected):
            raise self._error(LDAPErrorCode.SEARCH_FAILED, '联合身份对应的目录对象已变化')
        self._identity = identity
        return identity.copy()

    def resolve_active_identity(self, username: str) -> Dict:
        """Bind a scoped primary-directory identity with a confirmed unlocked state."""
        self._require_primary()
        _, identity, status = self._target(username)
        if status['locked'] is True:
            raise self._error(LDAPErrorCode.ACCOUNT_LOCKED)
        if status['locked'] is not False:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, '无法确认目录账号的锁定状态')
        self._identity = identity
        return identity.copy()

    def _write_target(self, username):
        self._require_primary()
        entry, identity, status = self._target(username)
        self._identity = identity
        return entry, identity, status

    def _read_user_entry(self, username, attributes=()):
        return self._target(username, attributes)[0] if self._identity else self._find_user(username, attributes)

    def search_user(self, username: str, attributes: List[str] = None) -> Tuple[bool, Dict]:
        """读取请求的用户属性。已定位账号时，同时复核稳定标识。"""
        attributes = attributes or self.search_attributes
        entry = self._read_user_entry(username, attributes)
        return True, {attr: str(entry[attr]) for attr in attributes if self._values(entry, attr)}

    def get_unique_recovery_contact(self, username, attribute, canonicalize, *, phone=False):
        """Read a single contact from the bound identity and check uniqueness."""
        self._require_primary()
        if self._identity is None or not isinstance(attribute, str) or not re.fullmatch(
            r'[A-Za-z][A-Za-z0-9-]{0,63}', attribute,
        ):
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "无法确认预留联系方式")
        entry, identity, _ = self._target(username, [attribute])
        value = self._one_value(entry, attribute)
        if value is None:
            return None
        address, equivalents = canonicalize(self._text(value))
        if not address or not equivalents:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "无法确认预留联系方式")

        if phone:
            if not re.fullmatch(r'(?:[0-9]{11}|\+[1-9][0-9]{1,14})', address):
                raise self._error(LDAPErrorCode.SEARCH_FAILED, "无法确认预留联系方式")
            digits = address.removeprefix('+')
            if re.fullmatch(r'861[0-9]{10}', digits):
                # Catch numbers still recorded in mainland China national format.
                digits = digits[2:]
            # Directory string equality may retain spaces and separators. Require
            # the digit sequence to select only the bound entry even across formats.
            search_filter = f'({attribute}=*{"*".join(digits)}*)'
        else:
            filters = ''.join(
                f'({attribute}={LDAPEscape.escape_filter_value(equivalent)})'
                for equivalent in dict.fromkeys(equivalents)
            )
            search_filter = f'(|{filters})'
        matches = self._search_entries(self.base_dn, search_filter, [self.stable_id_attr], size_limit=2)
        if (len(matches) != 1 or self._stable_id(matches[0]) != identity['stable_id']
                or self._dn_key(matches[0].entry_dn) != self._dn_key(identity['dn'])):
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "无法确认预留联系方式")
        return address

    def get_user_dn(self, username: str) -> Tuple[bool, str]:
        return True, self._read_user_entry(username).entry_dn

    def get_user_groups(self, username: str) -> Tuple[bool, List[str]]:
        attributes = [self.member_of_attr] if self.use_member_of else []
        return True, self._groups_for_entry(self._read_user_entry(username, attributes))

    def get_service_account_groups(self) -> Tuple[bool, List[str]]:
        """读取已配置绑定身份的组。服务账号可以位于员工搜索范围之外。"""
        attributes = [self.username_attr]
        if self.use_member_of:
            attributes.append(self.member_of_attr)
        entry = self._service_entry(attributes)
        return True, self._groups_for_entry(entry)

    def _service_entry(self, attributes):
        try:
            expected = self._dn_key(self.login_user)
        except (ValueError, TypeError) as error:
            raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "LDAP 服务账号必须使用完整 DN") from error
        entries = self._search_entries(
            self.login_user, '(objectClass=*)', attributes, scope=BASE, size_limit=1,
        )
        if len(entries) != 1 or self._dn_key(entries[0].entry_dn) != expected:
            raise self._error(LDAPErrorCode.SEARCH_FAILED, "无法确认绑定服务账号的目录对象")
        return entries[0]

    def _groups_for_entry(self, entry):
        return [self._text(dn) for dn in self._values(entry, self.member_of_attr)]

    def is_account_locked(self, username: str) -> Tuple[bool, bool]:
        locked = self._target(username, allow_ineligible=True)[2]['locked']
        if locked is None:
            raise self._error(LDAPErrorCode.OPERATION_NOT_SUPPORTED, "未配置账号锁定状态检查")
        return True, locked

    def is_account_disabled(self, username: str) -> Tuple[bool, bool]:
        return True, self._target(username, allow_ineligible=True)[2]['disabled']

    def get_account_status(self, username: str, *, include_display_name=False, include_upn=False) -> Tuple[bool, Dict]:
        profile = {}
        if self._read_only and self._identity is not None:
            if include_display_name:
                profile['display_name'] = 'displayName'
            if include_upn and self.ldap_type == 'ad':
                profile['user_principal_name'] = 'userPrincipalName'

        try:
            entry, _, status = self._target(username, [*self.expiry_attributes, *profile.values()], allow_ineligible=True)
        except LDAPException as error:
            if not profile or error.code != LDAPErrorCode.SEARCH_FAILED:
                raise
            # Some servers reject a search that requests an unavailable optional attribute.
            entry, _, status = self._target(username, self.expiry_attributes, allow_ineligible=True)
            profile.clear()
        status.update(self._password_expiry(entry, status))
        for key, attribute in profile.items():
            values = self._values(entry, attribute, raw=True)
            if len(values) == 1 and isinstance(values[0], (str, bytes)):
                try:
                    status[key] = self._text(values[0])
                except UnicodeDecodeError:
                    continue
        return True, status

    @staticmethod
    def _close_connection(connection):
        if connection is None:
            return
        try:
            connection.unbind()
        except Exception:
            try:
                connection.strategy.close()
            except Exception:
                logger.warning("无法关闭 LDAP 连接")
        finally:
            # ldap3 可能在 TCP/TLS 初始化失败后留下尚未登记为打开的套接字。
            sock = getattr(connection, 'socket', None)
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    logger.warning("无法关闭 LDAP 套接字")

    @classmethod
    def _initial_network_failure(cls, error):
        # ldap3 2.9.1 在相同异常类型中包装 TCP、本地绑定及 TLS 错误，并可能聚合多地址的结果。
        if not isinstance(error, LDAPSocketOpenError):
            return False
        if len(error.args) == 2 and error.args[0] == 'unable to open socket':
            history = error.args[1]
            return bool(history) and all(cls._initial_network_failure(item[0]) for item in history)
        if len(error.args) != 1 or not isinstance(error.args[0], str):
            return False
        reason = error.args[0]
        return reason == 'invalid server address' or reason.startswith('socket connection error while opening: ')

    def _new_bind(self, connection_class, user, password, *, read_server_info=False):
        if not user or not password:
            raise self._error(LDAPErrorCode.INVALID_CREDENTIALS)
        if self.authentication == SIMPLE and isinstance(password, str):
            password = password.encode('utf-8')
        options = {}
        if self._channel_binding is not None:
            if not self.server.ssl:
                raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, 'LDAP TLS 通道绑定需要 LDAPS')
            options['channel_binding'] = self._channel_binding
        connection = connection_class(
            self.server, user=user, password=password, authentication=self.authentication,
            auto_referrals=False, check_names=False, raise_exceptions=True,
            receive_timeout=self.response_timeout, read_only=self._read_only,
            **options,
        )
        try:
            try:
                connection.open(read_server_info=False)
            except LDAPSocketOpenError as error:
                if self._initial_network_failure(error):
                    raise _InitialNetworkFailure from error
                raise
            if not connection.bind(read_server_info=read_server_info):
                raise self._error(LDAPErrorCode.BIND_FAILED)
        except BaseException:
            self._close_connection(connection)
            raise
        return connection

    def _connect(self, connection_class):
        if self.is_connected():
            return True, "LDAP 连接成功"
        self.disconnect()
        hosts = (self.ldap_host, *self._read_hosts)
        if self._endpoint_index is not None:
            candidates = (self._endpoint_index,)
        elif self._read_only and not self._connection_attempted:
            candidates = range(len(hosts))
        else:
            candidates = (0,)
        self._connection_attempted = True
        failure = None
        for index in candidates:
            try:
                self._connect_host(connection_class, hosts[index])
            except _InitialNetworkFailure as error:
                failure = error
                continue
            self._endpoint_index = index
            return True, "LDAP 连接成功"
        raise self._error(LDAPErrorCode.CONNECTION_FAILED, "LDAP 主机网络不可达") from failure

    def _connect_host(self, connection_class, host):
        try:
            tls = Tls(**self.tls_config) if self.use_ssl else None
            self.server = Server(
                host, use_ssl=self.use_ssl, port=self.port,
                connect_timeout=self.connection_timeout, tls=tls, get_info=ALL if self.read_server_info else NONE,
            )
            user = self.login_user
            if self.authentication == NTLM and user and '\\' not in user:
                if not self.domain:
                    raise self._error(LDAPErrorCode.CONFIGURATION_ERROR, "NTLM 缺少 LDAP 域名")
                user = f'{self.domain}\\{user}'
            self.conn = self._new_bind(
                connection_class, user, self.login_password, read_server_info=self.read_server_info,
            )
        except _InitialNetworkFailure:
            raise
        except LDAPInvalidCredentialsResult as error:
            raise self._error(LDAPErrorCode.BIND_FAILED, "LDAP 服务账号认证失败") from error
        except LDAPException:
            raise
        except Exception as error:
            raise self._error(LDAPErrorCode.CONNECTION_FAILED, "LDAP 连接失败") from error

    @contextmanager
    def _user_connection(self, connection_class, identity, password):
        self._require_primary()
        user = identity['dn']
        if self.authentication == NTLM:
            user = f"{self.domain}\\{identity['username']}"
        try:
            connection = self._new_bind(connection_class, user, password)
        except LDAPInvalidCredentialsResult as error:
            raise self._user_bind_error(error, identity['username']) from error
        except LDAPException:
            raise
        except Exception as error:
            raise self._error(LDAPErrorCode.CONNECTION_FAILED, "LDAP 用户连接失败") from error
        try:
            yield connection
        finally:
            self._close_connection(connection)

    def _user_bind_error(self, error, username):
        return self._error(LDAPErrorCode.INVALID_CREDENTIALS)

    def _write(self, connection, operation, *, message, **kwargs):
        self._require_primary()
        try:
            accepted = operation(**kwargs)
        except LDAPOperationResult as error:
            raise self._write_rejected(error.result, error.message, message) from error
        except Exception as error:
            raise self._error(LDAPErrorCode.WRITE_RESULT_UNKNOWN) from error
        result = connection.result or {}
        code = result.get('result')
        if accepted is True and code == RESULT_SUCCESS:
            return True, message
        if isinstance(code, int) and code != RESULT_SUCCESS:
            raise self._write_rejected(code, result.get('message', ''), message)
        raise self._error(LDAPErrorCode.WRITE_RESULT_UNKNOWN)

    def _write_rejected(self, code, diagnostic, message):
        return self._error(LDAPErrorCode.MODIFY_FAILED, "目录拒绝了写入请求")
    
    # ========== 连接管理 ==========
    
    @abstractmethod
    def connect(self) -> Tuple[bool, str]:
        """
        建立LDAP连接
        
        Returns:
            (是否成功, 消息)
            
        Raises:
            LDAPException: 连接失败时抛出
        """
        pass
    
    def disconnect(self):
        """断开LDAP连接"""
        connection, self.conn = self.conn, None
        self._close_connection(connection)
    
    # ========== 认证相关 ==========
    
    @abstractmethod
    def authenticate(self, username: str, password: str) -> Tuple[bool, str]:
        """
        验证用户凭据
        
        Args:
            username: 用户名
            password: 密码
            
        Returns:
            (是否成功, 消息)
            
        Raises:
            LDAPException: 认证失败时抛出,错误码表示失败原因
        """
        pass
    
    # ========== 密码管理 ==========
    
    @abstractmethod
    def reset_password(self, username: str, new_password: str, 
                      old_password: str = None) -> Tuple[bool, str]:
        """
        重置用户密码
        
        Args:
            username: 用户名
            new_password: 新密码
            old_password: 旧密码 (用户自己修改时需要)
            
        Returns:
            (是否成功, 消息)
            
        Raises:
            LDAPException: 重置失败时抛出
        """
        pass
    
    @abstractmethod
    def change_password(self, username: str, old_password: str, 
                       new_password: str) -> Tuple[bool, str]:
        """
        用户修改自己的密码 (需要提供旧密码)
        
        Args:
            username: 用户名
            old_password: 旧密码
            new_password: 新密码
            
        Returns:
            (是否成功, 消息)
            
        Raises:
            LDAPException: 修改失败时抛出
        """
        pass
    
    # ========== 账号管理 ==========
    
    @abstractmethod
    def unlock_account(self, username: str) -> Tuple[bool, str]:
        """
        解锁账号
        
        Args:
            username: 用户名
            
        Returns:
            (是否成功, 消息)
            
        Raises:
            LDAPException: 解锁失败时抛出
        """
        pass
    
    # ========== 用户信息查询 ==========
    
    # ========== 组成员管理 ==========
    
    @abstractmethod
    def extract_group_name(self, group_dn: str) -> str:
        """
        从组DN中提取组名
        
        Args:
            group_dn: 组的完整DN
            
        Returns:
            组名 (CN或cn属性的值)
            
        Examples:
            'CN=Domain Admins,CN=Users,DC=company,DC=com' -> 'Domain Admins'
            'cn=admins,ou=groups,dc=company,dc=com' -> 'admins'
        """
        pass
    
    # ========== 辅助方法 ==========
    
    def get_ldap_type(self) -> str:
        """获取LDAP类型"""
        return self.ldap_type
    
    def is_connected(self) -> bool:
        """检查是否已连接"""
        return self.conn is not None and self.conn.bound
    
    def __enter__(self):
        """上下文管理器进入"""
        self.connect()
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        """上下文管理器退出"""
        self.disconnect()
