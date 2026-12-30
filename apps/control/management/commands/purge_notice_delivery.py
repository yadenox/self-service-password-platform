from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.control.notice_delivery_models import NoticeDelivery, NoticeRun
from utils.audit_logger import AuditPersistenceError, get_audit_logger
from utils.config.realms import realm_names


class Command(BaseCommand):
    help = '按目录域预演或清理超过保留期的通知记录和任务汇总。'

    def add_arguments(self, parser):
        parser.add_argument('--realm', required=True, help='要处理的目录域。')
        parser.add_argument('--days', type=int, help='此次使用的保留天数。')
        parser.add_argument('--execute', action='store_true', help='执行清理并记录审计。')

    def handle(self, *args, **options):
        if not getattr(settings, 'CONTROL_ENABLED', False):
            raise CommandError('管理控制台尚未启用。')
        realm = options['realm']
        if realm not in realm_names():
            raise CommandError('目录域无效。')
        days = options['days'] if options['days'] is not None else getattr(settings, 'AUDIT_RETENTION_DAYS', 90)
        if type(days) is not int or not 1 <= days <= 3650:
            raise CommandError('保留天数必须为 1 到 3650 之间的整数。')

        cutoff = timezone.now() - timedelta(days=days)
        deliveries = NoticeDelivery.objects.filter(
            Q(expires_at__isnull=True) | Q(expires_at__lt=cutoff), realm=realm, updated_at__lt=cutoff,
        )
        runs = NoticeRun.objects.filter(realm=realm).filter(
            Q(finished_at__lt=cutoff) | Q(finished_at__isnull=True, started_at__lt=cutoff),
        ).exclude(deliveries__updated_at__gte=cutoff)
        try:
            if not options['execute']:
                self.stdout.write(f'可清理 {deliveries.count()} 条通知记录和 {runs.count()} 条任务汇总。')
                return
            with transaction.atomic():
                delivery_count, _ = deliveries.delete()
                run_count, _ = runs.delete()
                get_audit_logger().log_admin_event(
                    'notice_purge', 'success', realm=realm, count=delivery_count + run_count,
                    require_persistence=True,
                )
        except (AuditPersistenceError, DatabaseError):
            raise CommandError('无法处理逾期通知记录。') from None
        self.stdout.write(f'已清理 {delivery_count} 条通知记录和 {run_count} 条任务汇总。')
