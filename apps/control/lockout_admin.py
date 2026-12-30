from datetime import timedelta

from django.conf import settings
from django.core.management.base import CommandError
from django.utils import timezone

from utils.audit_logger import get_audit_logger
from utils.config.realms import realm_names


DEFAULT_RETENTION_DAYS = 30


def audit_lockout(operation, status, realm, count=None, *, local_only=False):
    get_audit_logger().log_admin_event(operation, status, realm=realm, count=count, local_only=local_only)


def require_lockout_admin(operation, realm, days=DEFAULT_RETENTION_DAYS, *, local_only=False):
    if realm not in realm_names():
        raise CommandError('请选择配置中存在的目录域。')
    if not getattr(settings, 'CONTROL_ENABLED', False):
        audit_lockout(operation, 'denied', realm, local_only=local_only)
        raise CommandError('管理控制台尚未启用。')
    if not 1 <= days <= 365:
        audit_lockout(operation, 'denied', realm, local_only=local_only)
        raise CommandError('保留天数必须在 1 到 365 之间。')


def retention_cutoff(days, now=None):
    return (now or timezone.now()) - timedelta(days=days)
