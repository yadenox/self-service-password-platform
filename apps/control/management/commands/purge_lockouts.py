from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from apps.control.lockout_admin import DEFAULT_RETENTION_DAYS, audit_lockout, require_lockout_admin, retention_cutoff
from apps.control.lockout_models import LockoutEvent
from utils.config.realms import current_realm, use_realm


class Command(BaseCommand):
    help = '预览或清理指定目录域已超出保留期的锁定事件。'

    def add_arguments(self, parser):
        parser.add_argument('--realm', required=True, help='要清理的目录域。')
        parser.add_argument('--retention-days', type=int, default=DEFAULT_RETENTION_DAYS)
        parser.add_argument('--apply', action='store_true', help='执行清理。省略时只统计条数。')

    def handle(self, *args, **options):
        realm = options['realm']
        days = options['retention_days']
        require_lockout_admin('lockout_purge', realm, days)
        try:
            with use_realm(realm):
                expired = LockoutEvent.objects.filter(realm=current_realm(), occurred_at__lt=retention_cutoff(days))
                if options['apply']:
                    count, _ = expired.delete()
                else:
                    count = expired.count()
        except DatabaseError:
            audit_lockout('lockout_purge', 'failure', realm)
            raise CommandError('无法清理锁定事件，请检查管理数据库。') from None

        if options['apply']:
            audit_lockout('lockout_purge', 'success', realm, count)
            self.stdout.write(f'已清理 {count} 条锁定事件。')
        else:
            self.stdout.write(f'{count} 条锁定事件已超出保留期。')
