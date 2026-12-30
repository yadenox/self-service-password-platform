from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.utils import timezone

from apps.control.audit_models import AuditEvent
from utils.audit_logger import AuditPersistenceError, get_audit_logger
from utils.config.realms import realm_names


class Command(BaseCommand):
    help = "按目录域预演或清理超过保留期的审计事件。"

    def add_arguments(self, parser):
        parser.add_argument("--realm", required=True, help="要处理的目录域")
        parser.add_argument("--days", type=int, help="本次使用的保留天数")
        parser.add_argument("--execute", action="store_true", help="执行清理并记录审计")

    def handle(self, *args, **options):
        if not getattr(settings, "CONTROL_ENABLED", False):
            raise CommandError("管理控制台尚未启用。")
        realm = options["realm"]
        if realm not in realm_names():
            raise CommandError("目录域无效。")
        days = options["days"]
        if days is None:
            days = getattr(settings, "AUDIT_RETENTION_DAYS", 90)
        if type(days) is not int or not 1 <= days <= 3650:
            raise CommandError("保留天数必须为 1 到 3650 之间的整数。")

        cutoff = timezone.now() - timedelta(days=days)
        expired = AuditEvent.objects.filter(realm=realm, created_at__lt=cutoff)
        try:
            if not options["execute"]:
                self.stdout.write(f"{realm} 中有 {expired.count()} 条逾期记录可清理（保留 {days} 天）。")
                return

            with transaction.atomic():
                count, _ = expired.delete()
                get_audit_logger().log_admin_event(
                    "audit_purge", "success", realm=realm, count=count, require_persistence=True,
                )
        except (AuditPersistenceError, DatabaseError):
            raise CommandError("无法处理逾期审计记录。") from None
        self.stdout.write(f"{realm} 中已清理 {count} 条逾期记录（保留 {days} 天）。")
