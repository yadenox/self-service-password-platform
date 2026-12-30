import json
import logging
from datetime import datetime, timezone
from signal import SIGTERM, signal
from threading import Event, Thread

from django.core.management.base import BaseCommand, CommandError

from apps.password_manager.expiry_runtime import SOURCES, report_external, report_worker, shared_cache
from apps.password_manager.expiry_scheduler import job_status, run_due, schedule_config
from apps.password_manager.management.commands.remind_expiry import execute_reminders
from utils.config import get_config
from utils.config.config_manager import ConfigurationError


logger = logging.getLogger(__name__)
POLL_INTERVAL = 15


class Command(BaseCommand):
    help = "按日程运行到期提醒，或查询调度状态。"

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--once", action="store_true", help="检查当前分钟是否到达计划时间。")
        mode.add_argument("--status", action="store_true", help="输出调度状态 JSON。")
        parser.add_argument("--source", choices=SOURCES, default="manual")

    def handle(self, *args, **options):
        config = get_config()
        try:
            schedule = schedule_config(config)
        except ConfigurationError as error:
            raise CommandError(str(error)) from None
        if options["status"]:
            self.stdout.write(json.dumps({realm: job_status(realm) for realm in config.realm_names()}, ensure_ascii=False))
            return

        cache = shared_cache()
        if schedule.enabled and cache is None:
            raise CommandError("正式调度需要共享 Redis 缓存。")
        external = options["once"]
        source = options["source"]
        realms = tuple(config.realm_names())

        def send(realm):
            return execute_reminders(realm, cache=cache, stdout=self.stdout)

        def tick(*, should_stop=None):
            now = datetime.now(timezone.utc)
            if external and cache is not None:
                report_external(cache, source, realms, now, timer=source == "systemd")
            failures = run_due(schedule, cache=cache, send=send, source=source, now=now, external=external,
                               should_stop=should_stop, attempt_clock=lambda: datetime.now(timezone.utc))
            if failures:
                logger.warning("到期提醒调度执行失败，目录域=%s", ",".join(failures))
            return failures

        if external:
            if tick():
                raise CommandError("部分目录域的到期提醒调度失败。")
            return

        stopping = Event()
        previous = signal(SIGTERM, lambda *_args: stopping.set())

        def heartbeat():
            while not stopping.is_set():
                report_worker(cache, source, datetime.now(timezone.utc))
                stopping.wait(POLL_INTERVAL)

        try:
            if cache is not None:
                # A Redis timeout in the final heartbeat must not delay process exit.
                Thread(target=heartbeat, name="expiry-heartbeat", daemon=True).start()
            while not stopping.is_set():
                tick(should_stop=stopping.is_set)
                stopping.wait(POLL_INTERVAL)
        finally:
            stopping.set()
            signal(SIGTERM, previous)
