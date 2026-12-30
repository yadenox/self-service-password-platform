import re
from functools import partial
from ipaddress import ip_address

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from apps.password_manager.office_notifications import notice_channel_labels
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.ldap_scope import dn_key, dn_is_within
from utils.config.sms_provider_contracts import sms_provider_extensions, validate_sms_provider


_SMTP = '邮件与 SMTP'
_SMS = '短信服务'
_SMS_CODES = '短信验证参数'
_NOTIFICATIONS = '通知开关与提醒'
_TEMPLATES = '通知文案'
_WRITE_ONLY = '用于替换现有凭据。保存后仅显示是否已配置。'
_EXPIRY_TOKEN = '{expires_at}'
_NOTICES = {
    'change': '密码修改', 'reset': '密码重置', 'unlock': '账号解锁', 'expiry': '密码到期提醒', 'expired': '密码过期提醒',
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
    channels = notice_channel_labels('expiry')
    return (isinstance(value, list) and all(isinstance(item, str) and item in channels for item in value)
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
    policy.update(strategy=strategy, channel_priority=tuple(dict.fromkeys([*priority, *channels])))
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


def notification_fields(baseline):
    """Describe editable notifications and transport settings."""
    from utils.config.managed import ManagedField

    yield ManagedField('notifications.email.from_email', '发件邮箱', group=_SMTP,
                       default='webmaster@localhost', max_length=254, validator=_mailbox)
    yield ManagedField('notifications.email.host_user', 'SMTP 登录账号', group=_SMTP, default='', max_length=256,
                       validator=partial(_single_line, allow_empty=True))
    yield ManagedField('notifications.email.host_password', 'SMTP 密码', group=_SMTP,
                       help_text=_WRITE_ONLY, secret=True, max_length=1024, validator=_single_line)
    yield ManagedField('notifications.email.host', 'SMTP 服务器', group=_SMTP, default='localhost',
                       help_text="切换投递目标时须同时更新已有的 SMTP 密码。", validator=_smtp_host_summary)
    default_port = 465 if baseline.get('notifications.email.use_ssl') else 587 if baseline.get('notifications.email.use_tls') else 25
    for key, label, kind, default in (
        ('port', 'SMTP 端口', 'integer', default_port), ('use_tls', 'STARTTLS', 'boolean', False),
        ('use_ssl', '隐式 TLS', 'boolean', False), ('timeout', 'SMTP 超时（秒）', 'integer', 10),
    ):
        bounds = {'min_value': 1, 'max_value': 300 if key == 'timeout' else 65535} if kind == 'integer' else {}
        yield ManagedField(f'notifications.email.{key}', label, kind, _SMTP, default=default, **bounds)

    yield ManagedField('sms.enabled', '原有认证流程的短信验证', 'boolean', _SMS, default=False)
    providers = sms_provider_extensions()
    yield ManagedField('sms.provider', '短信服务商', 'choice', _SMS,
                       choices=tuple((name, extension.label) for name, extension in providers.items()),
                       help_text='在对应服务商模块填写地域或接入地址。')
    for provider, extension in providers.items():
        if not getattr(extension, 'secret_labels', ()) or extension.fields:
            continue
        group = f'{_SMS} · {extension.label}'
        for key, label, validator in extension.connection_fields:
            yield ManagedField(f'sms.{provider}.{key}', label, group=group, validator=validator,
                               help_text='切换短信目标时请同步更新已有凭据。')
        for key, label in extension.secret_labels:
            # The access ID is itself write-only and binds its companion secret.
            # A service may use its default region when none was configured.
            targets = tuple(f'sms.{provider}.{path}' for path in extension.credential_targets if path != key)
            yield ManagedField(f'sms.{provider}.{key}', label, group=group, credential_targets=targets,
                               allow_default_target=True,
                               help_text=_WRITE_ONLY, secret=True, max_length=1024, validator=_single_line)
        for key, label in extension.text_labels:
            yield ManagedField(f'sms.{provider}.{key}', label, group=group, default='', max_length=128,
                               validator=partial(_single_line, allow_empty=key in extension.optional_setup_fields))
        for key, label in extension.identifier_labels:
            path = f'sms.{provider}.{key}'
            if key == 'sdk_app_id' and type(baseline.get(path)) is int:
                yield ManagedField(path, label, 'integer', group, min_value=1)
            else:
                yield ManagedField(path, label, group=group, max_length=128, validator=_identifier)
    yield ManagedField('recovery.personal_contact_sms_notice_template', '原恢复手机号变更通知模板 ID',
                       group=_SMS, max_length=128, validator=_identifier,
                       help_text='使用已经审核、接收一个操作参数的模板。')

    for key, label, minimum, maximum, default, help_text in (
        ('code.length', '短信验证码长度', 6, 12, 6, '须符合短信服务商已审核模板对验证码长度的要求。'),
        ('code.expire_seconds', '短信验证码有效期（秒）', 30, 900, 300, '同时受本次认证授权的有效期限制。'),
        ('rate_limiting.same_mobile_interval', '同一手机号发送间隔（秒）', 30, 3600, 60, '发送尝试会计入间隔。'),
        ('rate_limiting.same_mobile_daily_limit', '同一手机号每日发送上限', 1, 100, 10, '按应用时区的自然日统计发送尝试。'),
        ('rate_limiting.verify_max_attempts', '同一验证码验证次数上限', 1, 10, 5, '达到上限后需要重新获取验证码。'),
    ):
        yield ManagedField(f'sms.{key}', label, 'integer', _SMS_CODES,
                           default=default, min_value=minimum, max_value=maximum,
                           help_text=f'用于原有认证流程的短信验证。{help_text}')
    yield ManagedField('sms.code.code_type', '短信验证码字符', 'choice', _SMS_CODES,
                       default='numeric', choices=(('numeric', '数字'), ('alphanumeric', '字母和数字')),
                       help_text='用于原有认证流程的短信验证。须符合短信服务商已审核模板的字符要求。')

    for key, label in (
        ('operations.enabled', '操作邮件'), ('expiry.enabled', '到期提醒邮件'),
        ('office.operations.enabled', '办公平台操作消息'), ('office.expiry.enabled', '办公平台到期提醒'),
    ):
        yield ManagedField(f'notifications.{key}', label, 'boolean', _NOTIFICATIONS, default=False)
    for realm in baseline.realm_names():
        prefix = f'realms.{realm}.' if baseline.has_realms else ''
        group = f'目录域 {realm} · 到期提醒' if prefix else _NOTIFICATIONS
        yield ManagedField(prefix + 'notifications.expiry.base_dn', '到期提醒查询基准 DN',
                           group=group, default='', validator=lambda value: not value or bool(dn_key(value)),
                           help_text='查询范围须在对应目录的员工查询基准 DN 内。')
    yield ManagedField('notifications.expiry.days', '到期提醒天数', 'integer_list', _NOTIFICATIONS,
                       default=[7, 3, 1], validator=_reminder_days,
                       help_text='按应用时区的自然日计算，0 代表到期当天。')
    yield ManagedField('notifications.expiry.expired_days', '过期提醒天数', 'integer_list', _NOTIFICATIONS,
                       default=[], validator=_reminder_days,
                       help_text='按应用时区的自然日计算。0 代表到期当天的过期时段，留空关闭过期提醒。')
    yield ManagedField('notifications.expiry.strategy', '投递策略', 'choice', _NOTIFICATIONS, default='all',
                       choices=(('all', '同时发送'), ('priority', '优先渠道')),
                       help_text='优先渠道明确拒绝后可尝试下一渠道。投递结果未知时停止尝试。')
    yield ManagedField('notifications.expiry.channel_priority', '渠道优先顺序', 'string_list', _NOTIFICATIONS,
                       default=list(notice_channel_labels('expiry')), validator=_channel_priority,
                       help_text='依次填写支持到期提醒的渠道标识。省略的渠道按默认顺序排在最后。')
    yield ManagedField('notifications.expiry.sms.enabled', '密码到期提醒短信', 'boolean', _NOTIFICATIONS,
                       default=False)
    yield ManagedField('notifications.security.enabled', '验证方式变更通知', 'boolean', _NOTIFICATIONS,
                       default=False, help_text='使用已启用的密码操作通知邮件与办公平台渠道。')
    for key, label, kind, default in (
        ('enabled', '定时发送到期提醒', 'boolean', False), ('time', '定时发送时间', 'text', '09:00'),
        ('timezone', '调度时区', 'text', 'Asia/Shanghai'), ('realms', '定时发送目录域', 'string_list', []),
    ):
        yield ManagedField(f'notifications.expiry.schedule.{key}', label, kind, _NOTIFICATIONS,
                           default=default, validator=(lambda names: len(set(names)) == len(names)
                                                       and set(names) <= set(baseline.realm_names()))
                           if key == 'realms' else None)
    for key, label in (('upcoming_template_id', '到期前提醒短信模板 ID'),
                       ('expired_template_id', '过期提醒短信模板 ID'),
                       ('test_template_id', '提醒测试短信模板 ID')):
        yield ManagedField(f'notifications.expiry.sms.{key}', label, group=_SMS, max_length=128, validator=_identifier)

    for notice, label in _NOTICES.items():
        yield ManagedField(f'notifications.templates.{notice}.subject', f'{label}标题', group=_TEMPLATES,
                           max_length=96, validator=_plain_template)
        expiry = notice in ('expiry', 'expired')
        help_text = '使用纯文本。到期时间用 {expires_at} 表示。' if expiry else '使用纯文本。'
        yield ManagedField(f'notifications.templates.{notice}.body', f'{label}正文', 'textarea', _TEMPLATES,
                           help_text=help_text, max_length=500,
                           validator=partial(_plain_template, body=True, expiry=expiry))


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
    if kind not in _NOTICES:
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
