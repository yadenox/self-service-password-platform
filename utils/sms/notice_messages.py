"""Render SMS text for providers that accept a message body."""

import re
from datetime import datetime

from django.utils.translation import gettext


def verification_sms_body(code):
    if not isinstance(code, str) or not re.fullmatch(r'[0-9A-Z]{1,64}', code):
        return None
    return gettext('您的验证码为 %(code)s。请在有效期内完成验证。') % {'code': code}


def expiry_sms_body(template_id, expires_at):
    from utils.config.managed_notifications import notification_text

    if template_id == 'test':
        return notification_text('账号自助服务短信投递测试。', 'Self-service password platform SMS delivery test.')
    if template_id not in ('upcoming', 'expired') or not isinstance(expires_at, str) or len(expires_at) > 32:
        return None
    try:
        when = datetime.fromisoformat(expires_at)
    except ValueError:
        return None
    if when.tzinfo is None:
        return None
    timestamp = when.isoformat(sep=' ', timespec='minutes')
    if template_id == 'expired':
        return notification_text(
            f'您的企业账号密码已于 {timestamp} 过期。请通过账号自助服务处理。',
            f'Your organization account password expired at {timestamp}. Use self-service to recover access.',
        )
    return notification_text(
        f'您的企业账号密码将在 {timestamp} 到期。请在到期前修改密码。',
        f'Your organization account password expires at {timestamp}. Change your password before it expires.',
    )


def contact_notice_sms_body(operation):
    from utils.config.managed_notifications import notification_text

    if operation == 'update':
        return notification_text(
            '您的备用手机号已更新。如非本人操作，请联系 IT 服务台。',
            'Your backup mobile number was updated. If you did not make this change, contact your IT service desk.',
        )
    if operation == 'delete':
        return notification_text(
            '您的备用手机号已删除。如非本人操作，请联系 IT 服务台。',
            'Your backup mobile number was removed. If you did not make this change, contact your IT service desk.',
        )
    return None
