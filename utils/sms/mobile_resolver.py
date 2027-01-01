"""Resolve an authorized employee's delivery number from server-side data."""

from utils.config import get_config
from utils.config.sms_provider_contracts import sms_uses_e164
from utils.ldap.errors import LDAPException
from utils.ldap.factory import LDAPFactory

from .errors import SMSException, SMSErrorCode
from .phone_numbers import directory_e164_mobile, normalize_e164_mobile


class MobileResolver:
    def __init__(self):
        config = get_config()
        self.e164_numbers = sms_uses_e164(config, 'verification')
        self.sources = config.get('sms.mobile_mapping.sources', []) or [
            {'type': 'ldap', 'field': 'mobile'},
            {'type': 'oauth', 'field': 'mobile'},
        ]

    def resolve_mobile(self, username, stable_id, oauth_user_info):
        for source in self.sources:
            source_type = source.get('type')
            field = source.get('field', 'mobile')
            if source_type == 'ldap':
                mobile = self._resolve_from_ldap(username, stable_id, field, e164=self.e164_numbers)
            elif source_type == 'oauth':
                mobile = self._get_nested_value(oauth_user_info, field)
            else:
                continue
            mobile = normalize_e164_mobile(mobile) if self.e164_numbers else self.format_mobile(mobile)
            if mobile:
                return mobile

        raise SMSException(SMSErrorCode.MOBILE_NOT_FOUND, '未找到绑定的手机号')

    @staticmethod
    def _resolve_from_ldap(username, stable_id, field, *, e164=False):
        try:
            with LDAPFactory.create_adapter() as adapter:
                identity = adapter.resolve_identity(username)
                if identity['stable_id'] != stable_id:
                    raise SMSException(SMSErrorCode.MOBILE_BINDING_FAILED, '目录身份与当前授权不一致')
                if e164:
                    return adapter.get_unique_recovery_contact(identity['username'], field, directory_e164_mobile, phone=True)
                ok, attributes = adapter.search_user(identity['username'], attributes=[field])
                if not ok:
                    raise SMSException(SMSErrorCode.MOBILE_BINDING_FAILED, '无法读取目录身份')
        except LDAPException:
            raise SMSException(SMSErrorCode.MOBILE_BINDING_FAILED, '无法读取目录身份') from None
        return attributes.get(field)

    @staticmethod
    def _get_nested_value(data, path):
        for field in path.split('.'):
            if not isinstance(data, dict):
                return None
            data = data.get(field)
        return data

    @staticmethod
    def format_mobile(mobile):
        if isinstance(mobile, (list, tuple)):
            mobile = mobile[0] if mobile else None
        if not isinstance(mobile, (str, int)):
            return ''
        mobile = str(mobile).replace(' ', '').replace('-', '')
        if mobile.startswith('+86'):
            mobile = mobile[3:]
        elif mobile.startswith('86') and len(mobile) == 13:
            mobile = mobile[2:]
        return mobile if 8 <= len(mobile) <= 15 and mobile.isascii() and mobile.isdecimal() else ''
