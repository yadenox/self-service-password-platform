import csv
import io
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.core.management import CommandError, call_command
from django.db import DatabaseError
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.control.audit_models import AuditEvent
from apps.control.permissions import SESSION_COOKIE, SESSION_REALM, SESSION_SALT, bootstrap_roles, grant_role
from utils.audit_logger import AuditLogFormatter, AuditPersistenceError, get_audit_logger
from utils.config import get_config
from utils.config.realms import use_realm


@override_settings(CONTROL_ENABLED=True, AUDIT_RETENTION_DAYS=30)
class AuditTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(get_config()._config, {"realms": {"alpha": {}, "beta": {}}}))
        self.audit = get_audit_logger()

    def _create_event(self, realm, *, created_at=None, kind="ldap_operation", data=None):
        return AuditEvent.objects.create(
            realm=realm, event_id=uuid4(), kind=kind, created_at=created_at or timezone.now(),
            data={"operation": "unlock_account", "status": "success"} if data is None else data,
        )

    def _auditor(self, *, csrf=False):
        bootstrap_roles()
        user = get_user_model().objects.create_user(username="audit-reader")
        grant_role(user, "auditor", "alpha")
        session = SessionStore()
        session[SESSION_KEY] = user._meta.pk.value_to_string(user)
        session[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
        session[HASH_SESSION_KEY] = user.get_session_auth_hash()
        session[SESSION_REALM] = "alpha"
        session.save()
        response = HttpResponse()
        response.set_signed_cookie(SESSION_COOKIE, session.session_key, salt=SESSION_SALT)
        client = Client(enforce_csrf_checks=csrf)
        client.cookies[SESSION_COOKIE] = response.cookies[SESSION_COOKIE].value
        return client

    def test_retains_safe_fields_and_separates_tenants(self):
        with patch("utils.audit_logger._dispatch_webhook") as enqueue:
            with self.captureOnCommitCallbacks(execute=True):
                with use_realm("alpha"):
                    self.audit.log_oauth_success("oidc", "Person", {"token": "raw-provider-token"}, "raw-session")
                    self.audit.log_ldap_operation("reset_password", "person", "failure",
                                                 "raw-password", stable_id="raw-directory-identifier")
                    self.audit.log_approval_event("reset", "approved", username="person",
                                                  stable_id="raw-directory-identifier", reviewer="approval-user")
                    self.audit.log_mfa_event("verified", username="person", stable_id="raw-directory-identifier")
                with use_realm("beta"):
                    self.audit.log_ldap_operation("reset_password", "person", "success",
                                                 stable_id="raw-directory-identifier")
            self.assertEqual(enqueue.call_count, 5)
            for call in enqueue.call_args_list:
                self.assertEqual(set(call.args[0]), {"event", "event_id", "realm", "created_at"})

        oauth = AuditEvent.objects.get(kind="oauth_success")
        ldap = AuditEvent.objects.get(kind="ldap_operation", realm="alpha")
        other = AuditEvent.objects.get(kind="ldap_operation", realm="beta")
        approval = AuditEvent.objects.get(kind="approval")
        mfa = AuditEvent.objects.get(kind="mfa")
        self.assertEqual(oauth.data, {"provider": "oidc", "status": "success"})
        self.assertEqual(oauth.actor_id, ldap.actor_id)
        self.assertEqual(approval.target_id, ldap.target_id)
        self.assertEqual(mfa.actor_id, ldap.actor_id)
        self.assertNotEqual(ldap.actor_id, other.actor_id)
        self.assertNotEqual(ldap.target_id, other.target_id)
        self.assertEqual(approval.data["status"], "approved")
        self.assertEqual(mfa.data["status"], "verified")
        rows = str(list(AuditEvent.objects.values()))
        for secret in ("Person", "raw-provider-token", "raw-session", "raw-password",
                       "raw-directory-identifier", "approval-user"):
            self.assertNotIn(secret, rows)

    @override_settings(CONTROL_ENABLED=False)
    def test_disabled_keeps_stream_logging_without_database_writes(self):
        with self.assertLogs("audit", level="WARNING") as logs:
            self.audit.log_oauth_failure("ding", "INVALID_STATE")
        self.assertFalse(AuditEvent.objects.exists())
        self.assertIn('"reason": "INVALID_STATE"', logs.output[0])

    def test_database_failure_keeps_stream_for_operations_and_blocks_required_writes(self):
        with patch.object(AuditEvent.objects, "create", side_effect=DatabaseError("raw database detail")):
            with self.assertLogs("audit", level="WARNING") as logs:
                self.audit.log_oauth_failure("ding", "INVALID_STATE")
                with self.assertRaises(AuditPersistenceError):
                    self.audit.log_admin_event("audit_export", "success", require_persistence=True)
        self.assertIn('"event": "oauth_failure"', "\n".join(logs.output))
        self.assertNotIn("raw database detail", "\n".join(logs.output))
        self.assertNotIn('"operation": "audit_export"', "\n".join(logs.output))
        self.assertEqual(AuditEvent.objects.count(), 0)

    def test_stream_preserves_audited_counts_and_redacts_arbitrary_records(self):
        with self.assertLogs("audit", level="INFO") as logs:
            self.audit.log_admin_event("lockout_lookup", "success", count=12345678, local_only=True)
            self.audit.logger.warning("query password=raw-password")

        formatter = AuditLogFormatter()
        self.assertIn('"count": 12345678', formatter.format(logs.records[0]))
        self.assertNotIn("raw-password", formatter.format(logs.records[1]))
        self.assertFalse(AuditEvent.objects.exists())

    def test_filtered_pagination_and_realm_isolation(self):
        reader = self._auditor()
        now = timezone.now()
        AuditEvent.objects.bulk_create([
            AuditEvent(event_id=uuid4(), realm="alpha", created_at=now, kind="ldap_operation",
                       data={"operation": "change_password", "status": "failure"})
            for _ in range(51)
        ])
        self._create_event("alpha")
        foreign = self._create_event("beta", data={"status": "failure"})
        url = reverse("console_audit")
        response = reader.get(url, {"realm": "beta", "kind": "ldap_operation", "status": "failure", "page": 2})
        self.assertEqual(response.status_code, 200)
        page = response.context["page"]
        self.assertEqual(page.paginator.count, 51)
        self.assertEqual(len(page.object_list), 1)
        self.assertNotContains(response, foreign.event_id.hex)
        self.assertContains(response, "目录操作")
        self.assertContains(response, "修改密码")
        self.assertContains(response, "<code>change_password</code>", html=True)
        self.assertContains(response, "<code>failure</code>", html=True)

        self.assertEqual(reader.get(url, {"since": "2026-01-02", "until": "2026-01-01"}).status_code, 400)
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_export_is_audited_and_protects_csv_cells(self):
        reader = self._auditor(csrf=True)
        target = self._create_event("alpha", data={"status": "success", "reason": "  =1+1", "otp": "raw-code"})
        foreign = self._create_event("beta")
        url = reverse("console_audit_export")
        self.assertEqual(reader.get(url).status_code, 405)
        self.assertEqual(reader.post(url).status_code, 403)
        self.assertEqual(reader.get(reverse("console_audit")).status_code, 200)
        token = reader.cookies[settings.CSRF_COOKIE_NAME].value
        response = reader.post(url, {"realm": "beta", "kind": "ldap_operation"}, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        content = b"".join(response.streaming_content).decode("utf-8")
        rows = list(csv.DictReader(io.StringIO(content)))
        self.assertEqual([row["event_id"] for row in rows], [target.event_id.hex])
        self.assertEqual(rows[0]["reason"], "'  =1+1")
        self.assertNotIn("raw-code", content)
        self.assertNotIn(foreign.event_id.hex, content)
        record = AuditEvent.objects.get(kind="admin", data__operation="audit_export")
        self.assertEqual(record.realm, "alpha")
        self.assertTrue(record.actor_id)

        with patch.object(AuditEvent.objects, "create", side_effect=DatabaseError):
            rejected = reader.post(url, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(rejected.status_code, 503)
        self.assertFalse(rejected.streaming)

    def test_list_and_export_use_the_same_utc_date_boundary(self):
        reader = self._auditor()
        included = self._create_event("alpha", created_at=datetime(2025, 1, 15, 23, 59, tzinfo=UTC))
        excluded = self._create_event("alpha", created_at=datetime(2025, 1, 16, 0, 1, tzinfo=UTC))
        filters = {"since": "2025-01-15", "until": "2025-01-15"}

        with timezone.override("Asia/Shanghai"):
            page = reader.get(reverse("console_audit"), filters)
            self.assertContains(page, "时间（UTC）")
            self.assertContains(page, "2025-01-15 23:59:00")
            self.assertContains(page, included.event_id.hex)
            self.assertNotContains(page, excluded.event_id.hex)
            export = reader.post(reverse("console_audit_export"), filters)
            self.assertEqual(export.status_code, 200)
            rows = list(csv.DictReader(io.StringIO(b"".join(export.streaming_content).decode("utf-8"))))

        self.assertEqual([row["event_id"] for row in rows], [included.event_id.hex])
        self.assertEqual(rows[0]["created_at"], "2025-01-15T23:59:00+00:00")

    def test_retention_previews_by_default_and_only_deletes_in_selected_realm(self):
        old = timezone.now() - timedelta(days=31)
        expired = self._create_event("alpha", created_at=old)
        retained = self._create_event("alpha")
        foreign = self._create_event("beta", created_at=old)
        output = io.StringIO()
        call_command("purge_audit", realm="alpha", stdout=output)
        self.assertIn("1 条", output.getvalue())
        self.assertEqual(AuditEvent.objects.count(), 3)
        with self.assertRaises(CommandError):
            call_command("purge_audit", realm="alpha", days=0)

        with patch.object(AuditEvent.objects, "create", side_effect=DatabaseError):
            with self.assertRaises(CommandError):
                call_command("purge_audit", realm="alpha", execute=True)
        self.assertTrue(AuditEvent.objects.filter(pk=expired.pk).exists())

        call_command("purge_audit", realm="alpha", execute=True, stdout=io.StringIO())
        self.assertFalse(AuditEvent.objects.filter(pk=expired.pk).exists())
        self.assertTrue(AuditEvent.objects.filter(pk=retained.pk).exists())
        self.assertTrue(AuditEvent.objects.filter(pk=foreign.pk).exists())
        audit = AuditEvent.objects.get(kind="admin", data__operation="audit_purge")
        self.assertEqual(audit.realm, "alpha")
        self.assertEqual(audit.data["count"], 1)
