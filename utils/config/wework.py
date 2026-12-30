import re

from utils.config.config_manager import ConfigurationError


WEWORK_PRIVATE_SCOPE = 'snsapi_privateinfo'
WEWORK_SILENT_SCOPE = 'snsapi_base'
WEWORK_SCOPE_FIELD = 'oauth_providers.wework.scope'
WEWORK_TRUST_FIELD = 'oauth_providers.wework.trust_userid_mapping'
WEWORK_MAPPING = 'oauth.user_identifier_mapping.wework'
_DIRECTORY_USERID = re.compile(r'[A-Za-z0-9_.-]{1,64}\Z')


def wework_scope(config):
    value = config.get(WEWORK_SCOPE_FIELD, WEWORK_PRIVATE_SCOPE)
    if value not in (WEWORK_PRIVATE_SCOPE, WEWORK_SILENT_SCOPE):
        raise ConfigurationError(WEWORK_SCOPE_FIELD, '请选择 snsapi_privateinfo 或 snsapi_base')
    return value


def _explicit_userid_mapping(config):
    return config.get(f'{WEWORK_MAPPING}.primary') == 'userid' and config.get(f'{WEWORK_MAPPING}.fallback', []) == []


def deployment_trusts_wework_userid(config):
    return config.get(WEWORK_TRUST_FIELD, False) is True or _explicit_userid_mapping(config)


def validate_wework_configuration(config):
    if type(config.get(WEWORK_TRUST_FIELD, False)) is not bool:
        raise ConfigurationError(WEWORK_TRUST_FIELD, '此项必须为布尔值')
    scope = wework_scope(config)
    if scope == WEWORK_SILENT_SCOPE and not _explicit_userid_mapping(config):
        raise ConfigurationError(WEWORK_MAPPING, '静默授权要求首选字段为 userid，备用字段为空')
    return scope


def wework_silent_username(config, oauth_id, user_info):
    """Return a verified member ID without applying email or domain username rules."""
    if (validate_wework_configuration(config) != WEWORK_SILENT_SCOPE
            or not isinstance(oauth_id, str) or not _DIRECTORY_USERID.fullmatch(oauth_id)
            or not isinstance(user_info, dict) or user_info.get('userid') != oauth_id):
        return None
    status = user_info.get('status')
    return oauth_id if type(status) is int and status == 1 else None
