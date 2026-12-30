"""Run with `python -m tests.lab.redis_concurrency` on Linux or WSL.

Put redis-server on PATH and install the application's Python dependencies.
The lab uses a fresh Redis process bound to a private Unix socket.
"""

import multiprocessing
import os
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


WORKERS = 8
ATTEMPT_LIMIT = 3
USERNAME = "redis-lab-employee"
RATE_KEY = "redis-lab-shared-attempts"


@contextmanager
def redis_socket():
    with TemporaryDirectory(prefix="sspp-redis-lab-", dir="/tmp") as directory:
        socket_path = Path(directory) / "cache.sock"
        log = Path(directory) / "redis.log"
        with log.open("wb") as output:
            process = subprocess.Popen(
                [
                    "redis-server", "--port", "0", "--unixsocket", str(socket_path),
                    "--unixsocketperm", "700", "--save", "", "--appendonly", "no",
                    "--daemonize", "no",
                ],
                cwd=directory,
                stdout=output,
                stderr=subprocess.STDOUT,
            )

        try:
            deadline = time.monotonic() + 10
            while process.poll() is None and time.monotonic() < deadline:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                    connection.settimeout(0.5)
                    try:
                        connection.connect(str(socket_path))
                    except (FileNotFoundError, ConnectionRefusedError, TimeoutError):
                        time.sleep(0.05)
                    else:
                        break
            else:
                raise RuntimeError(f"Redis did not become ready:\n{log.read_text(errors='replace')}")
            yield socket_path
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


@contextmanager
def django_with_redis(socket_path):
    os.environ["DJANGO_SETTINGS_MODULE"] = "tests.settings"
    import django
    from django.test import override_settings

    django.setup()
    with override_settings(CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": f"unix://{socket_path}",
        },
    }):
        yield


def create_grant():
    from django.contrib.sessions.backends.cache import SessionStore
    from django.http import HttpRequest

    from apps.password_manager.response_handler import SessionManager

    request = HttpRequest()
    request.session = SessionStore()
    SessionManager.bind_oauth_identity(request, USERNAME, "redis-lab-object", "redis-lab-oauth-user", {})
    request.session.save()
    grant = SessionManager.get_authorization(request)
    if not grant:
        raise RuntimeError("The lab could not create an authorization")
    return request.session.session_key, grant["code"]


def contend(socket_path, session_key, code, barrier, results):
    with django_with_redis(socket_path):
        from django.contrib.sessions.backends.cache import SessionStore
        from django.http import HttpRequest

        from apps.password_manager.response_handler import SessionManager
        from utils.rate_limiter import RateLimiter

        request = HttpRequest()
        request.session = SessionStore(session_key=session_key)
        available = SessionManager.verify_auth_code(request, USERNAME, code)
        barrier.wait(timeout=20)
        consumed = SessionManager.consume_authorization(request, USERNAME, code)
        barrier.wait(timeout=20)
        allowed, _, _ = RateLimiter().check_rate_limit(RATE_KEY, max_attempts=ATTEMPT_LIMIT, window_seconds=60)
        results.put((available, consumed, allowed))


def run_workers(socket_path, session_key, code):
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(WORKERS)
    results = context.Queue()
    workers = []
    try:
        for _ in range(WORKERS):
            process = context.Process(target=contend, args=(socket_path, session_key, code, barrier, results))
            process.start()
            workers.append(process)

        deadline = time.monotonic() + 45
        for process in workers:
            process.join(timeout=max(0, deadline - time.monotonic()))
        exit_codes = [process.exitcode for process in workers]
        if any(code != 0 for code in exit_codes):
            raise RuntimeError(f"Redis lab workers did not complete successfully (exit codes {exit_codes})")

        return [results.get(timeout=1) for _ in workers]
    finally:
        for process in workers:
            if process.is_alive():
                process.terminate()
        for process in workers:
            process.join(timeout=2)
            if process.is_alive():
                process.kill()
                process.join()
            process.close()
        results.close()
        results.join_thread()


def main():
    with redis_socket() as socket_path:
        with django_with_redis(socket_path):
            session_key, code = create_grant()
        outcomes = run_workers(socket_path, session_key, code)

    available, consumed, allowed = map(sum, zip(*outcomes))
    report = f"Authorization reads: {available}/{WORKERS}. Consumed: {consumed}. Rate limit allowed: {allowed}/{WORKERS}."
    if (available, consumed, allowed) != (WORKERS, 1, ATTEMPT_LIMIT):
        raise SystemExit(f"Redis concurrency check failed. {report}")
    print(report)


if __name__ == "__main__":
    main()
