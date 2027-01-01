import io
import json
import logging
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase

from utils.audit_logger import AuditLogger
from utils.log_sanitizer import LogSanitizer, SafeLogFormatter, SafeRequestFormatter
from utils.logger_filter import decorator_default_logger, decorator_request_logger


class LoggingTests(SimpleTestCase):
    def test_nested_fields_are_cleaned_without_changing_input(self):
        original = {
            "status": "ok",
            "person": [{
                "mobile": "13800138000",
                "email": "alice@example.invalid",
                "orgEmail": "alice@work.invalid",
                "auth": {"unexpected": "opaque-credential"},
                "attrs": ({"SMSCode": 617239, "session_id": "internal-session"},),
            }],
        }
        sanitized = LogSanitizer.sanitize_dict(original)
        person = sanitized["person"][0]

        self.assertEqual(sanitized["status"], "ok")
        self.assertEqual(person["mobile"], "138****8000")
        self.assertEqual(person["email"], "a***e@example.invalid")
        self.assertEqual(person["orgEmail"], "a***e@work.invalid")
        self.assertEqual(person["auth"], LogSanitizer.REDACTED)
        self.assertEqual(person["attrs"][0]["SMSCode"], LogSanitizer.REDACTED)
        self.assertEqual(person["attrs"][0]["session_id"], LogSanitizer.REDACTED)
        self.assertEqual(original["person"][0]["attrs"][0]["SMSCode"], 617239)

    def test_application_output_protects_urls_raw_contacts_and_credential_fields(self):
        formatter = SafeLogFormatter()
        records = [
            ("GET %s", ("https://user:uri-secret@example.invalid/oauth?opaque=oauth-secret#url-fragment",)),
            ("request %s", ("/resetPassword?name=callback-secret",)),
            ("employee: %s %s", ("alice@example.invalid", "+86 13800138000")),
            ("contacts %s %s", ("local-user@localhost", "6170928734")),
            ("body %s", ({"operation": "verify", "session_id": "session-secret", "sms_code": 853296},)),
            ("configuration newPassword=has spaces, punctuation: and\nline-breaks", ()),
            ('headers {"authorization": "Bearer bare-secret"}', ()),
        ]
        output = "\n".join(
            formatter.format(logging.LogRecord("app", logging.INFO, __file__, 1, message, args, None))
            for message, args in records
        )
        self.assertIn("GET https://example.invalid/oauth", output)
        self.assertIn("request /resetPassword", output)
        self.assertIn("a***e@example.invalid", output)
        for sensitive in (
            "uri-secret", "oauth-secret", "url-fragment", "callback-secret", "alice@example.invalid",
            "13800138000", "6170928734", "local-user@localhost", "session-secret", "853296",
            "has spaces", "line-breaks", "bare-secret",
        ):
            self.assertNotIn(sensitive, output)
        self.assertIn("verify", output)

    def test_exception_and_stack_output_only_include_exception_type(self):
        try:
            raise RuntimeError("opaque traceback detail")
        except RuntimeError:
            record = logging.LogRecord(
                "app", logging.ERROR, __file__, 1, "operation failed: opaque message detail",
                (), sys.exc_info(), sinfo="opaque stack detail",
            )
            self.assertEqual(SafeLogFormatter().format(record), "exception=RuntimeError")
        self.assertEqual(record.msg, "operation failed: opaque message detail")

    def test_django_access_log_preserves_status_and_configured_route(self):
        request = RequestFactory().get("/auth?code=callback-code")
        request.resolver_match = SimpleNamespace(url_name="auth")
        record = logging.LogRecord(
            "django.request", logging.ERROR, __file__, 1,
            "error at %s", (request.get_full_path(),), None,
        )
        record.request = request
        record.status_code = 500

        dev_server = logging.LogRecord(
            "django.server", logging.INFO, __file__, 1,
            '"%s" %s %s', ("GET /auth?code=callback-code HTTP/1.1", "200", "0"), None,
        )
        dev_server.status_code = 200

        formatter = SafeRequestFormatter()
        self.assertEqual(formatter.format(record), "HTTP request method=GET status=500 route=auth")
        self.assertEqual(formatter.format(dev_server), "HTTP request method=GET status=200")

    def test_audit_can_correlate_actor_and_directory_target_without_original_values(self):
        logger = logging.Logger("test.audit")
        audit = AuditLogger()
        audit.logger = logger
        buffer = io.StringIO()
        logger.addHandler(logging.StreamHandler(buffer))

        actor = "person@example.invalid"
        target = "unique-directory-entry"
        audit.log_oauth_success("wework", actor, {"mobile": "13800138000"}, "session-secret")
        audit.log_ldap_operation("change_password", actor, "success", session_id="session-secret", stable_id=target)
        audit.log_ldap_operation("unlock_account", actor, "unknown", "WRITE_RESULT_UNKNOWN", stable_id=target)
        audit.log_ldap_operation("unlock_account", actor, "not_locked", stable_id=actor)
        audit.log_oauth_failure("wework", "INVALID_STATE", "session-secret")
        audit.log_security_event("sms_send_failed", "value that must not be logged", username=actor,
                                 mobile="13800138000", sms_code="975318")
        audit.log_security_event("sms_verify_failed", "SMS_CODE_INVALID", username=actor)
        audit.log_exception(ValueError("opaque error context"), "opaque free-form context", "session-secret")
        output = buffer.getvalue()
        oauth, change, unlock, same_value, bad_state, sms, sms_failed, error = map(json.loads, output.splitlines())

        self.assertEqual(oauth["actor_id"], change["actor_id"])
        self.assertEqual(sms["actor_id"], change["actor_id"])
        self.assertEqual(change["target_id"], unlock["target_id"])
        self.assertNotEqual(same_value["actor_id"], same_value["target_id"])
        self.assertNotEqual(oauth["event_id"], change["event_id"])
        self.assertEqual(unlock["reason"], "WRITE_RESULT_UNKNOWN")
        self.assertEqual(same_value["status"], "not_locked")
        self.assertEqual(bad_state["reason"], "INVALID_STATE")
        self.assertEqual(sms_failed["reason"], "SMS_CODE_INVALID")
        self.assertEqual(error["exception_type"], "ValueError")
        for sensitive in (
            actor, target, "13800138000", "session-secret", "value that must not be logged",
            "975318", "opaque error context", "opaque free-form context",
        ):
            self.assertNotIn(sensitive, output)

    def test_decorators_preserve_return_value_and_propagate_errors_without_logging_arguments(self):
        logger = logging.Logger("test.decorators")
        buffer = io.StringIO()
        logger.addHandler(logging.StreamHandler(buffer))
        response = HttpResponse("private response body", status=202)

        @decorator_request_logger(logger)
        def view(request, token):
            return response

        @decorator_default_logger(logger)
        def handler(password):
            raise ValueError(password)

        request = RequestFactory().post("/auth?code=callback-secret", {"password": "form-secret"})
        self.assertIs(view(request, "positional-secret"), response)
        with self.assertRaisesMessage(ValueError, "exception-secret"):
            handler("exception-secret")

        output = buffer.getvalue()
        self.assertIn("view returned status=202", output)
        self.assertIn("handler failed: ValueError", output)
        for sensitive in ("response body", "callback-secret", "form-secret", "positional-secret", "exception-secret"):
            self.assertNotIn(sensitive, output)

    def test_default_configuration_routes_audit_to_a_dedicated_stream(self):
        script = """
import logging
import sys
from django.conf import settings
from utils.audit_logger import get_audit_logger
from utils.logger_factory import setup_logging

settings.configure(SECRET_KEY="offline-audit-test-key")
setup_logging("conf/logging_config.yaml")
logging.getLogger("app").info("checked request /auth?state=opaque-state")
logging.getLogger("django.security.csrf").warning("CSRF check failed: request-context-secret")
get_audit_logger().log_oauth_failure("ding", "INVALID_CODE", "session-secret")
assert "utils.oauth.factory" not in sys.modules

class BrokenStream:
    def write(self, value):
        raise OSError("The log stream is closed")

logging.getLogger().handlers[0].setStream(BrokenStream())
logging.getLogger("app").error("opaque fallback secret")
"""
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("checked request /auth", result.stdout)
        self.assertIn("django.security.csrf HTTP request", result.stdout)
        self.assertNotIn("oauth_failure", result.stdout)
        self.assertIn('"event": "oauth_failure"', result.stderr)
        self.assertIn('"provider": "unknown"', result.stderr)
        self.assertIn('"reason": "INVALID_CODE"', result.stderr)
        self.assertNotIn("checked request", result.stderr)
        for sensitive in ("opaque-state", "session-secret", "opaque fallback secret", "request-context-secret"):
            self.assertNotIn(sensitive, result.stdout + result.stderr)
