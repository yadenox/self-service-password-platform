import argparse
import io
import logging
import os
import secrets
import signal
import sys
import time
from hashlib import sha256
from pathlib import Path
from threading import Event, Lock
from types import MappingProxyType
from wsgiref.simple_server import ServerHandler, WSGIRequestHandler, WSGIServer, make_server


TOKEN_FILE = Path('/tmp/sspp-setup.token')
TOKEN_LIFETIME = 30 * 60
ATTEMPT_LIMIT = 8
ATTEMPT_WINDOW = 60


class SetupState:
    def __init__(self, token_file=TOKEN_FILE, *, environ=None, lifetime=TOKEN_LIFETIME):
        self.token_file = Path(token_file)
        self.environ = MappingProxyType(dict(os.environ if environ is None else environ))
        self.deadline = time.monotonic() + lifetime
        self._guard = Lock()
        self._attempts = []
        self._authorization = None
        self._finishing = False
        self.finished = False
        self._file_identity = None
        token = secrets.token_urlsafe(32)
        self._token_digest = sha256(token.encode()).digest()
        self._write_token(token)

    def _write_token(self, token):
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(self.token_file, flags, 0o600)
        try:
            info = os.fstat(fd)
            self._file_identity = (info.st_dev, info.st_ino)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'w', encoding='ascii', closefd=False) as stream:
                stream.write(token + '\n')
        except OSError:
            self.close()
            raise
        finally:
            os.close(fd)

    def close(self):
        if self._file_identity is None:
            return
        try:
            info = self.token_file.stat(follow_symlinks=False)
            if (info.st_dev, info.st_ino) == self._file_identity:
                self.token_file.unlink()
        except FileNotFoundError:
            pass
        self._file_identity = None

    @property
    def remaining(self):
        return max(0, self.deadline - time.monotonic())

    def authorize(self, token):
        with self._guard:
            now = time.monotonic()
            if self.finished or self.deadline <= now or self._token_digest is None:
                return None, 0
            self._attempts = [when for when in self._attempts if now - when < ATTEMPT_WINDOW]
            if len(self._attempts) >= ATTEMPT_LIMIT:
                return None, max(1, int(ATTEMPT_WINDOW - now + self._attempts[0]) + 1)
            self._attempts.append(now)
            if not token or len(token) > 128 or not secrets.compare_digest(sha256(token.encode()).digest(), self._token_digest):
                return None, 0
            self.close()
            self._token_digest = None
            self._authorization = secrets.token_urlsafe(32)
            return self._authorization, 0

    def authorized(self, authorization):
        return (not self.finished and self.remaining > 0 and isinstance(authorization, str)
                and self._authorization is not None and secrets.compare_digest(authorization, self._authorization))

    def begin_finish(self, authorization):
        with self._guard:
            if self._finishing or not self.authorized(authorization):
                return False
            self._finishing = True
            return True

    def end_finish(self, *, stop=False):
        with self._guard:
            self._finishing = False
            if stop:
                self.finished = True
                self._authorization = None


class QuietRequestHandler(WSGIRequestHandler):
    def version_string(self):
        return 'SSPP'

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        super().send_error(code)

    def get_stderr(self):
        return io.StringIO()


class SetupServer(WSGIServer):
    timeout = 0.25

    def get_request(self):
        client, address = super().get_request()
        client.settimeout(5)
        return client, address

    def handle_error(self, request, client_address):
        pass


def _port(value):
    try:
        result = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError('端口须为 1 到 65535 的整数') from None
    if not 1 <= result <= 65535:
        raise argparse.ArgumentTypeError('端口须为 1 到 65535 的整数')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='启动独立首次安装向导')
    parser.add_argument('--bind', choices=('127.0.0.1', '0.0.0.0'), default='127.0.0.1', help='监听地址')
    parser.add_argument('--port', type=_port, default=8765, help='HTTP 端口（默认 8765）')
    args = parser.parse_args(argv)

    os.environ['DJANGO_SETTINGS_MODULE'] = 'apps.setup.settings'
    logging.disable(logging.CRITICAL)
    from django.conf import settings
    from django.core.wsgi import get_wsgi_application

    stop = Event()
    prior = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    server_software = ServerHandler.server_software
    try:
        application = get_wsgi_application()
        # wsgiref writes normal response headers independently of HTTP parse errors.
        ServerHandler.server_software = None
        with make_server(args.bind, args.port, application, server_class=SetupServer,
                         handler_class=QuietRequestHandler) as server:
            settings.SETUP_STATE = state = SetupState()
            try:
                print(f'首次安装向导已启动。请打开 http://127.0.0.1:{args.port}/', flush=True)
                print(f'从 {TOKEN_FILE} 读取一次性令牌。', flush=True)
                while not stop.is_set() and not state.finished and state.remaining > 0:
                    server.handle_request()
            finally:
                state.close()
    except FileExistsError:
        print('令牌文件已经存在，请检查是否已有向导正在运行。', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    except OSError:
        print('无法启动或继续运行首次安装向导。', file=sys.stderr)
        return 1
    finally:
        ServerHandler.server_software = server_software
        signal.signal(signal.SIGTERM, prior)
    return 0
