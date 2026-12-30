"""Single-file mode for the restricted restart service. The path and commands are host policy."""
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

LIMIT = 512 * 1024
FRAME = 4 * LIMIT
NAME = re.compile(r'config-\d{8}-\d{6}-[0-9a-f]{12}\.yaml')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic_write(path, data, metadata=None):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            if metadata:
                os.fchown(fd, metadata.st_uid, metadata.st_gid)
                os.fchmod(fd, stat.S_IMODE(metadata.st_mode))
            os.fsync(fd)
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)


def read(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError
        data = stream.read(LIMIT + 1)
        if not data or len(data) > LIMIT:
            raise ValueError
        return data


def check_directory(directory):
    info = directory.stat()
    if info.st_uid or info.st_mode & 0o022:
        raise ValueError


class FileAgent:
    def __init__(self, path, command):
        self.path = path
        if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_file():
            raise ValueError
        for directory in path.parents:
            check_directory(directory)
        self.command = list(command)
        self.folder = path.parent / 'backups'
        self.folder.mkdir(mode=0o700, exist_ok=True)
        info = self.folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o077:
            raise ValueError
        self.lock = threading.Lock()
        self.worker = None
        self.state = self.folder / '.apply.json'
        self.job = json.loads(read(self.state)) if self.state.exists() else {'state': 'idle'}
        self.current()

    def current(self):
        meta = self.path.lstat()
        if meta.st_uid or meta.st_mode & 0o027 or not stat.S_ISREG(meta.st_mode):
            raise ValueError
        return read(self.path)

    def backups(self):
        files = [p for p in self.folder.iterdir() if NAME.fullmatch(p.name) and stat.S_ISREG(p.lstat().st_mode)]
        return sorted(files, key=lambda p: p.stat().st_mtime_ns, reverse=True)

    @staticmethod
    def metadata(path):
        meta = path.with_suffix('.json')
        if meta.exists():
            return json.loads(read(meta))
        return {'name': path.name}

    def backup(self, data, message=None):
        name = time.strftime('config-%Y%m%d-%H%M%S-', time.gmtime()) + uuid.uuid4().hex[:12] + '.yaml'
        atomic_write(self.folder / name, data)
        message = message or {}
        info = dict(name=name, actor=str(message.get('actor', ''))[:150],
                    note=str(message.get('note', ''))[:100], time=time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime()))
        atomic_write((self.folder / name).with_suffix('.json'), json.dumps(info).encode())
        for old in self.backups()[20:]:
            old.with_suffix('.json').unlink(missing_ok=True)
            old.unlink()
        return name

    def remember(self, state, **fields):
        self.job = dict(self.job, state=state, **fields)
        atomic_write(self.state, json.dumps(self.job).encode())

    def step(self, action):
        try:
            return subprocess.run(self.command + [action, '0'], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=135, check=False).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def restart(self):
        return self.step('restart') and self.step('health')

    def apply(self):
        # Allow the HTTP response to leave the worker before stopping the service.
        time.sleep(1)
        try:
            if self.restart():
                with self.lock:
                    if digest(self.current()) == self.job['target']:
                        self.remember('succeeded')
                        return
            self.restore()
        except (OSError, ValueError):
            with self.lock:
                self.remember('failed')

    def restore(self):
        # The startup recovery thread has no apply() caller to record errors.
        try:
            self._restore()
        except (OSError, ValueError, KeyError, TypeError):
            with self.lock:
                self.remember('failed')

    def _restore(self):
        with self.lock:
            job = self.job
            if not NAME.fullmatch(job['backup']):
                raise ValueError
            original = read(self.folder / job['backup'])
            if digest(original) != job['before'] or digest(self.current()) not in (job['target'], job['before']):
                self.remember('conflict')
                return
            self.remember('recovering')
            atomic_write(self.path, original, self.path.stat())
        ok = self.restart()
        with self.lock:
            self.remember('restored' if ok and digest(self.current()) == job['before'] else 'failed')

    def recover(self):
        if self.job['state'] in ('applying', 'recovering'):
            self.worker = threading.Thread(target=self.restore)
            self.worker.start()

    def stop(self):
        if self.worker:
            self.worker.join()

    @staticmethod
    def busy():
        return {'error': 'busy'}

    def process(self, message):
        with self.lock:
            op = message['action']
            if op == 'status':
                return self.job
            data = self.current()
            version = digest(data)
            if op == 'read':
                return {'text': data.decode(), 'revision': version, 'job': self.job,
                        'backups': [self.metadata(p) for p in self.backups()]}
            if op == 'history' and NAME.fullmatch(message['name']):
                return {'text': read(self.folder / message['name']).decode()}
            if op not in ('apply', 'backup') or message['revision'] != version:
                return {'error': 'conflict'}
            if self.job['state'] in ('applying', 'recovering'):
                return self.busy()
            if op == 'backup':
                return {'backup': self.backup(data, message)}
            target = message['text'].encode()
            if not target.strip() or len(target) > LIMIT:
                raise ValueError
            backup = self.backup(data, message)
            self.remember('applying', backup=backup, before=version, target=digest(target),
                          id=uuid.uuid4().hex)
            try:
                if digest(self.current()) != version:
                    self.remember('conflict')
                    return {'error': 'conflict'}
                atomic_write(self.path, target, self.path.stat())
                self.worker = threading.Thread(target=self.apply)
                self.worker.start()
            except (OSError, RuntimeError, ValueError):
                if digest(self.current()) == digest(target):
                    atomic_write(self.path, data, self.path.stat())
                self.remember('failed')
                raise
            return self.job

    def handle(self, client):
        with client:
            client.settimeout(4)
            try:
                with client.makefile('rb') as stream:
                    frame = stream.readline(FRAME + 1)
                if not frame.endswith(b'\n') or len(frame) > FRAME:
                    raise ValueError
                result = self.process(json.loads(frame))
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, RuntimeError):
                result = {'error': 'unavailable'}
            try:
                client.sendall(json.dumps(result, ensure_ascii=False).encode() + b'\n')
            except OSError:
                pass
