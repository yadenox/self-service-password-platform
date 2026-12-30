import logging
from dataclasses import dataclass, field
from smtplib import SMTPAuthenticationError, SMTPConnectError, SMTPDataError, SMTPRecipientsRefused, SMTPSenderRefused
from urllib.parse import urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from apps.control.notice_delivery_models import DeliveryMode
from apps.password_manager.metrics import record_notification_delivery
from apps.password_manager.office_notifications import OfficeChannel, office_channels
from utils.config import get_config
from utils.config.managed_notifications import notification_message
from utils.config.realms import current_realm
from utils.ldap.factory import LDAPFactory


logger = logging.getLogger(__name__)

OPERATION_MESSAGES = {
    'change': ('密码修改通知', '您的企业账号密码已修改。'),
    'reset': ('密码重置通知', '您的企业账号密码已重置。'),
    'unlock': ('账号解锁通知', '您的企业账号已解锁。'),
}


@dataclass(frozen=True)
class Recipient:
    address: str | None = field(repr=False)
    office: OfficeChannel | None = field(default=None, repr=False)
    sms: object | None = field(default=None, repr=False)
    realm: str = field(default='', repr=False)
    stable_id: str = field(default='', repr=False)

    @property
    def channel(self):
        if self.sms is not None:
            return 'sms'
        return 'email' if self.office is None else self.office.provider

    @property
    def delivery_mode(self):
        return DeliveryMode.SIMULATED if self.sms is not None and self.sms.simulated else DeliveryMode.LIVE

    @property
    def masked(self):
        if self.sms is not None:
            return self.sms.masked
        if not self.address:
            return ''
        mask = f'{self.address[:1]}***'
        return f'{mask}@***' if self.office is None else mask

    @property
    def delivery_recipient(self):
        if self.sms is not None:
            return self.sms.delivery_recipient
        if self.office is None:
            return self.address
        return self.office.delivery_identity(self.address)


def _mail_address(attributes):
    address = attributes.get('mail')
    if isinstance(address, (list, tuple)) and len(address) == 1:
        address = address[0]
    if not isinstance(address, str) or any(ord(char) < 32 or ord(char) == 127 for char in address):
        return None

    address = address.strip()
    try:
        validate_email(address)
    except ValidationError:
        return None
    return address


def directory_recipient(adapter, username):
    """Read a single mailbox from an identity already bound to the adapter."""
    found, attributes = adapter.search_user(username, attributes=['mail'])
    return _mail_address(attributes) if found else None


def directory_recipients(adapter, username, email_enabled, office, *, identity=None, preview=False):
    allow_office_link = (identity is not None and any(channel.supports_office_links for channel in office)
                         and get_config().get('office_links.enabled', False) is True)
    attributes = ['mail'] if email_enabled or allow_office_link else []
    attributes.extend(channel.recipient_attribute for channel in office if channel.recipient_attribute)
    details = {}
    if attributes:
        found, details = adapter.search_user(username, attributes=list(dict.fromkeys(attributes)))
        if not found:
            return []

    recipients = []
    if email_enabled and (address := _mail_address(details)):
        recipients.append(Recipient(address))
    for channel in office:
        address = channel.recipient(details)
        if (address is None and allow_office_link and channel.supports_office_links
                and channel.recipient_attribute not in details):
            from apps.control.office_links import has_trusted_office_recipient, resolve_trusted_office_recipient

            mailbox = _mail_address(details)
            if preview:
                if has_trusted_office_recipient(current_realm(), identity['stable_id'], channel, directory_mail=mailbox):
                    recipients.append(Recipient(None, channel))
                continue
            address = resolve_trusted_office_recipient(
                current_realm(), identity['stable_id'], channel, directory_mail=mailbox,
            )
            if not channel._valid_recipient(address):
                address = None
        if address:
            recipients.append(Recipient(address, channel))
    return recipients


def _send_notification(kind, recipient, subject, message, *, stable_id=''):
    if kind == 'operation' and getattr(settings, 'CONTROL_ENABLED', False):
        return _send_recorded_operation(recipient, subject, message, stable_id)

    sent = False
    try:
        if recipient.office is None:
            sent = send_mail(subject, message, None, [recipient.address]) == 1
        else:
            sent = recipient.office.send(recipient.address, f'{subject}\n\n{message}')
    except Exception:
        # Transport exceptions can include addresses, credentials and response bodies.
        pass

    if not sent:
        logger.warning('目录通知投递失败，kind=%s，channel=%s', kind, recipient.channel)
    try:
        record_notification_delivery(kind=kind, result='sent' if sent else 'failed')
    except Exception:
        pass
    return sent


def _send_recorded_operation(recipient, subject, message, stable_id):
    from apps.control.notice_delivery import finish_delivery, reserve_delivery

    record = None
    try:
        record = reserve_delivery(realm=current_realm(), stable_id=stable_id, channel=recipient.channel,
                                  recipient=recipient.delivery_recipient, kind='operation')
    except Exception:
        logger.warning('暂时无法保存目录操作通知的发送记录。')

    outcome, code = _delivery(recipient, subject, message, expires_at=None, kind='operation')
    if record is not None:
        try:
            finish_delivery(record, outcome, code=code)
        except Exception:
            logger.warning('暂时无法保存目录操作通知的发送结果。')
    accepted = outcome in ('accepted', 'delivered')
    if not accepted:
        logger.warning('目录通知投递失败，kind=%s，channel=%s', 'operation', recipient.channel)
    return accepted


def notify_operation(username, operation, *, stable_id=None):
    """Best-effort notification after a confirmed write to a resolved identity."""
    if not stable_id or operation not in OPERATION_MESSAGES:
        return False

    email_enabled = getattr(settings, 'PASSWORD_OPERATION_NOTIFICATIONS_ENABLED', False)
    try:
        office = office_channels('operation')
    except Exception:
        logger.warning('无法加载操作通知的办公平台配置')
        office = []
    if not email_enabled and not office:
        return False

    try:
        with LDAPFactory.create_adapter() as adapter:
            identity = adapter.resolve_identity(username)
            if identity['stable_id'] != stable_id:
                return False
            recipients = directory_recipients(adapter, identity['username'], email_enabled, office)
    except Exception:
        logger.warning('目录操作通知未能核对收件人（%s）', operation)
        return False

    subject, message = notification_message(operation, *OPERATION_MESSAGES[operation])
    message += '\n\n如非本人操作，请联系 IT 服务台。'
    results = [_send_notification('operation', recipient, subject, message, stable_id=stable_id)
               for recipient in recipients]
    return any(results)


def send_expiry_reminder(recipient, expires_at):
    expires_local = timezone.localtime(expires_at).isoformat(sep=' ', timespec='minutes')
    default_message = f'您的企业账号密码将在 {expires_local} 到期。请在到期前通过账号自助服务修改密码。'
    subject, message = notification_message('expiry', '密码到期提醒', default_message, expires_at=expires_local)
    return _send_notification('expiry', recipient, subject, message)


def _delivery(recipient, subject, message, *, expires_at, expired=False, test=False, kind='expiry'):
    try:
        if recipient.sms is not None:
            from apps.password_manager.expiry_sms import send_expiry_sms

            outcome = send_expiry_sms(recipient.sms, expires_at, expired=expired, test=test)
            result = {'sent': ('accepted', ''), 'failed': ('failed', 'rejected')}.get(outcome, ('unknown', 'ambiguous'))
        elif recipient.office is not None:
            result = recipient.office.deliver(recipient.address, f'{subject}\n\n{message}')
        elif send_mail(subject, message, None, [recipient.address]) == 1:
            result = 'accepted', ''
        else:
            result = 'failed', 'not_accepted'
    except (SMTPAuthenticationError, SMTPConnectError, SMTPDataError, SMTPRecipientsRefused, SMTPSenderRefused):
        result = 'failed', 'rejected'
    except Exception:
        result = 'unknown', 'ambiguous'
    try:
        record_notification_delivery(kind=kind, result='sent' if result[0] in ('accepted', 'delivered') else 'failed')
    except Exception:
        pass
    return result


def deliver_expiry_reminder(recipient, expires_at, *, expired=False):
    if expired != (expires_at <= timezone.now()):
        return 'failed', 'window_closed'
    timestamp = timezone.localtime(expires_at).isoformat(sep=' ', timespec='minutes')
    if expired:
        subject, message = notification_message(
            'expired', '密码过期提醒', f'您的企业账号密码已于 {timestamp} 过期。请通过账号自助服务处理。',
            expires_at=timestamp,
        )
    else:
        subject, message = notification_message(
            'expiry', '密码到期提醒', f'您的企业账号密码将在 {timestamp} 到期。请在到期前通过账号自助服务修改密码。',
            expires_at=timestamp,
        )
    return _delivery(recipient, subject, _with_reminder_link(recipient, message, expired=expired),
                     expires_at=expires_at, expired=expired)


def _with_reminder_link(recipient, message, *, expired=False):
    link = _reminder_link(recipient, expired)
    return f'{message}\n\n打开账号自助服务 {link}' if link else message


def _reminder_link(recipient, expired):
    if recipient.sms is not None:
        return ''
    try:
        origin = urlsplit(getattr(settings, 'PUBLIC_ORIGIN', ''))
    except ValueError:
        return ''
    if origin.scheme != 'https' or not origin.hostname or origin.username or origin.password:
        return ''
    params = {'realm': current_realm()}
    if recipient.office is not None and recipient.office.provider in get_config().enabled_providers():
        provider = recipient.office.provider
        params['next'] = 'serviceCenter'
        try:
            route = reverse(f'auth_{provider}')
        except NoReverseMatch:
            route = reverse('auth')
            params['provider'] = provider
    else:
        route = reverse('forgot_password' if expired else 'changePassword')
    return urlunsplit((origin.scheme, origin.netloc, route, urlencode(params), ''))


def deliver_notification_test(recipient):
    message = _with_reminder_link(recipient, '这是管理员发出的测试通知。您的账号和密码状态未发生变化。')
    outcome, _ = _delivery(
        recipient, '账号自助服务 · 通知测试', message,
        expires_at=timezone.now(), test=True,
    )
    return outcome
