#!/usr/bin/env python3
"""Run a fixed restart wrapper on behalf of the application over a local socket."""

import argparse
import errno
import fcntl
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path


DEFAULT_SOCKET = '/run/sspp-restart/control.sock'
MAX_FRAME = 1024
CLIENT_TIMEOUT = 1.0
MAX_CLIENTS = 8
_ID = re.compile(r'[0-9a-f]{32}')
_ACTIVE = ('accepted', 'restarting', 'checking')
_TIMEOUTS = {'preflight': 30, 'restart': 90, 'health': 120, 'finish': 15}
_RESULT_REASONS = {'', 'agent_error', 'interrupted', 'shutting_down'} | {
    f'{action}_{suffix}' for action in _TIMEOUTS for suffix in ('failed', 'timeout')
}


class ProtocolError(ValueError):
    pass


def _valid_request_id(request_id, version):
    return (isinstance(request_id, str) and bool(_ID.fullmatch(request_id))
            and type(version) is int and 0 < version <= 2**63 - 1)


def _unique_object(fields):
    value = dict(fields)
    if len(value) != len(fields):
        raise ValueError
    return value


def read_request(client):
    data = bytearray()
    deadline = time.monotonic() + CLIENT_TIMEOUT
    while b'\n' not in data:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProtocolError('request_timeout')
        client.settimeout(remaining)
        try:
            chunk = client.recv(MAX_FRAME + 1 - len(data))
        except socket.timeout:
            raise ProtocolError('request_timeout') from None
        if not chunk:
            raise ProtocolError('invalid_request')
        data.extend(chunk)
        if len(data) > MAX_FRAME or (len(data) == MAX_FRAME and b'\n' not in data):
            raise ProtocolError('request_too_large')
    if data.count(b'\n') != 1 or data[-1] != ord('\n'):
        raise ProtocolError('invalid_request')
    try:
        request = json.loads(data[:-1].decode('utf-8'), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise ProtocolError('invalid_request') from None
    if request == {'action': 'status'}:
        return request
    if (isinstance(request, dict) and set(request) == {'action', 'version', 'id'}
            and request['action'] == 'restart' and _valid_request_id(request['id'], request['version'])):
        return request
    raise ProtocolError('invalid_request')


@dataclass
class Job:
    request_id: str
    version: int
    accepted_at: int
    state: str = 'accepted'
    reason: str = ''


def _load_job(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_size > MAX_FRAME):
            raise ValueError('Invalid restart state file')
        try:
            job = Job(**json.loads(stream.read(MAX_FRAME + 1), object_pairs_hook=_unique_object))
        except (ValueError, TypeError, RecursionError):
            raise ValueError('Invalid restart state file') from None
    if (not _valid_request_id(job.request_id, job.version) or type(job.accepted_at) is not int
            or not 0 <= job.accepted_at <= 2**63 - 1 or job.state not in (*_ACTIVE, 'ready', 'failed')
            or not isinstance(job.reason, str) or job.reason not in _RESULT_REASONS):
        raise ValueError('Invalid restart state file')
    return job


def _save_job(path, job):
    descriptor, temporary = tempfile.mkstemp(prefix='.restart-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(asdict(job), stream, separators=(',', ':'))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


class RestartAgent:
    def __init__(self, mode, command, state_path, *, cooldown=30, delay=1, timeouts=None):
        self.mode = mode
        self.command = tuple(command)
        self.state_path = state_path
        self.cooldown = cooldown
        self.delay = delay
        self.timeouts = _TIMEOUTS if timeouts is None else timeouts
        self._lock = threading.Lock()
        self._log_lock = threading.Lock()
        self._stop = threading.Event()
        self._worker = None
        self._job = _load_job(state_path)
        elapsed = time.time() - self._job.accepted_at if self._job else cooldown
        self._next_allowed = time.monotonic() + min(cooldown, max(0, cooldown - elapsed))

    def _reply(self, *, job=None, state=None, reason=None):
        return {
            'state': state if state is not None else job.state if job else 'idle',
            'id': job.request_id if job else '',
            'version': job.version if job else 0,
            'mode': self.mode,
            'reason': reason if reason is not None else job.reason if job else '',
        }

    def status(self):
        with self._lock:
            return self._reply(job=self._job)

    def busy(self):
        with self._lock:
            return self._reply(job=self._job, state='busy', reason='server_busy')

    def _log(self, event, reply):
        with self._log_lock:
            try:
                print(json.dumps({'event': event, **reply}, separators=(',', ':')), flush=True)
            except OSError:
                pass

    def _accept(self, request, acknowledged):
        with self._lock:
            current = self._job
            if current and request['id'] == current.request_id:
                if request['version'] != current.version:
                    return self._reply(state='failed', reason='id_conflict')
                return self._reply(job=current)
            if self._stop.is_set():
                return self._reply(state='failed', reason='shutting_down')
            if self._worker is not None:
                return self._reply(job=current, state='busy', reason='in_progress')
            if time.monotonic() < self._next_allowed:
                return self._reply(job=current, state='busy', reason='rate_limited')

            job = Job(request['id'], request['version'], int(time.time()))
            try:
                _save_job(self.state_path, job)
            except OSError:
                return self._reply(state='failed', reason='state_unavailable')
            self._job = job
            self._next_allowed = time.monotonic() + self.cooldown
            self._worker = threading.Thread(target=self._execute, args=(job, acknowledged), name='restart-worker')
            try:
                self._worker.start()
            except RuntimeError:
                self._worker = None
                job.state, job.reason = 'failed', 'agent_error'
                self._save_terminal(job)
            return self._reply(job=job)

    def handle(self, client):
        acknowledged = threading.Event()
        restart_requested = False
        with client:
            try:
                request = read_request(client)
                restart_requested = request['action'] == 'restart'
                reply = self._accept(request, acknowledged) if restart_requested else self.status()
            except ProtocolError as error:
                reply = self._reply(state='failed', reason=str(error))
            except OSError:
                return
            try:
                write_reply(client, reply)
            finally:
                acknowledged.set()
            if restart_requested:
                self._log('restart_request', reply)

    def recover(self):
        if self._job and self._job.state in _ACTIVE:
            self._worker = threading.Thread(target=self._complete, args=(self._job, 'interrupted'),
                                            name='restart-recovery')
            self._worker.start()

    def stop(self):
        self._stop.set()
        with self._lock:
            worker = self._worker
        if worker is not None:
            worker.join()

    def _execute(self, job, acknowledged):
        reason = 'agent_error'
        try:
            acknowledged.wait(CLIENT_TIMEOUT + 0.5)
            reason = 'shutting_down' if self._stop.wait(self.delay) else self._run('preflight', job)
            if not reason:
                with self._lock:
                    job.state = 'restarting'
                reason = self._run('restart', job)
            if not reason:
                with self._lock:
                    job.state = 'checking'
                reason = self._run('health', job)
        except Exception:
            reason = 'agent_error'
        finally:
            self._complete(job, reason)

    def _save_terminal(self, job):
        try:
            _save_job(self.state_path, job)
        except OSError:
            self._log('restart_state_write_failed', self._reply(job=job))

    def _complete(self, job, reason):
        if not reason and self._stop.is_set():
            reason = 'shutting_down'
        try:
            finished = self._run('finish', job, job.request_id, 'failed' if reason else 'succeeded')
        except Exception:
            finished = 'finish_failed'
        if finished:
            self._log('restart_finish_failed', self._reply(job=job, state='failed', reason=finished))
        with self._lock:
            if reason or finished:
                job.state, job.reason = 'failed', reason or finished
            else:
                job.state, job.reason = 'ready', ''
            self._save_terminal(job)
            reply = self._reply(job=job)
            self._worker = None
        self._log('restart_result', reply)

    def _run(self, action, job, *arguments):
        if action != 'finish' and self._stop.is_set():
            return 'shutting_down'
        try:
            process = subprocess.Popen(
                (*self.command, action, str(job.version), *arguments),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            return f'{action}_failed'
        deadline = time.monotonic() + self.timeouts[action]
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _terminate(process)
                return f'{action}_timeout'
            if action != 'finish' and self._stop.is_set():
                _terminate(process)
                return 'shutting_down'
            try:
                code = process.wait(timeout=min(remaining, 0.2))
            except subprocess.TimeoutExpired:
                continue
            return '' if code == 0 else f'{action}_failed'


def _terminate(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass


def write_reply(client, reply, *, timeout=CLIENT_TIMEOUT):
    client.settimeout(timeout)
    try:
        client.sendall((json.dumps(reply, separators=(',', ':')) + '\n').encode('ascii'))
    except OSError:
        pass


def serve(listener, agent, shutdown_requested):
    slots = threading.BoundedSemaphore(MAX_CLIENTS)

    def handle(client):
        try:
            agent.handle(client)
        finally:
            slots.release()

    listener.settimeout(0.2)
    with ThreadPoolExecutor(max_workers=MAX_CLIENTS) as pool:
        try:
            while not shutdown_requested():
                try:
                    client, _ = listener.accept()
                except socket.timeout:
                    continue
                if slots.acquire(blocking=False):
                    pool.submit(handle, client)
                else:
                    with client:
                        write_reply(client, agent.busy(), timeout=0.05)
        finally:
            listener.close()
            agent.stop()


def _remove_stale_socket(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
        raise ValueError('Socket path is not an owned Unix socket')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        try:
            probe.connect(str(path))
        except OSError as error:
            if error.errno != errno.ECONNREFUSED:
                raise
        else:
            raise ValueError('The restart socket already has a listener')
    path.unlink()


@contextmanager
def listen(path, gid):
    owner = os.geteuid()
    parent = path.parent
    if (not path.is_absolute() or len(os.fsencode(path)) > 107 or parent.resolve(strict=True) != parent
            or not parent.is_dir()):
        raise ValueError('Use an absolute Unix socket path in a real pre-created directory')
    directory = parent.stat()
    if directory.st_uid != owner or stat.S_IMODE(directory.st_mode) & 0o022:
        raise ValueError('The socket directory must be owned by the service user and protected from writes')
    for ancestor in tuple(parent.parents)[:-1]:
        info = ancestor.stat()
        if (info.st_uid not in (0, owner)
                or info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
            raise ValueError('The socket path crosses an untrusted directory')

    lock_path = path.with_name(path.name + '.lock')
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) & 0o077):
            raise ValueError('Invalid restart socket lock')
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _remove_stale_socket(path)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            previous_umask = os.umask(0o077)
            try:
                listener.bind(str(path))
            finally:
                os.umask(previous_umask)
            created = path.lstat()
            try:
                os.chown(path, owner, gid, follow_symlinks=False)
                path.chmod(0o660)
                listener.listen(MAX_CLIENTS * 2)
                yield listener
            finally:
                try:
                    current = path.lstat()
                    if (current.st_dev, current.st_ino) == (created.st_dev, created.st_ino):
                        path.unlink()
                except FileNotFoundError:
                    pass
    finally:
        os.close(descriptor)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config-file', type=Path)
    parser.add_argument('--socket', type=Path, default=DEFAULT_SOCKET)
    parser.add_argument('--gid', type=int, default=10001)
    parser.add_argument('--mode', choices=('compose', 'systemd'), required=True)
    if '--' in argv:
        separator = argv.index('--')
        options, command = parser.parse_args(argv[:separator]), argv[separator + 1:]
    else:
        options, command = parser.parse_args(argv), []
    if not command or not command[0] or not 0 <= options.gid <= 2**32 - 2:
        parser.error('Provide a valid group ID and a trusted wrapper command after --')
    if os.geteuid() != 0:
        parser.error('The restart agent must run as root')

    def shutdown_handler(_signum, _frame):
        nonlocal shutdown
        shutdown = True

    shutdown = False
    signal.signal(signal.SIGTERM, shutdown_handler)
    signal.signal(signal.SIGINT, shutdown_handler)
    try:
        with listen(options.socket, options.gid) as listener:
            state = options.socket.with_name(options.socket.name + '.state')
            if options.config_file:
                import runpy
                file_agent = runpy.run_path(str(Path(__file__).with_name('file_agent.py')))
                agent = file_agent['FileAgent'](options.config_file, command)
            else:
                agent = RestartAgent(options.mode, command, state)
            agent.recover()
            serve(listener, agent, lambda: shutdown)
    except (OSError, ValueError) as error:
        print(json.dumps({'event': 'restart_agent_start_failed', 'error_type': type(error).__name__}), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
