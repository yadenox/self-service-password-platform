"""Notify employees after confirmed changes to their verification methods."""

import logging
from functools import partial

from django.conf import settings
from django.db import transaction

from apps.password_manager.notifications import _send_notification, directory_recipients
from apps.password_manager.office_notifications import office_channels
from utils.config import get_config
from utils.config.realms import use_realm
from utils.ldap.factory import LDAPFactory


logger = logging.getLogger(__name__)
_EVENTS = {
    'authenticator_bound': '已绑定验证器。',
    'authenticator_unbound': '已解绑验证器。',
    'passkey_added': '已添加通行密钥。',
    'passkey_removed': '已移除通行密钥。',
    'recovery_codes_generated': '已生成备用恢复码。',
    'contact_bind': '已登记备用联系方式。',
    'contact_update': '已更新备用联系方式。',
    'contact_delete': '已删除备用联系方式。',
}


def _deliver(realm, username, stable_id, event):
    try:
        with use_realm(realm):
            if get_config().get('notifications.security.enabled', False) is not True:
                return
            email_enabled = getattr(settings, 'PASSWORD_OPERATION_NOTIFICATIONS_ENABLED', False)
            try:
                office = office_channels('operation')
            except Exception:
                logger.warning('暂时无法读取安全通知的办公平台配置')
                office = []
            if not email_enabled and not office:
                return

            with LDAPFactory.create_adapter() as adapter:
                identity = adapter.resolve_identity(username)
                if identity['stable_id'] != stable_id:
                    return
                recipients = directory_recipients(adapter, identity['username'], email_enabled, office)
            subject = '安全验证方式变更'
            message = f'您的企业账号{_EVENTS[event]}如非本人操作，请联系 IT 服务台。'
            for recipient in recipients:
                _send_notification('security', recipient, subject, message)
    except Exception:
        logger.warning('暂时无法发送安全验证方式变更通知')


def notify_security_change(grant, event):
    """Schedule delivery after commit without retaining credentials or POST data."""
    try:
        if event not in _EVENTS or get_config().get('notifications.security.enabled', False) is not True:
            return
        realm, username, stable_id = (grant.get(field) for field in ('realm', 'username', 'stable_id'))
        if all(isinstance(value, str) and value for value in (realm, username, stable_id)):
            transaction.on_commit(partial(_deliver, realm, username, stable_id, event), robust=True)
    except Exception:
        logger.warning('暂时无法登记安全验证方式变更通知')
