"""Run an isolated control-plane migration and concurrency check on Linux/WSL.

Run with python -m tests.lab.postgres_control. Docker must already have
the PostgreSQL 16 Alpine image. No host database or network is used.
"""

import os
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import django
import yaml
from cryptography.fernet import Fernet


IMAGE = "public.ecr.aws/docker/library/postgres:16-alpine"
ROOT = Path(__file__).resolve().parents[2]


def docker(*args, **options):
    return subprocess.check_output(["docker", *args], text=True, timeout=30, **options).strip()


@contextmanager
def temporary_postgres(folder):
    socket = folder / "socket"
    socket.mkdir()
    password = secrets.token_urlsafe(36)
    container = docker(
        "run", "--detach", "--rm", "--pull=never", "--network=none",
        "--mount", f"type=bind,src={socket},dst=/var/run/postgresql",
        "--tmpfs", "/var/lib/postgresql/data", "--env", "POSTGRES_PASSWORD",
        IMAGE, "postgres", "-c", "listen_addresses=",
        env={**os.environ, "POSTGRES_PASSWORD": password},
    )
    try:
        # During initdb the entrypoint starts and stops a temporary server.
        for _ in range(100):
            if (socket / ".s.PGSQL.5432").is_socket() and docker(
                "exec", container, "cat", "/proc/1/comm",
            ) == "postgres":
                yield {
                    "engine": "postgresql", "host": str(socket), "port": 5432,
                    "name": "postgres", "user": "postgres", "password": password,
                }
                return
            time.sleep(0.2)
        raise TimeoutError("Temporary PostgreSQL did not become ready")
    finally:
        docker("stop", "--time", "3", container)


def configure(path, database):
    data = yaml.safe_load((ROOT / "conf/config.yaml.example").read_text(encoding="utf-8"))
    data["app"].update(secret_key=secrets.token_urlsafe(48), debug=False)
    data["auth"]["provider"] = "wework"
    data["oauth"]["home_url"] = "https://service.example.invalid"
    data["oauth_providers"]["wework"].update(
        corp_id="lab-corp", agent_id="lab-agent", agent_secret="lab-credential",
    )
    data["ldap"].update(
        host="ldap.example.invalid", login_user="lab-service", login_password=secrets.token_urlsafe(),
    )
    data["cache"]["backend"] = "memory"
    data["control"] = {"enabled": True, "database": database}
    data["approvals"] = {"enabled": True, "operations": ["reset", "unlock"]}
    data["mfa"] = {"totp": {"enabled": True, "fernet_key": Fernet.generate_key().decode("ascii")}}
    data["notifications"]["webhooks"] = {"subscriptions": [{
        "name": "test-queue", "url": "https://events.example.invalid/receive",
        "secret": secrets.token_urlsafe(36), "events": ["approval"],
    }]}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    os.environ.update(
        DJANGO_SETTINGS_MODULE="config.settings", APP_CONFIG_FILE=str(path), APP_ENV="prod",
        APP_REPLICAS="1", GUNICORN_WORKERS="1",
    )
    os.environ.pop("APP_LOGGING_CONFIG_FILE", None)
    django.setup()
    from django.conf import settings

    config = settings.DATABASES["default"]
    if (config["ENGINE"] != "django.db.backends.postgresql" or config["HOST"] != database["host"]
            or not settings.CONTROL_ENABLED or not settings.APPROVALS_ENABLED):
        raise RuntimeError("Expected control and approvals on the temporary database")


def exercise_approval():
    from django.contrib.auth import get_user_model
    from django.core.exceptions import PermissionDenied
    from django.db import connections
    from apps.control.models import ApprovalRequest, AuditEvent, ControlIdentity
    from apps.control.permissions import bootstrap_roles, grant_role, revoke_role
    from apps.password_manager.approvals import (
        _request_approval, approval_ready, consume_approval, decide_approval,
    )

    bootstrap_roles()
    user = get_user_model().objects.create_user(username="lab-reviewer")
    reviewer_id = str(uuid4())
    ControlIdentity.objects.create(user=user, realm="default", stable_id=reviewer_id)
    grant_role(user, "approver", "default")
    reviewer = dict(realm="default", reviewer=user, reviewer_stable_id=reviewer_id)
    key = dict(realm="default", stable_id=str(uuid4()), operation="reset")
    item = _request_approval(username="lab-employee", **key)
    if not decide_approval(item.pk, "approve", **reviewer):
        raise AssertionError("Reviewer could not approve a different employee")
    if approval_ready(item.pk, **{**key, "operation": "unlock"}):
        raise AssertionError("Approval for a different operation was accepted")

    workers = 8
    barrier = Barrier(workers, timeout=15)

    def contend(_):
        try:
            if not approval_ready(item.pk, **key):
                raise AssertionError("Approval not visible to an independent DB session")
            barrier.wait()
            return consume_approval(item.pk, username="lab-employee", **key)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(contend, range(workers)))
    item.refresh_from_db()
    if sum(results) != 1 or item.status != ApprovalRequest.Status.CONSUMED:
        raise AssertionError("Approval must be consumed exactly once")
    revoke_role(user, "approver", "default")
    other = _request_approval("default", str(uuid4()), "unlock", "lab-second")
    try:
        decide_approval(other.pk, "approve", **reviewer)
    except PermissionDenied:
        pass
    else:
        raise AssertionError("Reviewer retained permissions after role revocation")
    events = AuditEvent.objects.filter(realm="default").count()
    if events < 4:
        raise AssertionError("Missing persistent approval audit events")
    print(f"PostgreSQL: {sum(results)}/{workers} consumed, role revocation enforced, {events} audit events")


def exercise_webhooks():
    from django.db import connections
    from apps.control.models import AuditEvent, WebhookDelivery
    from apps.password_manager import webhooks

    expected = set(AuditEvent.objects.filter(kind="approval").values_list("event_id", flat=True))
    queued = set(WebhookDelivery.objects.values_list("event_id", flat=True))
    if not expected or queued != expected:
        raise AssertionError("Committed approval events did not reach the webhook queue")
    barrier = Barrier(4, timeout=15)

    def dispatch(_):
        try:
            barrier.wait()
            webhooks.deliver_webhooks("default", 100)
        finally:
            connections.close_all()

    with patch.object(webhooks, "_post", return_value=204) as post:
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(dispatch, range(4)))
    keys = [call.args[2]["Idempotency-Key"] for call in post.call_args_list]
    if sorted(keys) != sorted(key.hex for key in expected):
        raise AssertionError("Unexpected webhook delivery count or identity")
    if WebhookDelivery.objects.exclude(state="delivered", attempts=1).exists():
        raise AssertionError("Unexpected state after delivery")
    print(f"PostgreSQL: 4 dispatchers, {len(keys)} distinct events delivered once to a test double")


def exercise_totp_recovery():
    from django.db import connections

    from apps.control.factor_models import TotpEnrollment, TotpRecoveryCode
    from apps.password_manager.factors import FactorError, _consume_recovery, issue_totp_recovery

    workers = 8

    def race(operation):
        barrier = Barrier(workers, timeout=15)

        def contest(_):
            try:
                barrier.wait()
                return operation()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(contest, range(workers)))

    issuance_id = str(uuid4())

    def issue():
        try:
            issue_totp_recovery("default", issuance_id)
        except FactorError as error:
            if error.code == "TOTP_RECOVERY_PENDING":
                return False
            raise
        return True

    if sum(race(issue)) != 1:
        raise AssertionError("Concurrent requests must issue at most one recovery code")

    identity = {"realm": "default", "stable_id": str(uuid4())}
    TotpEnrollment.objects.create(**identity, encrypted_secret="fixture-existing-binding", last_time_step=0)
    command = subprocess.run(
        [sys.executable, "-B", "manage.py", "recover_totp", "--realm", identity["realm"],
         "--stable-id", identity["stable_id"], "--confirm"],
        cwd=ROOT, capture_output=True, text=True, check=True, timeout=30,
    )
    token = command.stdout.strip().splitlines()[-1]
    if TotpEnrollment.objects.filter(**identity).exists():
        raise AssertionError("Recovery issuance did not revoke the previous enrollment")
    if sum(race(lambda: _consume_recovery(identity, token))) != 1:
        raise AssertionError("The code issued by the CLI must be consumed by only one database connection")
    if TotpRecoveryCode.objects.get(**identity).code_digest:
        raise AssertionError("Consumed recovery code digest was retained")
    print(f"PostgreSQL: one issuance from {workers} concurrent requests, CLI code consumed once by {workers} connections")


def main():
    with TemporaryDirectory(prefix="sspp-control-", dir="/tmp") as folder:
        with temporary_postgres(Path(folder)) as db:
            configure(Path(folder) / "config.yaml", db)
            from django.core.management import call_command
            from django.db import connections

            try:
                call_command("migrate", interactive=False, verbosity=0)
                call_command("migrate", check_unapplied=True, interactive=False, verbosity=0)
                exercise_approval()
                exercise_webhooks()
                exercise_totp_recovery()
            finally:
                connections.close_all()


if __name__ == "__main__":
    main()
