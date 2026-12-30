"""Read subjects and direct directory groups for realm-scoped administrator grants."""

from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from uuid import UUID

from ldap3 import BASE, SUBTREE

from utils.config.realms import use_realm
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.factory import LDAPFactory
from utils.ldap.ldap_escape import LDAPEscape


@contextmanager
def _primary(realm):
    with use_realm(realm):
        if not LDAPFactory.supports('directory_roles'):
            raise LDAPException(LDAPErrorCode.OPERATION_NOT_SUPPORTED, '当前目录未启用目录管理员授权')
        with LDAPFactory.create_adapter() as adapter:
            adapter._require_primary()
            yield adapter


def resolve_user(realm, username):
    """Resolve an eligible employee in the selected realm."""
    with _primary(realm) as adapter:
        identity = adapter.resolve_active_identity(username)
        return {'username': identity['username'], 'stable_id': identity['stable_id']}


def _group_base(adapter):
    if not adapter.group_object_classes or not adapter.group_member_attributes or not adapter.group_name_attributes:
        raise adapter._error(LDAPErrorCode.OPERATION_NOT_SUPPORTED, '当前目录类型未启用目录组授权')
    try:
        base = adapter.group_search_base()
        return base, adapter._dn_key(base)
    except ValueError:
        raise adapter._error(LDAPErrorCode.CONFIGURATION_ERROR, '目录组查询基准 DN 无效') from None


def _any_filter(terms):
    terms = tuple(terms)
    return terms[0] if len(terms) == 1 else '(|' + ''.join(terms) + ')'


def _group_dn_key(adapter, dn, expected_base):
    try:
        key = adapter._dn_key(dn)
    except ValueError:
        raise adapter._error(LDAPErrorCode.INVALID_DN, '目录组 DN 无效') from None
    if key[-len(expected_base):] != expected_base or not adapter.group_dn_allowed(key, expected_base):
        raise adapter._error(LDAPErrorCode.INSUFFICIENT_PERMISSION, '目录组超出当前目录域的组查询范围')
    return key


def _read_group(adapter, base, expected_base, selection, *, scope, membership=False):
    attrs = ['objectClass', adapter.stable_id_attr, *adapter.group_validation_attributes]
    if not membership:
        attrs.extend(adapter.group_name_attributes)
    group_class = _any_filter(
        f'(objectClass={LDAPEscape.escape_filter_value(name)})' for name in adapter.group_object_classes
    )
    entries = adapter._search_entries(
        base, f'(&{group_class}{selection})', attrs, scope=scope, size_limit=2,
    )
    if not entries:
        return None
    if len(entries) != 1:
        raise adapter._error(LDAPErrorCode.SEARCH_FAILED, '目录组不唯一')

    entry = entries[0]
    key = _group_dn_key(adapter, entry.entry_dn, expected_base)
    if scope == BASE and key != adapter._dn_key(base):
        raise adapter._error(LDAPErrorCode.SEARCH_FAILED, '目录组查询对象与请求不匹配')
    try:
        classes = {adapter._text(value).casefold() for value in adapter._values(entry, 'objectClass')}
    except (TypeError, UnicodeDecodeError):
        raise adapter._error(LDAPErrorCode.SEARCH_FAILED, '无法确认目录组对象类型') from None
    expected_classes = {name.casefold() for name in adapter.group_object_classes}
    if not classes & expected_classes or not adapter.group_entry_allowed(entry):
        if membership:
            return None
        raise adapter._error(LDAPErrorCode.INSUFFICIENT_PERMISSION, '目录对象不是受支持的授权组')

    group = {'dn': entry.entry_dn, 'stable_id': adapter._stable_id(entry)}
    if membership:
        return group, entry
    try:
        name = adapter._text(adapter._one_value(entry, adapter.group_name_attributes[0], required=True))
    except UnicodeDecodeError:
        raise adapter._error(LDAPErrorCode.SEARCH_FAILED, '无法确认目录组名称') from None
    if not name.strip() or len(name) > 256 or not name.isprintable():
        raise adapter._error(LDAPErrorCode.SEARCH_FAILED, '无法确认目录组名称')
    group['name'] = name
    return group, entry


def resolve_group(realm, name_or_dn):
    """Resolve a unique eligible group by common name, AD account name or full DN."""
    if (not isinstance(name_or_dn, str) or not name_or_dn.strip() or len(name_or_dn) > 2048
            or not name_or_dn.isprintable()):
        raise LDAPException(LDAPErrorCode.INVALID_PARAMETER, '请填写目录组名称或完整 DN')
    reference = name_or_dn.strip()
    with _primary(realm) as adapter:
        base, base_key = _group_base(adapter)
        by_dn = '=' in reference
        if by_dn:
            _group_dn_key(adapter, reference, base_key)
            result = _read_group(adapter, reference, base_key, '', scope=BASE)
        else:
            escaped = LDAPEscape.escape_filter_value(reference)
            selection = _any_filter(f'({attribute}={escaped})' for attribute in adapter.group_name_attributes)
            result = _read_group(adapter, base, base_key, selection, scope=SUBTREE)
        if result is None:
            raise adapter._error(LDAPErrorCode.ENTRY_NOT_FOUND, '未找到目录组')

        group, entry = result
        if not by_dn:
            names = {
                adapter._text(value).casefold()
                for attribute in adapter.group_name_attributes for value in adapter._values(entry, attribute)
            }
            if reference.casefold() not in names:
                raise adapter._error(LDAPErrorCode.SEARCH_FAILED, '目录组查询对象与请求不匹配')
        return group


def _uuid(value):
    try:
        if not isinstance(value, str):
            raise ValueError
        return UUID(value)
    except ValueError:
        raise LDAPException(LDAPErrorCode.INVALID_PARAMETER, '目录对象稳定标识无效') from None


def _group_ids(realm, groups):
    if not isinstance(groups, Iterable) or isinstance(groups, (str, bytes, Mapping)):
        raise LDAPException(LDAPErrorCode.INVALID_PARAMETER, '目录授权组列表无效')
    ids = set()
    for group in groups:
        if not isinstance(group, Mapping) or group.get('realm', realm) != realm:
            raise LDAPException(LDAPErrorCode.INVALID_PARAMETER, '授权组与当前目录域不匹配')
        ids.add(_uuid(group.get('stable_id')))
    return ids


def _direct_group_match(adapter, base, base_key, stable_id, member_dn):
    member = _any_filter(f'({attribute}={member_dn})' for attribute in adapter.group_member_attributes)
    group_value = adapter.group_identifier_filter_value(stable_id)
    selection = f'({adapter.stable_id_attr}={group_value}){member}'
    result = _read_group(adapter, base, base_key, selection, scope=SUBTREE, membership=True)
    if result is None:
        return False
    if result[0]['stable_id'] != str(stable_id):
        raise adapter._error(LDAPErrorCode.SEARCH_FAILED, '目录授权组的稳定标识已变化')
    return True


def check_membership(realm, username, stable_id, groups):
    """Revalidate an employee and return stable IDs of the current direct groups."""
    expected = str(_uuid(stable_id))
    group_ids = _group_ids(realm, groups)
    with _primary(realm) as adapter:
        identity = adapter.resolve_active_identity(username)
        if identity['stable_id'] != expected:
            raise adapter._error(LDAPErrorCode.SEARCH_FAILED, '目录账号的稳定标识已变化')
        if not group_ids:
            return set()

        base, base_key = _group_base(adapter)
        member_dn = LDAPEscape.escape_filter_value(identity['dn'])
        matches = {str(group_id) for group_id in group_ids
                   if _direct_group_match(adapter, base, base_key, group_id, member_dn)}
        if matches:
            # A move or replacement between employee and group reads cannot carry a grant.
            adapter.resolve_active_identity(identity['username'])
        return matches
