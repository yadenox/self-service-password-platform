import io
import json
from datetime import datetime, timedelta, timezone
from threading import Event, Thread
from unittest.mock import Mock, patch

from django.core.cache.backends.locmem import LocMemCache
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

from apps.password_manager import expiry_runtime as runtime
from apps.password_manager.expiry_scheduler import FIELD, job_status, run_due, schedule_config
from utils.config import get_config
from utils.config.config_manager import ConfigurationError


class ScheduleConfig:
    def __init__(self, schedule, cache="redis"):
        self.values = {FIELD: schedule, "cache.backend": cache}

    def get(self, field, default=None):
        return self.values.get(field, default)

    def realm_names(self):
        return ["alpha", "beta"]


class ExpirySchedulerTests(SimpleTestCase):
    def test_default_off_and_explicit_scope_and_redis_required(self):
        self.assertFalse(schedule_config(ScheduleConfig({}, cache="memory")).enabled)
        for options, field in (
            ({"enabled": True}, "realms"),
            ({"time": "9:00"}, "time"),
            ({"timezone": "Not/A/Zone"}, "timezone"),
            ({"realms": ["unknown"]}, "realms"),
            ({"enabled": True, "realms": ["alpha"]}, "enabled"),
        ):
            with self.subTest(field=field), self.assertRaises(ConfigurationError) as error:
                schedule_config(ScheduleConfig(options, cache="memory"))
            self.assertEqual(error.exception.field, f"{FIELD}.{field}")

    def test_civil_time_and_one_attempt_per_realm_even_on_error(self):
        schedule = schedule_config(ScheduleConfig({
            "enabled": True, "time": "09:00", "timezone": "Asia/Shanghai", "realms": ["alpha", "beta"],
        }))
        cache = LocMemCache("expiry-scheduler-test", {})
        self.addCleanup(cache.clear)
        send = Mock(side_effect=(RuntimeError("unavailable"), ("succeeded", 2)))
        before = datetime(2026, 12, 27, 0, 59, tzinfo=timezone.utc)
        due = datetime(2026, 12, 27, 1, 0, tzinfo=timezone.utc)
        self.assertEqual(run_due(schedule, cache=cache, send=send, source="compose", now=before), [])
        send.assert_not_called()
        self.assertEqual(run_due(schedule, cache=cache, send=send, source="compose", now=due), ["alpha"])
        self.assertEqual([call.args for call in send.call_args_list], [("alpha",), ("beta",)])
        self.assertEqual(run_due(schedule, cache=cache, send=send, source="systemd", now=due), [])
        self.assertEqual(send.call_count, 2)
        self.assertEqual(cache.get("expiry-schedule:last:alpha")["last_status"], "failed")
        self.assertEqual(cache.get("expiry-schedule:last:beta"), {
            "source": "compose", "last_run_at": due.isoformat(), "last_status": "succeeded", "version": 0, "sent": 2,
        })

    def test_interruption_records_the_result_without_reclaiming_the_slot(self):
        schedule = schedule_config(ScheduleConfig({"enabled": True, "realms": ["alpha", "beta"]}))
        cache = LocMemCache("expiry-interrupted-run-test", {})
        self.addCleanup(cache.clear)
        due = datetime(2026, 12, 27, 1, 0, tzinfo=timezone.utc)
        send = Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            run_due(schedule, cache=cache, send=send, source="compose", now=due)
        send.assert_called_once_with("alpha")
        self.assertEqual(cache.get("expiry-schedule:last:alpha")["last_status"], "interrupted")
        send.reset_mock(side_effect=True)
        send.return_value = ("succeeded", 0)
        run_due(schedule, cache=cache, send=send, source="compose", now=due, should_stop=lambda: True)
        send.assert_not_called()
        run_due(schedule, cache=cache, send=send, source="compose", now=due)
        send.assert_called_once_with("beta")

    def test_running_attempt_requires_its_own_workers_fresh_heartbeat(self):
        cache = LocMemCache("expiry-abandoned-run-test", {})
        self.addCleanup(cache.clear)
        due = datetime(2026, 12, 27, 1, 0, tzinfo=timezone.utc)
        later = due + timedelta(minutes=5)
        key = "expiry-schedule:last:alpha"
        process_key = runtime.attempt_key("scheduler", "compose", "alpha")
        running = runtime.attempt_record("compose", due, "running")
        cache.set_many({key: running, process_key: running})
        runtime.report_worker(cache, "compose", due)
        last, workers, _ = runtime.read_status(cache, "alpha", key, published=0, now=later)
        self.assertEqual((last["last_status"], workers[0]["attempt"]["last_status"]), ("unconfirmed", "unconfirmed"))
        runtime.report_worker(cache, "compose", later)
        last, _, _ = runtime.read_status(cache, "alpha", key, published=0, now=later)
        self.assertEqual(last["last_status"], "running")
        with patch.object(runtime, "_WORKER_ID", "replacement"):
            runtime.report_worker(cache, "compose", later)
        last, workers, _ = runtime.read_status(cache, "alpha", key, published=0, now=later)
        self.assertEqual((last["last_status"], workers[0]["attempt"]["last_status"]), ("unconfirmed", "unconfirmed"))

    def test_external_timer_uses_each_realms_attempt_start_and_keeps_the_daily_slot(self):
        cache = LocMemCache("expiry-timer-attempt-age", {})
        self.addCleanup(cache.clear)
        config = ScheduleConfig({"enabled": True, "realms": ["alpha", "beta"]})
        due = datetime(2026, 12, 27, 1, 0, tzinfo=timezone.utc)
        second_start = due + timedelta(minutes=40)
        key = "expiry-schedule:last:beta"
        command = 'apps.password_manager.management.commands.schedule_expiry'

        def send(realm, **kwargs):
            if realm == 'beta':
                later = second_start + timedelta(minutes=31)
                last, _, [job] = runtime.read_status(cache, 'beta', key, published=0, now=second_start)
                self.assertEqual((last['last_run_at'], last['last_status']), (second_start.isoformat(), 'running'))
                self.assertEqual(job['attempt']['last_status'], 'running')
                runtime.report_external(cache, 'systemd', ('beta',), later, timer=True)
                last, _, [job] = runtime.read_status(cache, 'beta', key, published=0, now=later)
                self.assertEqual((last['last_status'], job['state'], job['attempt']['last_status']),
                                 ('unconfirmed', 'current', 'unconfirmed'))
                self.assertTrue(cache.get('expiry-schedule:slot:beta:2026-12-27'))
            return 'succeeded', 0

        with (patch(f'{command}.get_config', return_value=config), patch(f'{command}.shared_cache', return_value=cache),
              patch(f'{command}.datetime') as clock, patch(f'{command}.execute_reminders', side_effect=send) as execute):
            clock.now.side_effect = (due, due, second_start, due)
            call_command('schedule_expiry', once=True, source='systemd')
            call_command('schedule_expiry', once=True, source='systemd')
        self.assertEqual([call.args[0] for call in execute.call_args_list], ['alpha', 'beta'])
        self.assertEqual(cache.get(key)['last_status'], 'succeeded')

    def test_disabled_cli_reports_status_without_starting_sender(self):
        output = io.StringIO()
        with patch.dict(get_config()._config, {"notifications": {}}), patch(
            "apps.password_manager.management.commands.schedule_expiry.execute_reminders",
        ) as send:
            call_command("schedule_expiry", once=True)
            call_command("schedule_expiry", status=True, stdout=output)
        send.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()), {"default": {
            "enabled": False, "time": "09:00", "timezone": "Asia/Shanghai", "source": None,
            "last_run_at": None, "last_status": None, "next_run_at": None, "sent": None,
            "published_version": 0, "web": None, "workers": [], "external": [],
        }})

    def test_daemon_heartbeat_continues_through_a_long_send_and_stops_on_exit(self):
        start = datetime(2026, 12, 27, 1, 0, tzinfo=timezone.utc)
        later = start + timedelta(seconds=91)
        cache = LocMemCache('expiry-long-send-test', {})
        self.addCleanup(cache.clear)
        stopping, sending = Event(), Event()
        first_report, later_report = Event(), Event()
        threads = []
        reports = []
        unreachable = Mock()
        unreachable.set_many.side_effect = TimeoutError('Redis unavailable')
        cache_failures = [unreachable]

        def new_thread(*args, **kwargs):
            thread = Thread(*args, **kwargs)
            threads.append(thread)
            return thread

        def report(backend, source, now):
            if cache_failures:
                runtime.report_worker(cache_failures.pop(), source, start)
                return
            during_send = sending.is_set()
            runtime.report_worker(backend, source, later if during_send else start)
            (later_report if during_send else first_report).set()

        def send(*args, **kwargs):
            try:
                if first_report.wait(2):
                    sending.set()
                    if later_report.wait(2):
                        reports.append(runtime.read_status(cache, 'alpha', 'expiry-schedule:last:alpha',
                                                           published=3, now=later))
            finally:
                stopping.set()
            return 'succeeded', 0

        command = 'apps.password_manager.management.commands.schedule_expiry'
        settings = ScheduleConfig({'enabled': True, 'realms': ['alpha']})
        with (patch(f'{command}.get_config', return_value=settings), patch(f'{command}.shared_cache', return_value=cache),
              patch(f'{command}.Event', return_value=stopping), patch(f'{command}.Thread', side_effect=new_thread),
              patch(f'{command}.POLL_INTERVAL', 0.01), patch(f'{command}.datetime') as clock,
              patch(f'{command}.report_worker', side_effect=report), patch(f'{command}.execute_reminders', side_effect=send),
              patch.object(runtime, 'get_managed_runtime_version', return_value=3), patch.object(runtime.logger, 'warning') as warning):
            clock.now.return_value = start
            call_command('schedule_expiry', source='compose')
            self.assertEqual(len(threads), 1)
            threads[0].join(2)
        self.assertFalse(threads[0].is_alive())
        warning.assert_called_once_with('无法写入到期提醒运行状态。')
        self.assertEqual(len(reports), 1)
        _, workers, _ = reports[0]
        self.assertEqual((workers[0]['state'], workers[0]['attempt']['last_status']), ('current', 'running'))

    def test_timer_reports_mutual_exclusion_via_the_real_reminder_command_path(self):
        start = datetime(2026, 12, 27, 1, 0, tzinfo=timezone.utc)
        settings = ScheduleConfig({"enabled": True, "realms": ["alpha"]})
        command = 'apps.password_manager.management.commands.schedule_expiry'
        reminder = 'apps.password_manager.management.commands.remind_expiry'
        cache = LocMemCache("expiry-external-timer-test", {})
        self.addCleanup(cache.clear)
        output = io.StringIO()
        with (patch(f'{command}.get_config', return_value=settings), patch(f'{command}.shared_cache', return_value=cache),
              patch(f'{command}.datetime') as clock, patch(f'{reminder}.RedisCache', LocMemCache),
              patch(f'{reminder}.notification_overview', return_value={'enabled_channels': ['email']}),
              patch(f'{reminder}.run_expiry', return_value={'busy': True}) as run,
              patch.object(runtime, 'get_managed_runtime_version', return_value=3)):
            clock.now.return_value = start
            call_command('schedule_expiry', once=True, source='systemd', stdout=output)
            call_command('schedule_expiry', once=True, source='systemd', stdout=output)
        run.assert_called_once_with('alpha', cache=cache)
        self.assertIn('该目录域的提醒任务已在运行。', output.getvalue())
        last, workers, jobs = runtime.read_status(cache, 'alpha', 'expiry-schedule:last:alpha', published=3, now=start)
        self.assertEqual((last['last_status'], last['sent']), ('busy', 0))
        self.assertEqual(workers, [])
        self.assertEqual([(job['source'], job['version'], job['attempt']['last_status']) for job in jobs], [('systemd', 3, 'busy')])
        self.assertFalse(runtime.worker_confirmed(cache, 'systemd', 3, start))

    def test_recent_or_stale_version_confirmation_independent_of_web(self):
        now = datetime.now(timezone.utc)
        cache = LocMemCache("expiry-worker-version-test", {})
        self.addCleanup(cache.clear)
        with patch.object(runtime, 'get_managed_runtime_version', return_value=3):
            runtime.report_worker(cache, 'compose', now - timedelta(seconds=1))
            runtime.report_worker(cache, 'systemd', now - timedelta(minutes=5))
            runtime.report_external(cache, 'cron', ('default',), now - timedelta(days=3))
            runtime.report_external(cache, 'cron', ('branch',), now - timedelta(seconds=1))
        with (patch.object(runtime, 'shared_cache', return_value=cache), patch.object(runtime, 'published_version', return_value=4),
              patch.object(runtime, 'get_managed_runtime_version', return_value=4)):
            status = job_status('default', web=True)
        self.assertEqual(status['web'], {'version': 4, 'state': 'current'})
        self.assertEqual([(row['source'], row['version'], row['state']) for row in status['workers']], [
            ('compose', 3, 'pending'), ('systemd', 3, 'stale'),
        ])
        self.assertEqual([(row['source'], row['version'], row['state']) for row in status['external']], [('cron', 3, 'stale')])
        self.assertTrue(runtime.worker_confirmed(cache, 'compose', 3, now))
        self.assertFalse(runtime.worker_confirmed(cache, 'compose', 4, now))
        self.assertFalse(runtime.worker_confirmed(cache, 'systemd', 3, now))

        with patch('apps.control.management.commands.console_restart.shared_cache', return_value=cache):
            started = (now - timedelta(seconds=2)).isoformat()
            call_command('console_restart', 'confirm_scheduler', '3', 'compose', '--started-after', started)
            with self.assertRaisesMessage(CommandError, '常驻调度器尚未确认已加载目标配置版本。'):
                call_command('console_restart', 'confirm_scheduler', '4', 'compose', '--started-after', started)
            with self.assertRaisesMessage(CommandError, '常驻调度器尚未确认已加载目标配置版本。'):
                call_command('console_restart', 'confirm_scheduler', '3', 'compose', '--started-after', now.isoformat())

    def test_systemd_confirmation_requires_current_invocation_identity(self):
        cache = LocMemCache('expiry-systemd-invocation-test', {})
        self.addCleanup(cache.clear)
        with (patch.object(runtime, 'get_managed_runtime_version', return_value=3),
              patch.dict(runtime.os.environ, {'INVOCATION_ID': 'a' * 32})):
            runtime.report_worker(cache, 'systemd', datetime.now(timezone.utc))
        with patch('apps.control.management.commands.console_restart.shared_cache', return_value=cache):
            call_command('console_restart', 'confirm_scheduler', '3', 'systemd', '--invocation-id', 'a' * 32)
            with self.assertRaisesMessage(CommandError, '常驻调度器尚未确认已加载目标配置版本。'):
                call_command('console_restart', 'confirm_scheduler', '3', 'systemd', '--invocation-id', 'b' * 32)

    def test_external_sender_records_actual_version_and_errors(self):
        cache = LocMemCache("expiry-external-job-test", {})
        self.addCleanup(cache.clear)
        reminder = 'apps.password_manager.management.commands.remind_expiry'
        with (patch(f'{reminder}.caches', {'default': cache}), patch(f'{reminder}.RedisCache', LocMemCache),
              patch(f'{reminder}.execute_reminders', side_effect=CommandError('fixture failure')) as send,
              patch.object(runtime, 'get_managed_runtime_version', return_value=5)):
            with self.assertRaisesMessage(CommandError, 'fixture failure'):
                call_command('remind_expiry', '--send', '--source', 'cron')
        send.assert_called_once()
        _, workers, jobs = runtime.read_status(cache, 'default', 'unused', published=5, now=datetime.now(timezone.utc))
        self.assertEqual(workers, [])
        self.assertEqual([(row['source'], row['version'], row['attempt']['last_status']) for row in jobs], [('cron', 5, 'failed')])

    def test_external_send_attempt_expires_before_the_cron_version_observation(self):
        cache = LocMemCache("expiry-cron-attempt-age", {})
        self.addCleanup(cache.clear)
        started = datetime(2026, 12, 27, 1, 0, tzinfo=timezone.utc)
        reminder = 'apps.password_manager.management.commands.remind_expiry'

        def send(realm, **kwargs):
            for elapsed, expected in ((timedelta(minutes=15), 'running'), (timedelta(hours=1), 'unconfirmed'),
                                      (timedelta(hours=47), 'unconfirmed')):
                with self.subTest(elapsed=elapsed):
                    _, _, [job] = runtime.read_status(cache, realm, 'unused', published=5, now=started + elapsed)
                    self.assertEqual((job['state'], job['attempt']['last_status']), ('current', expected))
            self.assertEqual(cache.get(runtime.attempt_key('external', 'cron', realm))['last_status'], 'running')
            return 'succeeded', 0

        with (patch(f'{reminder}.caches', {'default': cache}), patch(f'{reminder}.RedisCache', LocMemCache),
              patch(f'{reminder}.datetime') as clock, patch(f'{reminder}.execute_reminders', side_effect=send),
              patch.object(runtime, 'get_managed_runtime_version', return_value=5)):
            clock.now.side_effect = (started, started + timedelta(hours=1))
            call_command('remind_expiry', '--send', '--source', 'cron')
        _, _, [job] = runtime.read_status(cache, 'default', 'unused', published=5, now=started + timedelta(hours=1))
        self.assertEqual(job['attempt']['last_status'], 'succeeded')
