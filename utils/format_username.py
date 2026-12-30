#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# @FileName：     format_username.py
# @Software:      
# @Author:         Leven Xiang
# @Mail:           xiangle0109@outlook.com
# @Date：          2021/4/19 9:17

from typing import Any, Dict, Tuple

from utils.config import get_config


FIELD_ALIASES = {
    'email': ('email', 'Email'),
    'biz_mail': ('biz_mail', 'BizMail', 'enterprise_email'),
    'org_email': ('org_email', 'orgEmail'),
    'mobile': ('mobile', 'Mobile'),
    'userid': ('userid', 'UserId', 'user_id'),
    'open_id': ('open_id', 'openid'),
    'union_id': ('union_id', 'unionid'),
    'employee_no': ('employee_no', 'employeeNo'),
}
ALIASES_BY_FIELD = {
    field: aliases for aliases in FIELD_ALIASES.values() for field in aliases
}
EMAIL_FIELDS = {*FIELD_ALIASES['email'], *FIELD_ALIASES['biz_mail'], *FIELD_ALIASES['org_email']}


def _mapped_value(user_info: Dict[str, Any], field_name: str):
    aliases = ALIASES_BY_FIELD.get(field_name, (field_name,))
    for name in (field_name, *aliases):
        value = user_info.get(name)
        if value is not None and value != '':
            return value
    return None


def get_user_identifier(user_info: Dict[str, Any], provider_type: str, *, oauth_id=None, exchange=None) -> Tuple[bool, str]:
    """按配置依次提取账号标识，仅在当前字段缺失时尝试下一项。"""
    from utils.oauth import OAuthFactory

    login = OAuthFactory.login_for(provider_type)
    if login and login.identifier:
        result = login.identifier(oauth_id, user_info, exchange or {})
        if result is not None:
            return result

    mapping = get_config().get_dict(f'oauth.user_identifier_mapping.{provider_type}', {})
    primary = mapping.get('primary', 'email')
    fallback = mapping.get('fallback', [])
    if not isinstance(primary, str) or not isinstance(fallback, list):
        return False, '账号标识映射配置无效'

    for field in (primary, *fallback):
        if not isinstance(field, str) or not field:
            return False, '账号标识映射配置无效'
        value = _mapped_value(user_info, field)
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            return False, '账号标识格式无效'
        value = value.strip()
        if field in EMAIL_FIELDS and '@' not in value:
            return False, '邮箱格式无效'
        return True, value
    return False, '缺少账号标识'


def get_email_from_userinfo(user_info: Dict[str, Any]) -> Tuple[bool, str]:
    for name in ('email', 'biz_mail', 'org_email'):
        value = _mapped_value(user_info, name)
        if isinstance(value, str) and value.strip():
            return True, value.strip()
    return False, '缺少邮箱或企业邮箱'


def format2username(account) -> Tuple[bool, str]:
    """从邮箱、DOMAIN\\username 或用户名中取出目录登录名。"""
    invalid = False, '用户名格式不正确'
    if not isinstance(account, str):
        return invalid
    account = account.strip()
    if not account or any(ord(char) < 32 or ord(char) == 127 for char in account):
        return invalid

    if '@' in account:
        username, _, domain = account.partition('@')
        if not username or not domain or '@' in domain or '\\' in account:
            return invalid
        return True, username
    if '\\' in account:
        domain, _, username = account.partition('\\')
        if not domain or not username or '\\' in username:
            return invalid
        return True, username
    return True, account.lower()


def get_user_is_active(user_info: Dict[str, Any], provider_type: str) -> bool:
    """按已注册适配器的规则确认员工状态。"""
    from utils.oauth import OAuthFactory

    login = OAuthFactory.login_for(provider_type)
    return login is not None and login.active(user_info) is True
