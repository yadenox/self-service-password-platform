import re
from datetime import datetime, timezone

from django.core.management.base import BaseCommand, CommandError

from apps.control import restart
from apps.password_manager.expiry_runtime import SOURCES, parse_timestamp, shared_cache, worker_confirmed


_MESSAGES = {
    'forbidden': '请先启用控制台和配置中心。',
    'version_conflict': '目标版本已变化或无效。请重新核对当前发布版本。',
    'storage_unavailable': '暂时无法读取管理数据库。',
    'invalid_config': '目标版本未通过启动校验。',
    'invalid_request': '重启请求编号或结果无效。',
    'unknown_request': '找不到对应的重启请求审计。',
    'result_conflict': '已记录不同的重启结果。',
    'audit_failed': '无法记录重启审计。',
}


class Command(BaseCommand):
    help = '验证待生效的配置版本，或记录重启代理的执行结果。'
    requires_system_checks = []

    def add_arguments(self, parser):
        actions = parser.add_subparsers(dest='action', required=True)
        preflight = actions.add_parser('preflight')
        preflight.add_argument('version')
        confirm_scheduler = actions.add_parser('confirm_scheduler')
        confirm_scheduler.add_argument('version')
        confirm_scheduler.add_argument('source', choices=SOURCES)
        start = confirm_scheduler.add_mutually_exclusive_group(required=True)
        start.add_argument('--started-after', action='append')
        start.add_argument('--invocation-id')
        finish = actions.add_parser('finish')
        finish.add_argument('version')
        finish.add_argument('request_id')
        finish.add_argument('outcome')

    def handle(self, *args, **options):
        version = str(options['version'])
        if not (options['action'] == 'confirm_scheduler' and version == '0') and not re.fullmatch(r'[1-9][0-9]{0,18}', version):
            raise CommandError(_MESSAGES['version_conflict'])
        if options['action'] == 'confirm_scheduler':
            starts = [parse_timestamp(stamp) for stamp in options['started_after'] or ()]
            invocation_id = options['invocation_id']
            if None in starts or (invocation_id is not None and not re.fullmatch(r'[0-9a-f]{32}', invocation_id)):
                raise CommandError('常驻调度器启动信息无效。')
            if not worker_confirmed(shared_cache(), options['source'], int(version), datetime.now(timezone.utc),
                                    started_after=max(starts, default=None), invocation_id=invocation_id):
                raise CommandError('常驻调度器尚未确认已加载目标配置版本。')
            return
        try:
            if options['action'] == 'preflight':
                restart.preflight(int(version))
                return '目标版本已通过启动校验。'
            restart.finish(int(version), options['request_id'], options['outcome'])
        except restart.RestartRejected as error:
            raise CommandError(_MESSAGES[error.reason]) from None
        return '已记录重启结果。'
