import re

from utils.config.config_manager import ConfigurationError
from utils.config.schema_runtime import read_text


def validate_feishu_realm_config(config):
    field = 'oauth_providers.feishu.tenant_key'
    tenant = read_text(config, field)
    if tenant and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', tenant):
        raise ConfigurationError(field, '请填写飞书租户标识，或留空以跳过关联。')
