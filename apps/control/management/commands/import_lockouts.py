from datetime import timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.utils import timezone

from apps.control.lockout_admin import DEFAULT_RETENTION_DAYS, audit_lockout, require_lockout_admin, retention_cutoff
from apps.control.lockout_ingest import LockoutInputError, read_lockout_file
from apps.control.lockout_models import LockoutEvent
from utils.config import get_config
from utils.config.realms import current_realm, use_realm


class Command(BaseCommand):
    help = '导入指定目录域的锁定事件。命令只读取本地文件和管理数据库。'

    def add_arguments(self, parser):
        parser.add_argument('file', type=Path)
        parser.add_argument('--realm', required=True, help='日志所属目录域。')
        parser.add_argument('--retention-days', type=int, default=DEFAULT_RETENTION_DAYS, help='跳过已超出保留期的事件。')

    def handle(self, *args, **options):
        realm = options['realm']
        days = options['retention_days']
        require_lockout_admin('lockout_import', realm, days)

        with use_realm(realm):
            try:
                records = read_lockout_file(options['file'], current_realm(), get_config().get('ldap.type', 'ad'))
                events = [record.event for record in records]
                now = timezone.now()
                if any(event.occurred_at > now + timedelta(minutes=5) for event in events):
                    raise LockoutInputError('事件时间超前，请核对日志来源的时钟。')
                cutoff = retention_cutoff(days, now)
                imported, duplicates, expired = self._store(events, cutoff)
            except LockoutInputError as error:
                audit_lockout('lockout_import', 'failure', realm)
                raise CommandError(str(error)) from None
            except DatabaseError:
                audit_lockout('lockout_import', 'failure', realm)
                raise CommandError('无法保存锁定事件，请检查管理数据库。') from None

        audit_lockout('lockout_import', 'success', realm, imported)
        self.stdout.write(f'已导入 {imported} 条，重复 {duplicates} 条，已超出保留期 {expired} 条。')

    @staticmethod
    @transaction.atomic
    def _store(events, cutoff):
        imported = duplicates = expired = 0
        for event in events:
            if event.occurred_at < cutoff:
                expired += 1
                continue
            _, created = LockoutEvent.objects.get_or_create(
                realm=event.realm,
                fingerprint=event.fingerprint,
                defaults={
                    'kind': event.kind,
                    'occurred_at': event.occurred_at,
                    'account_key': event.account_key,
                    'source_key': event.source_key,
                },
            )
            if created:
                imported += 1
            else:
                duplicates += 1
        return imported, duplicates, expired
