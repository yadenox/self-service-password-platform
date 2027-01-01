"""Validate office approval notices without loading any database models."""

from apps.password_manager.office_notifications import (
    OfficeChannel, _custom_credentials, office_message_adapters, valid_office_recipient_attribute,
)
from utils.config.config_manager import ConfigurationError


MAX_APPROVAL_REVIEWERS = 3


def valid_reviewers(value):
    return (
        isinstance(value, list) and len(value) <= MAX_APPROVAL_REVIEWERS
        and all(isinstance(name, str) and 0 < len(name) <= 255 and name == name.strip()
                and name.isprintable() and not any(char in name for char in '@\\') for name in value)
        and len(set(map(str.casefold, value))) == len(value)
    )


def approval_notice_choices():
    return tuple((name, adapter.message_extension.label) for name, adapter in office_message_adapters().items()
                 if 'approval' in adapter.message_extension.capabilities)


def validate_approval_notices(config, realm):
    """Validate the opt-in channels and load their individual recipient configuration."""
    prefix = f'realms.{realm}.' if config.has_realms else ''
    section = f'{prefix}notifications.approvals'
    if not isinstance(config.get(section, {}), dict):
        raise ConfigurationError(section, '审批通知配置须为映射。')
    reviewers = config.get(f'{section}.reviewers', [])
    if not valid_reviewers(reviewers):
        raise ConfigurationError(f'{section}.reviewers', '请填写至多三名不同的审批员目录登录名。')
    providers = config.get(f'{section}.channels', [])
    if (not isinstance(providers, list) or any(not isinstance(provider, str) for provider in providers)
            or len(set(providers)) != len(providers)):
        raise ConfigurationError(f'{section}.channels', '请选择支持审批通知的渠道，每个渠道只填写一次。')
    if providers and not reviewers:
        raise ConfigurationError(f'{section}.reviewers', '启用审批通知时须指定审批员。')

    channels = []
    for provider in providers:
        adapter = office_message_adapters().get(provider)
        if adapter is None or 'approval' not in adapter.message_extension.capabilities:
            raise ConfigurationError(f'{section}.channels', '所选渠道未安装或不支持审批通知。')
        channel_section = f'{prefix}notifications.office.{provider}'
        attr_path = f'{channel_section}.recipient_attribute'
        attribute = config.get(attr_path, '')
        if not attribute or not valid_office_recipient_attribute(adapter, attribute):
            raise ConfigurationError(attr_path, '请指定由目录管理员维护的个人收件 ID 属性。')
        credentials = _custom_credentials(config, channel_section, adapter.message_extension)
        channels.append(OfficeChannel(provider, attribute, credentials, adapter=adapter))
    return reviewers, channels
