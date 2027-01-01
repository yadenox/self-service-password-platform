import csv
import io
import json
from dataclasses import replace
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
from django.utils.translation import override

from apps.control.audit import _display_row
from apps.control.audit_models import AuditEvent
from apps.control.permissions import SESSION_COOKIE, SESSION_REALM, SESSION_SALT, bootstrap_roles, grant_role
from apps.control.presentation import provider_label
from apps.password_manager.service import employee_provider_label, login_label
from utils.audit_logger import AuditLogFormatter, AuditPersistenceError, get_audit_logger
from utils.config import get_config
from utils.config.extensions import ConfigExtension
from utils.config.realms import use_realm
from utils.oauth import OAuthFactory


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

    def test_federated_sign_in_events_keep_provider_without_identity_data(self):
        providers = ("larksuite", "entra", "lineworks", "slack", "saml")
        username = "fixture-directory-username"
        session = "fixture-oauth-session"
        user_info = {
            "access_token": "fixture-oauth-access-token",
            "id_token": "fixture-oauth-id-token",
            "oid": "fixture-external-object-id",
            "user_id": "fixture-lark-user-id",
            "email": "fixture-user@example.invalid",
        }
        with use_realm("alpha"), self.assertLogs("audit", level="INFO") as logs:
            for provider in providers:
                self.audit.log_oauth_success(provider, username, user_info, session)
                self.audit.log_oauth_failure(provider, "INVALID_STATE", session)
            self.audit.log_oauth_failure("fixture-unrecognized-provider", "fixture-raw-reason", session)

        events = list(AuditEvent.objects.filter(realm="alpha"))
        self.assertEqual(len(events), len(providers) * 2 + 1)
        by_event = {(record.kind, record.data["provider"]): record for record in events}
        output = "\n".join(AuditLogFormatter().format(record) for record in logs.records)
        emitted = {(entry["event"], entry["provider"]): entry for entry in map(json.loads, output.splitlines())}
        for provider in providers:
            with self.subTest(provider=provider):
                success = by_event["oauth_success", provider]
                failure = by_event["oauth_failure", provider]
                self.assertEqual(success.data, {"provider": provider, "status": "success"})
                self.assertEqual(failure.data, {"provider": provider, "status": "failure", "reason": "INVALID_STATE"})
                self.assertRegex(success.actor_id, r"^[a-f0-9]{64}$")
                self.assertEqual(emitted["oauth_success", provider]["actor_id"], success.actor_id)
                self.assertEqual(emitted["oauth_failure", provider]["reason"], "INVALID_STATE")
                self.assertEqual(failure.actor_id, "")
                self.assertNotIn("actor_id", emitted["oauth_failure", provider])

        self.assertEqual(by_event["oauth_failure", "unknown"].data["reason"], "unknown")
        self.assertEqual(emitted["oauth_failure", "unknown"]["reason"], "unknown")
        retained = str(list(AuditEvent.objects.values()))
        for private in (username, session, *user_info.values(), "fixture-unrecognized-provider", "fixture-raw-reason"):
            self.assertNotIn(private, retained)
            self.assertNotIn(private, output)

    def test_registered_plugin_uses_its_identifier_and_localized_label(self):
        parent = OAuthFactory.provider_class("wework")

        class FixtureIdentity(parent):
            login = replace(parent.login, label="示例身份", client_markers=())
            config_extension = ConfigExtension(
                "示例身份", _localized_label={"zh-hans": "示例身份", "en": "Fixture identity"},
            )

        identifier = "fixture-authentication"
        with patch.dict(OAuthFactory._providers), patch.dict(OAuthFactory.rejected):
            OAuthFactory.register_provider(identifier, FixtureIdentity)
            with use_realm("alpha"), self.assertLogs("audit", level="WARNING") as logs:
                self.audit.log_oauth_failure(identifier, "INVALID_STATE")
                self.audit.log_oauth_failure("unregistered-credential-value", "INVALID_STATE")
            events = {event.data["provider"]: event for event in AuditEvent.objects.all()}
            self.assertEqual(set(events), {identifier, "unknown"})
            self.assertNotIn("unregistered-credential-value", "\n".join(logs.output))
            self.assertNotIn("示例身份", "\n".join(logs.output))

            for language, name in (("zh-hans", "示例身份"), ("en", "Fixture identity")):
                with self.subTest(language=language), override(language):
                    self.assertEqual(employee_provider_label(identifier), name)
                    self.assertEqual(provider_label(identifier, "示例身份"), name)
                    self.assertEqual(_display_row(events[identifier])["action_label"], name)
                    self.assertEqual(provider_label(identifier, "租户入口"), "租户入口")
            with patch.dict(get_config()._config, {"login": {"labels": {identifier: "租户入口"}}}), override("en"):
                self.assertEqual(login_label(identifier, employee_provider_label(identifier)), "租户入口")

    def test_historical_audit_labels_survive_removing_the_authentication_plugin(self):
        samples = {"oidc": "OIDC sign-in", "saml": "SAML 2.0", "wework": "WeCom"}
        with override("en"), patch.object(OAuthFactory, "_providers", {}):
            for provider, label in samples.items():
                event = self._create_event("alpha", kind="oauth_success", data={"provider": provider})
                row = _display_row(event)
                self.assertEqual(row["action_label"], label)
                if provider == "saml":
                    self.assertEqual(row["event_label"], "SAML sign-in succeeded")

    def test_console_displays_federated_sign_in_names_in_both_languages(self):
        names = {
            "larksuite": "Lark", "entra": "Microsoft Entra ID", "lineworks": "LINE WORKS",
            "slack": "Slack", "saml": "SAML 2.0",
        }
        for provider in names:
            for kind, status in (("oauth_success", "success"), ("oauth_failure", "failure")):
                self._create_event("alpha", kind=kind, data={"provider": provider, "status": status})
        reader = self._auditor()
        with override(settings.LANGUAGE_CODE):
            for language in ("zh-hans", "en"):
                reader.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                for kind in ("oauth_success", "oauth_failure"):
                    with self.subTest(language=language, kind=kind):
                        response = reader.get(reverse("console_audit"), {"kind": kind})
                        self.assertEqual(response.status_code, 200)
                        rows = {row["action"]: row for row in response.context["rows"]}
                        self.assertEqual({key: row["action_label"] for key, row in rows.items()}, names)
                        saml = {
                            ("zh-hans", "oauth_success"): "SAML 登录成功", ("zh-hans", "oauth_failure"): "SAML 登录失败",
                            ("en", "oauth_success"): "SAML sign-in succeeded", ("en", "oauth_failure"): "SAML sign-in failed",
                        }
                        self.assertEqual(rows["saml"]["event_label"], saml[language, kind])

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
        self.assertEqual(len(page.object_list), 10)
        self.assertEqual((page.start_index(), page.end_index()), (11, 20))
        self.assertIn('kind=ldap_operation', page.next_url)
        self.assertIn('status=failure', page.next_url)
        self.assertNotIn('realm=beta', page.next_url)
        self.assertContains(response, 'aria-current="page"')
        self.assertNotContains(response, foreign.event_id.hex)
        self.assertContains(response, "目录操作")
        self.assertContains(response, "修改密码")
        self.assertContains(response, "<code>change_password</code>", html=True)
        self.assertContains(response, "<code>failure</code>", html=True)

        wide = reader.get(url, {"kind": "ldap_operation", "status": "failure", "page": 2, "per_page": 50})
        self.assertEqual(len(wide.context['page'].object_list), 1)
        self.assertIn('per_page=50', wide.context['page'].previous_url)
        export = reader.post(reverse('console_audit_export'), {
            'kind': 'ldap_operation', 'status': 'failure', 'page': 2, 'per_page': 10,
        })
        self.assertEqual(export.status_code, 200)
        exported_rows = csv.DictReader(io.StringIO(b''.join(export.streaming_content).decode('utf-8')))
        self.assertEqual(len(list(exported_rows)), 51)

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

    def test_keyword_matches_public_columns_and_uses_the_same_csv_filter(self):
        reader = self._auditor()
        target = self._create_event('alpha', data={'operation': 'change_password', 'status': 'failure', 'otp': 'hidden-keyword'})
        self._create_event('alpha', data={'operation': 'authenticate', 'status': 'failure', 'provider': 'hidden-provider'})
        self._create_event('beta', data={'operation': 'change_password', 'status': 'failure'})
        list_url = reverse('console_audit')
        for keyword in (target.event_id.hex[:12], str(target.event_id), 'change_password', '修改密码'):
            with self.subTest(keyword=keyword):
                filtered = reader.get(list_url, {'q': keyword, 'status': 'failure'})
                self.assertEqual(list(filtered.context['page']), [target])
                self.assertContains(filtered, 'name="q"')
        for keyword in ('hidden-keyword', 'hidden-provider'):
            with self.subTest(keyword=keyword):
                self.assertEqual(list(reader.get(list_url, {'q': keyword}).context['page']), [])
        response = reader.post(reverse('console_audit_export'), {'q': 'change_password', 'status': 'failure', 'page': 2})
        self.assertEqual(response.status_code, 200)
        rows = csv.DictReader(io.StringIO(b''.join(response.streaming_content).decode('utf-8')))
        self.assertEqual([row['event_id'] for row in rows], [target.event_id.hex])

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
