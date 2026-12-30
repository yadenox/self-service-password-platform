import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

if sys.platform.startswith('linux'):
    from deploy.restart import agent
else:
    agent = None


_WRAPPER = """\
import json
import sys
import time
from pathlib import Path

activity, controls, *arguments = sys.argv[1:]
with open(activity, 'a', encoding='utf-8') as stream:
    stream.write(json.dumps(arguments) + '\\n')
if Path(controls).exists():
    action, behavior = Path(controls).read_text(encoding='utf-8').split(':')
    if arguments[0] == action:
        if behavior == 'sleep':
            time.sleep(30)
        else:
            print('synthetic private wrapper output')
            print('synthetic private wrapper error', file=sys.stderr)
            sys.exit(1)
"""
_FIRST_ID = 'a' * 32
_SECOND_ID = 'b' * 32


@skipUnless(agent is not None, 'Linux Unix sockets required')
class RestartAgentTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix='sspp-restart-')
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.path = self.folder / 'control.sock'
        self.state_path = self.folder / 'control.sock.state'
        self.control = self.folder / 'controls'
        self.activity = self.folder / 'actions'
        script = self.folder / 'wrapper.py'
        script.write_text(_WRAPPER, encoding='utf-8')
        self.command = (sys.executable, str(script), str(self.activity), str(self.control))
        self._running = None
        self.addCleanup(self.stop)
        self.log = self.enterContext(patch.object(agent.RestartAgent, '_log', autospec=True))

    def start(self, **options):
        manager = agent.listen(self.path, os.getegid())
        listener = manager.__enter__()
        try:
            broker = agent.RestartAgent('compose', self.command, self.state_path, **options)
            broker.recover()
        except BaseException:
            manager.__exit__(*sys.exc_info())
            raise
        shutdown = threading.Event()
        thread = threading.Thread(target=agent.serve, args=(listener, broker, shutdown.is_set), daemon=True)
        self._running = (manager, shutdown, thread)
        thread.start()

    def stop(self):
        if self._running is not None:
            manager, shutdown, thread = self._running
            self._running = None
            shutdown.set()
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive(), 'Agent shutdown did not finish')
            manager.__exit__(None, None, None)

    def request(self, data):
        if not isinstance(data, bytes):
            data = (json.dumps(data) + '\n').encode()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3)
            client.connect(str(self.path))
            client.sendall(data)
            with client.makefile('rb') as stream:
                return json.loads(stream.readline(2048))

    def status(self):
        return self.request({'action': 'status'})

    def restart(self, request_id=_FIRST_ID, version=11):
        return self.request({'action': 'restart', 'id': request_id, 'version': version})

    def actions(self):
        if self.activity.exists():
            return [json.loads(line) for line in self.activity.read_text(encoding='utf-8').splitlines()]
        return []

    def wait_for(self, condition, *, deadline=4):
        until = time.monotonic() + deadline
        while time.monotonic() < until:
            value = condition()
            if value:
                return value
            time.sleep(0.02)
        self.fail('Condition did not become true')

    def wait_state(self, expected):
        def match():
            reply = self.status()
            return reply if reply['state'] == expected else None

        return self.wait_for(match)

    def test_fixed_argv_order_acceptance_and_idempotency(self):
        self.start(delay=0.2)
        self.assertEqual(self.status(), {'state': 'idle', 'id': '', 'version': 0, 'mode': 'compose', 'reason': ''})
        self.assertEqual(self.restart()['state'], 'accepted')
        self.assertEqual(self.actions(), [])
        self.assertEqual(self.restart()['id'], _FIRST_ID)
        busy = self.restart(_SECOND_ID, 12)
        self.assertEqual((busy['state'], busy['reason'], busy['id'], busy['version']),
                         ('busy', 'in_progress', _FIRST_ID, 11))
        self.wait_state('ready')
        self.assertEqual(self.actions(), [
            ['preflight', '11'], ['restart', '11'], ['health', '11'], ['finish', '11', _FIRST_ID, 'succeeded'],
        ])
        self.assertEqual(self.restart()['state'], 'ready')
        self.assertEqual(self.restart(_SECOND_ID, 12)['reason'], 'rate_limited')
        self.assertEqual(self.restart(_FIRST_ID, 12)['reason'], 'id_conflict')
        self.assertEqual(stat.S_IMODE(self.state_path.stat().st_mode), 0o600)
        self.stop()
        self.assertFalse(self.path.exists())
        self.start(delay=0)
        self.assertEqual(self.restart()['state'], 'ready')
        self.assertEqual(len(self.actions()), 4)

    def test_rejects_untrusted_payloads_without_running_the_wrapper(self):
        self.start()
        frames = (
            b'{"action":"status","action":"status"}\n',
            b'{"action":"status","service":"external"}\n',
            b'{"action":"status"}\n{"action":"status"}\n',
            b'{"action":"status","path":"/opt"}\n',
            b'{"action":"restart","version":true,"id":"' + _FIRST_ID.encode() + b'"}\n',
            b'{"action":"restart","version":1.0,"id":"' + _FIRST_ID.encode() + b'"}\n',
            b'{"action":"restart","version":1,"id":"' + _FIRST_ID.upper().encode() + b'"}\n',
            b'{"action":"restart","version":1,"id":"' + _FIRST_ID.encode() + b'","commands":["sh"]}\n',
            b'\xff\n',
        )
        for frame in frames:
            with self.subTest(frame=frame):
                self.assertEqual(self.request(frame)['reason'], 'invalid_request')
        self.assertEqual(self.request(b' ' * agent.MAX_FRAME + b'\n')['reason'], 'request_too_large')
        self.assertEqual(self.status()['state'], 'idle')
        self.assertEqual(self.actions(), [])

    def test_two_concurrent_requests_start_one_wrapper(self):
        self.start(delay=0.1)
        barrier = threading.Barrier(2, timeout=3)

        def submit(request_id):
            barrier.wait()
            return self.restart(request_id)

        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(submit, _FIRST_ID)
            second = workers.submit(submit, _SECOND_ID)
            replies = sorted((first.result(), second.result()), key=lambda item: item['state'])
        self.assertEqual([item['state'] for item in replies], ['accepted', 'busy'])
        self.assertEqual(replies[0]['id'], replies[1]['id'])
        self.wait_state('ready')
        self.assertEqual(self.actions().count(['restart', '11']), 1)

    def test_absolute_read_deadline_does_not_block_another_client(self):
        self.start()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as slow:
            slow.settimeout(3)
            slow.connect(str(self.path))
            slow.sendall(b'{')
            self.assertEqual(self.status()['state'], 'idle')
            with slow.makefile('rb') as stream:
                self.assertEqual(json.loads(stream.readline())['reason'], 'request_timeout')
        self.assertEqual(self.actions(), [])

    def test_preflight_failure_runs_only_failed_finish(self):
        self.control.write_text('preflight:error', encoding='utf-8')
        self.start(delay=0)
        self.assertEqual(self.restart()['state'], 'accepted')
        reply = self.wait_state('failed')
        self.assertEqual(reply['reason'], 'preflight_failed')
        self.assertEqual(self.actions(), [['preflight', '11'], ['finish', '11', _FIRST_ID, 'failed']])
        self.assertNotIn('synthetic private wrapper', str(self.log.call_args_list))

    def test_health_timeout_never_reports_ready(self):
        self.control.write_text('health:sleep', encoding='utf-8')
        self.start(delay=0, cooldown=0, timeouts={**agent._TIMEOUTS, 'health': 0.3})
        self.restart()
        self.assertEqual(self.wait_state('failed')['reason'], 'health_timeout')
        self.assertEqual(self.actions()[-1], ['finish', '11', _FIRST_ID, 'failed'])

    def test_finish_failure_never_reports_ready(self):
        self.control.write_text('finish:error', encoding='utf-8')
        self.start(delay=0)
        self.assertEqual(self.restart(_SECOND_ID, 12)['state'], 'accepted')
        self.assertEqual(self.wait_state('failed')['reason'], 'finish_failed')

    def test_interrupted_accepted_request_is_finished_without_restarting(self):
        agent._save_job(self.state_path, agent.Job(_FIRST_ID, 11, int(time.time()), state='checking'))
        self.start(delay=0)
        self.assertEqual(self.wait_state('failed')['reason'], 'interrupted')
        self.assertEqual(self.restart()['reason'], 'interrupted')
        self.assertEqual(self.actions(), [['finish', '11', _FIRST_ID, 'failed']])

    def test_stale_socket_is_replaced_and_live_agent_is_exclusive(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
            stale.bind(str(self.path))
        self.start()
        self.assertEqual(self.status()['state'], 'idle')
        info = self.path.stat()
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o660)
        self.assertEqual((info.st_uid, info.st_gid), (os.geteuid(), os.getegid()))
        with self.assertRaises(BlockingIOError), agent.listen(self.path, os.getegid()):
            self.fail('A second agent acquired the socket')
        self.assertEqual(self.status()['state'], 'idle')

    def test_socket_does_not_replace_a_regular_file_or_allow_writable_parent(self):
        self.path.write_text('preserve this file', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'not an owned Unix socket'), agent.listen(self.path, os.getegid()):
            self.fail('A regular file was overwritten')
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'preserve this file')
        self.folder.chmod(0o770)
        with self.assertRaisesRegex(ValueError, 'protected from writes'), agent.listen(self.path, os.getegid()):
            self.fail('An insecure socket directory was used')

    @skipUnless(hasattr(os, 'geteuid') and os.geteuid() == 0, 'Root CLI required')
    def test_cli_sigterm_finishes_failed_and_keeps_parent_directory(self):
        self.control.write_text('restart:sleep', encoding='utf-8')
        command = (sys.executable, str(Path(agent.__file__).resolve()), '--socket', str(self.path),
                   '--gid', '10001', '--mode', 'systemd', '--', *self.command)
        inode = self.folder.stat().st_ino
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            try:
                def running():
                    try:
                        return self.status()['state'] == 'idle'
                    except OSError:
                        return False

                self.wait_for(running)
                reply = self.restart()
                self.assertEqual((reply['state'], reply['mode']), ('accepted', 'systemd'))
                self.assertEqual(self.path.stat().st_gid, 10001)
                self.wait_for(lambda: ['restart', '11'] in self.actions())
                process.send_signal(signal.SIGTERM)
                output, error = process.communicate(timeout=5)
            finally:
                if process.poll() is None:
                    process.kill()
            self.assertEqual(process.returncode, 0, error)
        messages = [json.loads(line) for line in output.splitlines()]
        self.assertEqual(messages[-1]['reason'], 'shutting_down')
        self.assertEqual(self.actions()[-1], ['finish', '11', _FIRST_ID, 'failed'])
        self.assertFalse(self.path.exists())
        self.assertEqual(self.folder.stat().st_ino, inode)
