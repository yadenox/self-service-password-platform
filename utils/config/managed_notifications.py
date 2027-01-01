import re
from functools import partial
from ipaddress import ip_address

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from apps.password_manager.office_notifications import notice_channel_labels
from utils.config import get_config
from utils.config.approval_notices import approval_notice_choices, valid_reviewers
from utils.config.config_manager import ConfigurationError
from utils.config.ldap_scope import dn_key, dn_is_within
from utils.config.schema_catalog import catalog_paths, field_from_schema
from utils.config.sms_provider_contracts import SchemaSMSConfigExtension, sms_provider_extensions, validate_sms_provider


_EXPIRY_TOKEN = '{expires_at}'
OPERATION_NOTICE_KINDS = ('change', 'reset', 'unlock')
_TEMPLATE_NOTICES = frozenset((*OPERATION_NOTICE_KINDS, 'expiry', 'expired'))
_BUILT_IN_MESSAGES = {
    'change': (
        ('密码修改通知', '您的企业账号密码已修改。'),
        ('Password changed', 'Your organization account password has been changed.'),
    ),
    'reset': (
        ('密码重置通知', '您的企业账号密码已重置。'),
        ('Password reset', 'Your organization account password has been reset.'),
    ),
    'unlock': (
        ('账号解锁通知', '您的企业账号已解锁。'),
        ('Account unlocked', 'Your organization account has been unlocked.'),
    ),
    'expiry': (
        ('密码到期提醒', '您的企业账号密码将在 {expires_at} 到期。请在到期前通过账号自助服务修改密码。'),
        ('Password expiry reminder', 'Your organization account password expires at {expires_at}. '
         'Use the self-service portal to change your password before it expires.'),
    ),
    'expired': (
        ('密码过期提醒', '您的企业账号密码已于 {expires_at} 过期。请通过账号自助服务处理。'),
        ('Password expired', 'Your organization account password expired at {expires_at}. '
         'Use the self-service portal to recover access.'),
    ),
    'test': (
        ('账号自助服务 · 通知测试', '这是管理员发出的测试通知。您的账号和密码状态未发生变化。'),
        ('Self-Service Password Platform notification test',
         'An administrator sent this test notification. Your account and password status are unchanged.'),
    ),
}


def _single_line(value, *, allow_empty=False):
    if not isinstance(value, str):
        return False
    return (allow_empty and value == '') or (bool(value.strip()) and value.isprintable())


def _mailbox(value):
    if not _single_line(value) or value.strip() != value:
        return False
    try:
        validate_email(value)
    except ValidationError:
        return False
    return True


def _smtp_host_summary(value):
    if not isinstance(value, str) or '%' in value:
        return False
    try:
        ip_address(value)
    except ValueError:
        return re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}', value) is not None
    return True


def _identifier(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r'(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,127}|\+[0-9]{1,127})', value) is not None
    )


def _reminder_days(value):
    return (
        isinstance(value, list) and len(value) <= 366
        and all(type(day) is int and 0 <= day <= 365 for day in value)
    )


def _channel_priority(value):
    return (isinstance(value, list)
            and all(isinstance(item, str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', item) for item in value)
            and len(value) == len(set(value)))


def expiry_policy(config):
    policy = {}
    for key, default in (('days', [7, 3, 1]), ('expired_days', [])):
        path = f'notifications.expiry.{key}'
        value = config.get(path, default)
        if not _reminder_days(value):
            raise ConfigurationError(path, '请填写 0 到 365 之间的整数列表。')
        policy[key] = tuple(dict.fromkeys(value))
    strategy = config.get('notifications.expiry.strategy', 'all')
    if strategy not in ('all', 'priority'):
        raise ConfigurationError('notifications.expiry.strategy', '请选择 all 或 priority。')
    channels = notice_channel_labels('expiry')
    priority = config.get('notifications.expiry.channel_priority', list(channels))
    if not _channel_priority(priority):
        raise ConfigurationError('notifications.expiry.channel_priority', '请按顺序填写支持的渠道，每个渠道只填写一次。')
    enabled = any(config.get(path, False) is True for path in (
        'notifications.expiry.enabled',
        'notifications.expiry.sms.enabled',
        'notifications.office.expiry.enabled',
        'notifications.expiry.schedule.enabled',
    ))
    if enabled and set(priority) - channels.keys():
        raise ConfigurationError('notifications.expiry.channel_priority', '请只填写可用的到期提醒渠道。')
    ordered = [channel for channel in priority if channel in channels]
    policy.update(strategy=strategy, channel_priority=tuple(dict.fromkeys([*ordered, *channels])))
    return policy


def _plain_template(value, *, body=False, expiry=False):
    if not isinstance(value, str) or not value.strip():
        return False
    max_chars, max_bytes = (500, 1450) if body else (96, 192)
    if len(value) > max_chars or any(not (char.isprintable() or body and char == '\n') for char in value):
        return False
    if len(value.encode('utf-8')) > max_bytes:
        return False
    if expiry and body:
        if value.count(_EXPIRY_TOKEN) != 1:
            return False
        value = value.replace(_EXPIRY_TOKEN, '')
    return not any(char in value for char in '<>{}')


def _email_fields(baseline):
    callbacks = {
        'notifications.email.from_email': _mailbox,
        'notifications.email.host_user': partial(_single_line, allow_empty=True),
        'notifications.email.host_password': _single_line,
        'notifications.email.host': _smtp_host_summary,
    }
    default_port = 465 if baseline.get('notifications.email.use_ssl') else 587 if baseline.get('notifications.email.use_tls') else 25
    for path in catalog_paths('email'):
        if path == 'notifications.email.port':
            yield field_from_schema(path, default=default_port)
        else:
            yield field_from_schema(path, validator=callbacks.get(path))


def _realm_notice_fields(baseline, expiry_base_dn):
    approval_settings = {
        'notifications.approvals.channels': {'choices': approval_notice_choices()},
        'notifications.approvals.reviewers': {'validator': valid_reviewers},
    }
    for realm in baseline.realm_names():
        prefix = f'realms.{realm}.' if baseline.has_realms else ''
        expiry_group = {'group': f'目录域 {realm} · 到期提醒'} if prefix else {}
        yield field_from_schema(expiry_base_dn, instance_path=prefix + expiry_base_dn,
                                validator=lambda value: not value or bool(dn_key(value)), **expiry_group)
        approval_group = {'group': f'目录域 {realm} · 审批通知'} if prefix else {}
        for path in catalog_paths('approval-notices'):
            yield field_from_schema(path, instance_path=prefix + path, **approval_group,
                                    **approval_settings.get(path, {}))


def notification_fields(baseline):
    """Describe editable notifications and transport settings."""
    yield from _email_fields(baseline)

    providers = sms_provider_extensions()
    yield field_from_schema('sms.enabled')
    yield field_from_schema('sms.provider', choices=tuple((name, extension.label) for name, extension in providers.items()))
    for extension in providers.values():
        if isinstance(extension, SchemaSMSConfigExtension):
            yield from extension.project_fields(baseline)
    yield field_from_schema('recovery.personal_contact_sms_notice_template', validator=_identifier)
    yield from (field_from_schema(path) for path in catalog_paths('sms-verification'))

    callbacks = {
        'notifications.expiry.days': _reminder_days,
        'notifications.expiry.expired_days': _reminder_days,
        'notifications.expiry.schedule.realms': lambda names: (
            len(set(names)) == len(names) and set(names) <= set(baseline.realm_names())
        ),
    }
    for path in catalog_paths('notifications'):
        if path == 'notifications.expiry.base_dn':
            yield from _realm_notice_fields(baseline, path)
        elif path == 'notifications.expiry.channel_priority':
            yield field_from_schema(path, default=list(notice_channel_labels('expiry')), validator=_channel_priority)
        else:
            yield field_from_schema(path, validator=callbacks.get(path))

    for path in catalog_paths('sms'):
        if path.startswith('notifications.expiry.sms.'):
            yield field_from_schema(path, validator=_identifier)

    for path in catalog_paths('notification-templates'):
        notice, key = path.split('.')[-2:]
        validator = _plain_template if key == 'subject' else partial(
            _plain_template, body=True, expiry=notice in ('expiry', 'expired'),
        )
        yield field_from_schema(path, validator=validator)


def validate_managed_notifications(effective, changed_fields):
    """Reject inconsistent credentials without opening or testing a transport."""
    if {'notifications.email.host_user', 'notifications.email.host_password'}.intersection(changed_fields):
        if bool(effective.get('notifications.email.host_user')) != bool(effective.get('notifications.email.host_password')):
            raise ConfigurationError('notifications.email.host_user', 'SMTP 登录账号和密码需要成对配置。')
    for realm in effective.realm_names():
        prefix = f'realms.{realm}.' if effective.has_realms else ''
        field = prefix + 'notifications.expiry.base_dn'
        root = prefix + 'ldap.base_dn'
        if field in changed_fields or root in changed_fields:
            value = effective.get(field, '')
            if value and not dn_is_within(value, effective.get(root, '')):
                raise ConfigurationError(field, '提醒查询范围超出了员工查询基准 DN。')
    if 'sms.provider' in changed_fields:
        validate_sms_provider(effective)


def notification_message(kind, default_subject, default_body, *, expires_at=None, config=None):
    """Use validated plain text and substitute only the actual expiry timestamp."""
    if kind not in _TEMPLATE_NOTICES:
        return default_subject, default_body
    config = get_config() if config is None else config
    path = f'notifications.templates.{kind}'
    subject = config.get(f'{path}.subject')
    body = config.get(f'{path}.body')
    if not _plain_template(subject):
        subject = default_subject
    expiry = kind in ('expiry', 'expired')
    if (expiry and not isinstance(expires_at, str)) or not _plain_template(body, body=True, expiry=expiry):
        return subject, default_body
    if expiry:
        body = body.replace(_EXPIRY_TOKEN, expires_at)
    return subject, body


def notification_text(chinese, english):
    """Select recipient-facing copy independently of the active UI language."""
    return english if getattr(settings, 'SSPP_NOTIFICATION_LANGUAGE', 'zh-hans') == 'en' else chinese


def render_notification_message(kind, *, expires_at=_EXPIRY_TOKEN):
    """Render the configured subject and body, using localized built-in fallbacks."""
    subject, body = notification_text(*_BUILT_IN_MESSAGES[kind])
    return notification_message(kind, subject, body.replace(_EXPIRY_TOKEN, expires_at), expires_at=expires_at)
