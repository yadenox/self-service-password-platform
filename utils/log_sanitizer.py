import logging
import re
from copy import copy
from typing import Any, Dict


class LogSanitizer:
    """清理日志中的凭据、联系方式和请求数据。"""

    REDACTED = "***REDACTED***"
    SENSITIVE_KEYS = {
        "apikey", "auth", "authorization", "authorizationcode", "authcode", "args", "arguments",
        "body", "code", "cookie", "cookies", "credential", "headers", "kwargs",
        "key", "newpass", "oldpass", "otp", "params", "payload", "post",
        "pwd", "query", "querystring", "request", "requestbody", "requestdata",
        "requestparams", "requestpost", "response", "responsebody", "responsedata", "session",
        "sessionid", "sessionkey", "sid", "smscode", "state", "ticket",
        "verificationcode", "验证码", "会话id", "请求参数",
    }
    _SENSITIVE_PARTS = ("password", "passwd", "secret", "token", "credential",
                        "session", "apikey", "accesskey", "privatekey", "ticket", "密码", "验证码")
    _MOBILE_FIELDS = {"mobile", "mobilenumber", "phone", "phonenumber", "telephone", "手机号"}
    _EMAIL_FIELDS = {"email", "mail", "orgemail", "workemail", "emailaddress"}
    _ASSIGNMENT = re.compile(r"""(?<![\w.-])(?P<key>[\w.-]+)["']?\s*[:=：]\s*""")
    _URL = re.compile(r"""(?:\b[a-z][a-z0-9+.-]*://|(?<![\w/])/)[^\s<>"']+""", re.I)
    _URL_USERINFO = re.compile(r"(^[a-z][a-z0-9+.-]*://)[^/]*@", re.I)
    _AUTH = re.compile(r"\b(?:Bearer|Basic)\s+\S+", re.I)
    _EMAIL_LOCAL = r"[\w.!#$%&'*+/=?^{}|~-]"
    _EMAIL = re.compile(rf"(?<!{_EMAIL_LOCAL}){_EMAIL_LOCAL}+@[\w-]+(?:\.[\w-]+)*")
    _MOBILE = re.compile(r"(?<![\w+])\+?\(?\d(?:[ ().-]{0,2}\d){7,14}(?!\w)")

    @staticmethod
    def _normalize_key(key: str) -> str:
        return key.lower().replace("-", "").replace("_", "").replace(".", "")

    @classmethod
    def _is_sensitive(cls, key: str) -> bool:
        return key in cls.SENSITIVE_KEYS or any(part in key for part in cls._SENSITIVE_PARTS)

    @classmethod
    def sanitize_dict(cls, data: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(data, dict):
            return data

        sanitized = {}
        for key, value in data.items():
            normalized = cls._normalize_key(key) if isinstance(key, str) else ""
            if cls._is_sensitive(normalized):
                sanitized[key] = cls.REDACTED
            elif normalized in cls._MOBILE_FIELDS:
                sanitized[key] = cls.sanitize_mobile(value)
            elif normalized in cls._EMAIL_FIELDS:
                sanitized[key] = cls.sanitize_email(value)
            else:
                sanitized[key] = cls.sanitize_value(value)
        return sanitized

    @classmethod
    def sanitize_value(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return cls.sanitize_dict(value)
        if isinstance(value, tuple):
            return tuple(cls.sanitize_value(item) for item in value)
        if isinstance(value, list):
            return [cls.sanitize_value(item) for item in value]
        if isinstance(value, str):
            return cls.sanitize_log_message(value)
        if isinstance(value, Exception):
            return cls.get_safe_error_message(value)
        if value is None or type(value) in (bool, int, float):
            return value
        return cls.REDACTED

    @classmethod
    def sanitize_mobile(cls, mobile: str) -> str:
        digits = re.sub(r"\D", "", mobile) if isinstance(mobile, str) else ""
        if len(digits) < 8:
            return "***"
        return f"{digits[:3]}****{digits[-4:]}"

    @classmethod
    def sanitize_email(cls, email: str) -> str:
        if not isinstance(email, str) or not cls._EMAIL.fullmatch(email):
            return "***@***.***"

        local, domain = email.split("@", 1)
        if len(local) <= 2:
            return f"**@{domain}"
        return f"{local[0]}***{local[-1]}@{domain}"

    @classmethod
    def sanitize_username(cls, username: str, show_length: int = 3) -> str:
        if not username or not isinstance(username, str):
            return "***"
        if len(username) <= show_length:
            return "*" * len(username)
        return f"{username[:show_length]}***"

    @classmethod
    def sanitize_user_info(cls, user_info: Dict[str, Any]) -> Dict[str, Any]:
        return cls.sanitize_dict(user_info) if isinstance(user_info, dict) else {}

    @classmethod
    def _sanitize_url(cls, match: re.Match) -> str:
        url = match.group()
        base = re.split(r"[?#]", url, maxsplit=1)[0]
        base = cls._URL_USERINFO.sub(r"\1", base)
        return base

    @classmethod
    def sanitize_log_message(cls, message: str) -> str:
        message = cls._URL.sub(cls._sanitize_url, message)
        for match in cls._ASSIGNMENT.finditer(message):
            key = cls._normalize_key(match.group("key"))
            if cls._is_sensitive(key) or key in cls._EMAIL_FIELDS or key in cls._MOBILE_FIELDS:
                # 自由文本中的凭据可能包含空格和引号，整段余文一并省略。
                message = message[:match.end()] + cls.REDACTED
                break

        message = cls._AUTH.sub(cls.REDACTED, message)
        message = cls._EMAIL.sub(lambda match: cls.sanitize_email(match.group()), message)
        message = cls._MOBILE.sub(lambda match: cls.sanitize_mobile(match.group()), message)
        return message.replace("\r", r"\r").replace("\n", r"\n")

    @classmethod
    def get_safe_error_message(cls, error: Exception, include_type: bool = True) -> str:
        return type(error).__name__ if include_type else "exception"


class SafeLogFormatter(logging.Formatter):
    """在输出端清理消息，保留记录来源及异常类型。"""

    def _message(self, record: logging.LogRecord) -> str:
        if record.exc_info and record.exc_info[0]:
            return "exception=" + record.exc_info[0].__name__
        if record.exc_text:
            return "exception"
        if record.args:
            record.args = LogSanitizer.sanitize_value(record.args)
        if not isinstance(record.msg, str):
            record.msg = LogSanitizer.sanitize_value(record.msg)
        return LogSanitizer.sanitize_log_message(record.getMessage())

    def format(self, record: logging.LogRecord) -> str:
        safe_record = copy(record)
        try:
            safe_record.msg = self._message(safe_record)
        except (ValueError, TypeError, KeyError, RecursionError):
            safe_record.msg = LogSanitizer.REDACTED
        safe_record.args = ()
        safe_record.exc_info = safe_record.exc_text = safe_record.stack_info = None
        return super().format(safe_record)


class SafeRequestFormatter(SafeLogFormatter):
    """只记录 Django 请求状态和受控的方法名。"""

    _METHODS = {"GET", "POST", "HEAD", "OPTIONS", "PUT", "PATCH", "DELETE", "TRACE", "CONNECT"}

    def _message(self, record: logging.LogRecord) -> str:
        status = getattr(record, "status_code", None)
        request = getattr(record, "request", None)
        method = getattr(request, "method", None)
        if record.name == "django.server" and isinstance(record.args, tuple) and record.args:
            request_line = record.args[0]
            if isinstance(request_line, str):
                method = request_line.partition(" ")[0]

        fields = ["HTTP request"]
        if method in self._METHODS:
            fields.append(f"method={method}")
        if type(status) is int and 100 <= status <= 599:
            fields.append(f"status={status}")
        if record.exc_info and record.exc_info[0]:
            fields.append(f"exception={record.exc_info[0].__name__}")
        # url_name 来自应用路由表，可用于定位接口。
        route = getattr(request, "resolver_match", None)
        if route and route.url_name:
            fields.append(f"route={route.url_name}")
        return " ".join(fields)
