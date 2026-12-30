from datetime import datetime, timezone

from django.core.cache import DEFAULT_CACHE_ALIAS, caches
from django.core.cache.backends.redis import RedisCache
from django.core.management.base import BaseCommand, CommandError

from apps.password_manager.expiry_reminders import ReminderScanError, notification_overview, run_expiry
from apps.password_manager.expiry_runtime import SOURCES, attempt_record, report_external
from utils.config.config_manager import ConfigurationError
from utils.config.realms import realm_names


def execute_reminders(realm, *, cache, stdout):
    try:
        if cache is not None and not notification_overview(realm)['enabled_channels']:
            raise CommandError('密码到期提醒尚未启用。')
        if cache is not None and not isinstance(cache, RedisCache):
            raise CommandError('正式发送需要共享 Redis 缓存，以便跨进程互斥和去重。')
        counts = run_expiry(realm, cache=cache)
    except CommandError:
        raise
    except (ReminderScanError, ConfigurationError) as error:
        raise CommandError(str(error)) from None
    except Exception:
        raise CommandError('提醒任务失败，请检查目录查询、共享缓存及发送记录。') from None

    if counts.get('busy'):
        stdout.write('该目录域的提醒任务已在运行。')
        return 'busy', 0
    mode = '发送' if cache is not None else '预演'
    stdout.write(
        f'{mode}完成。扫描 {counts["scanned"]}，符合条件 {counts["eligible"]}，'
        f'已发送 {counts["sent"]}，跳过 {counts["skipped"]}，重复 {counts["duplicates"]}，'
        f'失败 {counts["failed"]}，结果未知 {counts["unknown"]}。'
    )
    for channel, results in counts['channels'].items():
        stdout.write(
            f'{channel} 候选 {results["candidates"]}，选中 {results["selected"]}，'
            f'已发送 {results["sent"]}，失败 {results["failed"]}，结果未知 {results["unknown"]}。'
        )
    return ('failed' if counts['failed'] or counts['unknown'] else 'succeeded'), counts['sent']


class Command(BaseCommand):
    help = '检查员工密码到期和过期情况，默认只预演。'

    def add_arguments(self, parser):
        parser.add_argument('--realm', help='目录域名称。配置多个目录域时必填。')
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--dry-run', action='store_true', help='只统计账号与各渠道候选数量。')
        mode.add_argument('--send', action='store_true', help='通过启用的渠道发送提醒。')
        parser.add_argument('--source', choices=SOURCES, help='记录外部定时作业的来源，须与 --send 一起使用。')

    def handle(self, *args, **options):
        names = realm_names()
        realm = options['realm'] or (names[0] if len(names) == 1 else None)
        if realm not in names:
            raise CommandError('请用 --realm 指定有效的目录域。')
        source = options['source']
        cache = None
        if source and not options['send']:
            raise CommandError('--source 须与 --send 一起使用。')
        if options['send']:
            cache = caches[DEFAULT_CACHE_ALIAS]

        report = source and isinstance(cache, RedisCache)
        started = datetime.now(timezone.utc)
        if report:
            report_external(cache, source, (realm,), started, attempt=attempt_record(source, started, 'running', external=True))
        status, sent = 'failed', None
        try:
            status, sent = execute_reminders(realm, cache=cache, stdout=self.stdout)
        except (KeyboardInterrupt, SystemExit):
            status = 'interrupted'
            raise
        finally:
            if report:
                report_external(cache, source, (realm,), datetime.now(timezone.utc),
                                attempt=attempt_record(source, started, status, sent=sent))
        if status == 'failed':
            raise CommandError('部分账号状态读取或提醒发送失败，或有投递结果未知。')
