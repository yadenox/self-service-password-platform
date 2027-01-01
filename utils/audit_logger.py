import hmac
import json
import logging
from typing import Any, Dict
from uuid import uuid4

from django.conf import settings

from utils.config.provider_locale import registered_login
from utils.config.realms import current_realm, realm_names
from utils.log_sanitizer import LogSanitizer, SafeLogFormatter


_METHODS = {"direct", "oauth", "sms"}
_STATUSES = {"success", "failure", "unknown", "not_locked"}
_OPERATIONS = {"authenticate", "change_password", "reset_password", "unlock", "unlock_account"}
_LIMITERS = {"ip", "user", "oauth", "sms_send", "sms_daily_limit"}
_APPROVAL_STATUSES = {"requested", "approved", "denied", "revoked", "consumed"}
_MFA_STATUSES = {"required", "verified", "rejected", "enrolled", "disabling", "disabled"}
_RECOVERY_ACTIONS = {
    "challenge_start", "challenge_verify", "challenge_complete", "codes_generate",
    "contact_start", "contact_verify", "contact_bind", "contact_update", "contact_delete", "contact_notice",
}
_RECOVERY_STATUSES = {"requested", "success", "failure"}
_ADMIN_STATUSES = {"success", "denied", "failure"}
_ADMIN_OPERATIONS = {
    "audit_export", "audit_purge", "approval_purge", "webhook_purge", "console_login", "console_logout",
    "console_password_change", "console_role_grant", "console_role_revoke", "console_identity_set",
    "console_identity_remove", "lockout_import", "lockout_purge", "lockout_lookup", "mock_code_reveal",
    "config_directory_check", "account_diagnostics", "app_integration_check",
    "notice_retry", "notice_purge", "notice_test", "office_link_revoke",
    "console_mfa_issue_activation", "console_mfa_use_activation", "console_mfa_enroll", "console_mfa_verify",
    "console_mfa_reverify", "console_mfa_reset", "console_mfa_revoke_sessions", "console_mfa_replace_recovery_codes",
    "console_passkey_register", "console_passkey_remove", "console_passkey_login",
    "console_directory_lookup", "console_directory_grant", "console_directory_revoke",
    "console_directory_activation", "console_directory_reset", "console_directory_revoke_sessions",
}
_EVENTS = {
    "rate_limit_hit", "csrf_attack", "session_hijack", "ldap_user_not_found",
    "password_change_rate_limit", "password_reset_rate_limit", "account_unlock_rate_limit",
    "unauthorized_password_reset_attempt", "unauthorized_unlock_attempt",
    "sms_mobile_resolve_failed", "sms_send_success", "sms_send_failed",
    "sms_verify_success", "sms_verify_failed",
}
AUDIT_EVENT_TYPES = frozenset(_EVENTS | {
    "oauth_success", "oauth_failure", "password_reset", "account_unlock", "auth_failure",
    "ldap_operation", "validation_error", "exception", "security_event", "password_change_attempt",
    "approval", "mfa", "recovery", "admin",
})
AUDIT_STATUSES = frozenset(_STATUSES | _APPROVAL_STATUSES | _MFA_STATUSES | _ADMIN_STATUSES)
_REASONS = {
    "NO_CODE", "INVALID_STATE", "INVALID_CODE", "OAUTH_FAILED", "EMPLOYEE_INACTIVE",
    "INVALID_IDENTITY", "ACCOUNT_NOT_FOUND", "ACCOUNT_DISABLED", "OAUTH_ERROR",
    "UNEXPECTED_ERROR", "INVALID_CREDENTIALS", "ACCOUNT_LOCKED", "ACCOUNT_EXPIRED",
    "PASSWORD_EXPIRED", "PASSWORD_MUST_CHANGE", "DIRECTORY_VALIDATION_FAILED",
    "OPERATION_REJECTED", "WRITE_RESULT_UNKNOWN", "DIRECTORY_IDENTITY_CHANGED",
    "RATE_LIMITED", "RATE_LIMIT_EXCEEDED", "UNAUTHORIZED", "AUTHORIZATION_REQUIRED",
    "AUTHORIZATION_INVALID",
}


def _category(value: str, choices: set) -> str:
    return value if isinstance(value, str) and value in choices else "unknown"


def _oauth_provider(value: str) -> str:
    return value if registered_login(value) is not None else "unknown"


def _reason(value: str) -> str:
    if not isinstance(value, str):
        return "unknown"
    reason = value.upper()
    if reason.startswith("SMS_"):
        from utils.sms.errors import SMSErrorCode

        try:
            return SMSErrorCode(reason).value
        except ValueError:
            return "unknown"
    return _category(reason, _REASONS)


def _ldap_reason(value: str) -> str:
    if type(value) is int:
        value = str(value)
    if isinstance(value, str) and len(value) == 4 and value.isascii() and value.isdecimal():
        from utils.ldap.errors import LDAPErrorCode

        if int(value) in LDAPErrorCode.ERROR_MESSAGES:
            return value
    return _reason(value)


def _identity_digest(realm: str, scope: str, value: str) -> str:
    if not isinstance(value, str) or not value or not settings.configured:
        return ""
    if scope in {"actor", "operator"}:
        value = value.casefold()
    key = settings.SECRET_KEY.encode("utf-8")
    subject = f"sspp.audit.{realm}.{scope}:{value}".encode("utf-8", errors="surrogatepass")
    return hmac.new(key, subject, "sha256").hexdigest()


class AuditPersistenceError(Exception):
    pass


class _AuditMessage(str):
    pass


class AuditLogFormatter(SafeLogFormatter):
    def _message(self, record: logging.LogRecord) -> str:
        if type(record.msg) is _AuditMessage and not (record.args or record.exc_info or record.exc_text):
            return str(record.msg)
        return super()._message(record)


def _dispatch_webhook(payload: dict) -> None:
    from apps.password_manager.webhooks import dispatch_audit_event

    dispatch_audit_event(payload)


class AuditLogger:
    """记录安全事件、业务结果和用于跨事件关联的账号摘要。"""

    def __init__(self, logger_name: str = "audit"):
        self.logger = logging.getLogger(logger_name)

    def _record(self, level: int, event: str, actor: str = "", *, realm: str = "",
                target: str = "", operator: bool = False, reviewer: str = "",
                require_persistence: bool = False, local_only: bool = False, **fields) -> None:
        realm = realm or current_realm()
        if realm not in realm_names():
            self.logger.error("审核事件没有有效的目录域")
            if require_persistence:
                raise AuditPersistenceError
            return
        event_id = uuid4()
        actor_id = _identity_digest(realm, "operator" if operator else "actor", actor)
        target_id = _identity_digest(realm, "object" if operator else "target", target)
        reviewer_id = _identity_digest(realm, "operator", reviewer)
        if reviewer_id:
            fields["reviewer_id"] = reviewer_id
        payload = {"event": event, "event_id": event_id.hex, "realm": realm, **fields}
        if actor_id:
            payload["actor_id"] = actor_id
        if target_id:
            payload["target_id"] = target_id
        message = _AuditMessage(json.dumps(payload, ensure_ascii=True))
        if not require_persistence:
            self.logger.log(level, message)

        if local_only or not settings.configured or not getattr(settings, "CONTROL_ENABLED", False):
            if require_persistence:
                raise AuditPersistenceError
            return

        from django.db import DatabaseError, transaction
        from apps.control.audit_models import AuditEvent

        try:
            with transaction.atomic():
                stored = AuditEvent.objects.create(
                    event_id=event_id, realm=realm, kind=event, actor_id=actor_id,
                    target_id=target_id, data=fields,
                )
                if require_persistence:
                    transaction.on_commit(lambda: self.logger.log(level, message), robust=True)
                webhook = {
                    "event": event, "event_id": event_id.hex, "realm": realm,
                    "created_at": stored.created_at.isoformat(),
                }
                transaction.on_commit(lambda: _dispatch_webhook(webhook), robust=True)
        except DatabaseError:
            self.logger.error("审计事件持久化失败 event_id=%s", event_id.hex)
            if require_persistence:
                raise AuditPersistenceError from None

    def log_oauth_success(self, provider: str, user_id: str, user_info: Dict[str, Any],
                          session_id: str = "") -> None:
        self._record(logging.INFO, "oauth_success", user_id,
                     provider=_oauth_provider(provider), status="success")

    def log_oauth_failure(self, provider: str, reason: str, session_id: str = "") -> None:
        self._record(logging.WARNING, "oauth_failure", provider=_oauth_provider(provider),
                     status="failure", reason=_reason(reason))

    def log_password_reset(self, username: str, status: str, message: str = "",
                           method: str = "direct", session_id: str = "") -> None:
        level = logging.INFO if status == "success" else logging.ERROR
        fields = {"status": _category(status, _STATUSES), "method": _category(method, _METHODS)}
        if message and status != "success":
            fields["reason"] = _ldap_reason(message)
        self._record(level, "password_reset", username, **fields)

    def log_account_unlock(self, username: str, status: str, message: str = "",
                           session_id: str = "") -> None:
        level = logging.INFO if status in ("success", "not_locked") else logging.ERROR
        fields = {"status": _category(status, _STATUSES)}
        if message and status not in ("success", "not_locked"):
            fields["reason"] = _ldap_reason(message)
        self._record(level, "account_unlock", username, **fields)

    def log_auth_failure(self, username: str, reason: str, method: str = "direct",
                         session_id: str = "") -> None:
        self._record(logging.WARNING, "auth_failure", username,
                     status="failure", reason=_reason(reason), method=_category(method, _METHODS))

    def log_ldap_operation(self, operation: str, username: str, status: str,
                           details: str = "", session_id: str = "", *, stable_id: str = "") -> None:
        level = logging.INFO if status in ("success", "not_locked") else logging.ERROR
        fields = {"operation": _category(operation, _OPERATIONS), "status": _category(status, _STATUSES)}
        if details:
            fields["reason"] = _ldap_reason(details)
        self._record(level, "ldap_operation", username, target=stable_id, **fields)

    def log_validation_error(self, field: str, reason: str, session_id: str = "") -> None:
        field = _category(field, {"form", "username_format", "username", "password"})
        self._record(logging.WARNING, "validation_error", field=field, status="failure", reason=_reason(reason))

    def log_exception(self, exception: Exception, context: str = "", session_id: str = "") -> None:
        self._record(logging.ERROR, "exception", status="failure",
                     exception_type=LogSanitizer.get_safe_error_message(exception))

    def log_security_event(self, event_type: str, details: str, session_id: str = "", **extra) -> None:
        event = event_type if isinstance(event_type, str) and event_type in _EVENTS else "security_event"
        status = "success" if event.endswith("_success") else "failure"
        fields = {"reason": _reason(details)} if details else {}
        self._record(logging.CRITICAL, event, extra.get("username"), status=status, **fields)

    def log_rate_limit_hit(self, identifier: str, limiter_type: str, wait_seconds: int,
                           session_id: str = "", **extra) -> None:
        fields = {"limiter": _category(limiter_type, _LIMITERS), "status": "failure"}
        if type(wait_seconds) is int and wait_seconds >= 0:
            fields["wait_seconds"] = wait_seconds
        self._record(logging.WARNING, "rate_limit_hit", identifier, **fields)

    def log_password_change_attempt(self, username: str, success: bool, method: str = "direct",
                                    error_code: str = "", session_id: str = "", **extra) -> None:
        fields = {"status": "success" if success else "failure", "method": _category(method, _METHODS)}
        duration = extra.get("duration_ms")
        if type(duration) is int and duration >= 0:
            fields["duration_ms"] = duration
        if not success and error_code:
            fields["reason"] = _ldap_reason(error_code)
        level = logging.INFO if success else logging.WARNING
        self._record(level, "password_change_attempt", username, **fields)

    def log_approval_event(self, operation: str, status: str, *, username: str = "",
                           stable_id: str = "", realm: str = "", reviewer: str = "") -> None:
        self._record(
            logging.INFO, "approval", username, realm=realm, target=stable_id, reviewer=reviewer,
            operation=_category(operation, {"reset", "unlock"}), status=_category(status, _APPROVAL_STATUSES),
        )

    def log_mfa_event(self, status: str, *, username: str = "", stable_id: str = "",
                      realm: str = "", method: str = "totp") -> None:
        self._record(
            logging.INFO, "mfa", username, realm=realm, target=stable_id,
            method=_category(method, {"email", "totp", "passkey", "radius"}), status=_category(status, _MFA_STATUSES),
        )

    def log_recovery_event(self, action: str, status: str, *, realm: str = "", username: str = "",
                           stable_id: str = "", method: str = "", require_persistence: bool = False) -> None:
        fields = {"method": _category(method, {"email", "sms", "totp", "recovery_code", "passkey"})} if method else {}
        self._record(
            logging.WARNING if status == "failure" else logging.INFO, "recovery", username,
            realm=realm, target=stable_id, operation=_category(action, _RECOVERY_ACTIONS),
            status=_category(status, _RECOVERY_STATUSES), require_persistence=require_persistence, **fields,
        )

    def log_admin_event(self, operation: str, status: str, *, realm: str = "", username: str = "",
                        object_id: str = "", count: int | None = None,
                        require_persistence: bool = False, local_only: bool = False) -> None:
        fields = {"count": count} if type(count) is int and count >= 0 else {}
        self._record(
            logging.INFO, "admin", username, realm=realm, target=object_id, operator=True,
            operation=_category(operation, _ADMIN_OPERATIONS), status=_category(status, _ADMIN_STATUSES),
            require_persistence=require_persistence, local_only=local_only, **fields,
        )


_audit_logger = AuditLogger()


def get_audit_logger() -> AuditLogger:
    return _audit_logger
