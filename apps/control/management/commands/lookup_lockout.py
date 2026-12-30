import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.control.lockout_admin import audit_lockout, require_lockout_admin
from apps.control.lockout_ingest import LOCKOUT_KEY_PREFIX, LockoutInputError, read_lockout_file
from utils.config import get_config
from utils.config.realms import current_realm, use_realm


class Command(BaseCommand):
    help = '按控制台代号在授权的本地原始事件文件中查找锁定来源。'
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('file', type=Path)
        parser.add_argument('--realm', required=True, help='日志所属目录域。')
        selector = parser.add_mutually_exclusive_group(required=True)
        selector.add_argument('--account', help='账号代号，至少 16 位。')
        selector.add_argument('--source', help='来源代号，至少 16 位。')
        parser.add_argument('--show-raw', action='store_true', help='在当前终端显示原始调用方和事件记录号。')

    def handle(self, *args, **options):
        realm = options['realm']
        require_lockout_admin('lockout_lookup', realm, local_only=True)
        field = 'account_key' if options['account'] is not None else 'source_key'
        prefix = (options['account'] if options['account'] is not None else options['source']).lower()
        if not LOCKOUT_KEY_PREFIX.fullmatch(prefix):
            audit_lockout('lockout_lookup', 'denied', realm, local_only=True)
            raise CommandError('请输入 16 到 64 位十六进制代号。')

        try:
            with use_realm(realm):
                records = read_lockout_file(options['file'], current_realm(), get_config().get('ldap.type', 'ad'))
        except LockoutInputError as error:
            audit_lockout('lockout_lookup', 'failure', realm, local_only=True)
            raise CommandError(str(error)) from None

        count = 0
        for index, record in enumerate(records, start=1):
            event = record.event
            if not getattr(event, field).startswith(prefix):
                continue
            count += 1
            output = {
                'file_index': index,
                'timestamp': event.occurred_at.isoformat(),
                'source': event.source_key[:16] or None,
            }
            if options['show_raw']:
                output['record_id'] = record.record_id
                output['caller'] = record.caller or None
            self.stdout.write(json.dumps(output, ensure_ascii=True))
        audit_lockout('lockout_lookup', 'success', realm, count, local_only=True)
        if not count:
            self.stderr.write('未找到匹配的锁定事件。')
