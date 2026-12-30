import io
from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.apps import apps
from django.core.management import CommandError, call_command
from django.db import DatabaseError, connection
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.control.approval_models import ApprovalRequest
from apps.control.audit_models import AuditEvent
from apps.control.webhook_models import WebhookDelivery
from apps.password_manager import webhooks
from utils.config import get_config


@override_settings(CONTROL_ENABLED=True, AUDIT_RETENTION_DAYS=30)
class RetentionTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(get_config()._config, {"realms": {"alpha": {}, "beta": {}}}))
        self.now = timezone.now()
        self.expired = self.now - timedelta(days=31)
        self.recent = self.now - timedelta(days=1)

    def _approval(self, *, realm="alpha", expires_at=None, status="consumed", **timestamps):
        record = ApprovalRequest.objects.create(
            realm=realm, requester="fixture-employee", stable_id=uuid4().hex,
            operation="reset", status=status, expires_at=expires_at or self.expired, **timestamps,
        )
        ApprovalRequest.objects.filter(pk=record.pk).update(created_at=self.expired - timedelta(days=1))
        return record.pk

    def _delivery(self, *, realm="alpha", finished_at=None, state="delivered", **overrides):
        fields = {
            "realm": realm, "subscription": "archive", "endpoint_hash": "0" * 64,
            "event_id": uuid4(), "event_type": "ldap_operation", "occurred_at": self.expired,
            "state": state, "next_attempt_at": self.expired, "finished_at": finished_at,
        }
        fields.update(overrides)
        return WebhookDelivery.objects.create(**fields)

    def test_approvals_preview_and_delete_use_realm_expiry_and_activity(self):
        self._approval(status="approved", decided_at=self.expired)
        self._approval(status="pending")
        self._approval(status="consumed", consumed_at=self.expired)
        keep = {
            self._approval(status="approved", expires_at=self.now + timedelta(days=1)),
            self._approval(status="pending", expires_at=self.recent),
            self._approval(realm="beta", status="consumed", consumed_at=self.expired),
            self._approval(status="denied", decided_at=self.recent),
            self._approval(status="consumed", consumed_at=self.recent),
        }
        output = io.StringIO()
        call_command("purge_approvals", realm="alpha", stdout=output)
        self.assertIn("3 条", output.getvalue())
        self.assertEqual(ApprovalRequest.objects.count(), len(keep) + 3)
        self.assertFalse(AuditEvent.objects.exists())

        call_command("purge_approvals", realm="alpha", execute=True, stdout=io.StringIO())
        self.assertEqual(set(ApprovalRequest.objects.values_list("pk", flat=True)), keep)
        record = AuditEvent.objects.get(kind="admin", realm="alpha")
        self.assertEqual(record.data, {"operation": "approval_purge", "status": "success", "count": 3})
        self.assertNotIn("fixture-employee", str(record.data))

    def test_webhooks_preview_and_delete_use_finish_time_and_terminal_state(self):
        for state in ("delivered", "failed", "discarded"):
            self._delivery(state=state, finished_at=self.expired)
        keep = {
            self._delivery(realm="beta", finished_at=self.expired).pk,
            self._delivery(state="pending").pk,
            self._delivery(state="pending", attempts=2, next_attempt_at=self.now + timedelta(minutes=2)).pk,
            self._delivery(state="pending", finished_at=self.expired).pk,
            self._delivery(state="failed", finished_at=self.recent).pk,
            self._delivery(state="discarded").pk,
        }
        output = io.StringIO()
        call_command("purge_webhooks", realm="alpha", stdout=output)
        self.assertIn("3 条", output.getvalue())
        self.assertEqual(WebhookDelivery.objects.count(), len(keep) + 3)
        self.assertFalse(AuditEvent.objects.exists())

        call_command("purge_webhooks", realm="alpha", execute=True, stdout=io.StringIO())
        self.assertEqual(set(WebhookDelivery.objects.values_list("pk", flat=True)), keep)
        self.assertEqual(
            AuditEvent.objects.get(kind="admin", realm="alpha").data,
            {"operation": "webhook_purge", "status": "success", "count": 3},
        )

    def test_audit_failure_rolls_back_both_retention_commands(self):
        approval = self._approval()
        delivery = self._delivery(finished_at=self.expired)
        with patch.object(AuditEvent.objects, "create", side_effect=DatabaseError):
            for command in ("purge_approvals", "purge_webhooks"):
                with self.subTest(command=command), self.assertRaises(CommandError):
                    call_command(command, realm="alpha", execute=True)
        self.assertTrue(ApprovalRequest.objects.filter(pk=approval).exists())
        self.assertTrue(WebhookDelivery.objects.filter(pk=delivery.pk).exists())

    def test_audit_cleanup_only_deletes_audit_events(self):
        self._approval()
        self._delivery(finished_at=self.expired)
        old_audit = AuditEvent.objects.create(
            event_id=uuid4(), realm="alpha", kind="ldap_operation", created_at=self.expired,
        )
        call_command("purge_audit", realm="alpha", execute=True, stdout=io.StringIO())
        self.assertFalse(AuditEvent.objects.filter(pk=old_audit.pk).exists())
        self.assertEqual(ApprovalRequest.objects.count(), 1)
        self.assertEqual(WebhookDelivery.objects.count(), 1)

    def test_worker_records_every_terminal_transition_and_leaves_retry_pending(self):
        subscription = webhooks.Subscription("archive", "https://sink.invalid/audit", "s" * 32,
                                             frozenset({"ldap_operation"}))
        kwargs = {"state": "pending", "endpoint_hash": subscription.endpoint_hash}
        discarded = self._delivery(**kwargs, subscription="missing")
        exhausted = self._delivery(**kwargs, attempts=webhooks._MAX_ATTEMPTS)
        delivered = self._delivery(**kwargs)
        failed = self._delivery(**kwargs)
        retry = self._delivery(**kwargs)
        results = {delivered.pk: "sent", failed.pk: "failed", retry.pk: "retry"}
        with patch.object(webhooks, "webhook_subscriptions", return_value={"archive": subscription}), patch.object(
            webhooks, "_send_delivery", side_effect=lambda delivery, _: results[delivery.pk],
        ):
            webhooks.deliver_webhooks("alpha", 10)
        for record, state in (
            (discarded, "discarded"), (exhausted, "failed"), (delivered, "delivered"), (failed, "failed"),
        ):
            record.refresh_from_db()
            self.assertEqual(record.state, state)
            self.assertGreaterEqual(record.finished_at, self.now)
        retry.refresh_from_db()
        self.assertEqual(retry.state, "pending")
        self.assertIsNone(retry.finished_at)

    def test_historical_terminal_deliveries_start_retention_at_migration(self):
        delivered = self._delivery()
        failed = self._delivery(state="failed")
        discarded = self._delivery(state="discarded")
        already_marked = self._delivery(state="failed", finished_at=self.expired)
        pending = self._delivery(state="pending")
        migration = import_module("apps.control.migrations.0002_webhook_finished_at")
        with patch.object(migration.timezone, "now", return_value=self.now):
            migration.mark_completed_deliveries(apps, SimpleNamespace(connection=connection))
        for record in (delivered, failed, discarded):
            record.refresh_from_db()
            self.assertEqual(record.finished_at, self.now)
        already_marked.refresh_from_db()
        self.assertEqual(already_marked.finished_at, self.expired)
        pending.refresh_from_db()
        self.assertIsNone(pending.finished_at)
