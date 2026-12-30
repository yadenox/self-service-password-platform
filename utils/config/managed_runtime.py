"""Apply one validated management revision during process startup."""

import os
import sys
from copy import deepcopy
from threading import Lock

from django.apps import apps
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, connections

from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.password_validator import reset_password_validator


_MUTABLE_DJANGO_SETTINGS = frozenset({
    "PUBLIC_ORIGIN", "CSRF_TRUSTED_ORIGINS", "ALLOWED_HOSTS", "SESSION_COOKIE_SECURE", "CSRF_COOKIE_SECURE",
    "EMAIL_HOST", "EMAIL_PORT", "EMAIL_USE_TLS", "EMAIL_USE_SSL",
    "LDAP_STARTUP_CHECK_MODE", "LDAP_STARTUP_CHECK_MODES",
    "SESSION_COOKIE_AGE", "SESSION_EXPIRE_AT_BROWSER_CLOSE",
    "APPROVALS_ENABLED", "APPROVAL_OPERATIONS", "APPROVAL_TTL_SECONDS", "APPROVAL_REALMS",
    "PASSWORD_OPERATION_NOTIFICATIONS_ENABLED", "PASSWORD_EXPIRY_REMINDERS_ENABLED",
    "PASSWORD_EXPIRY_REMINDER_BASE_DN", "PASSWORD_EXPIRY_REMINDER_DAYS", "EMAIL_TIMEOUT", "EMAIL_HOST_USER", "EMAIL_HOST_PASSWORD", "DEFAULT_FROM_EMAIL",
})

_lock = Lock()
_yaml_config = None
_yaml_settings = None
_initialized = False
_running_version = None


def _copy_config(config):
    snapshot = ConfigManager()
    snapshot._config = deepcopy(config.to_dict())
    snapshot._yaml_source = getattr(config, '_yaml_source', '')
    return snapshot


def capture_yaml_baseline(config, runtime_settings):
    """Keep the deployment baseline separate from the effective configuration."""
    global _yaml_config, _yaml_settings
    _yaml_config = _copy_config(config)
    _yaml_settings = deepcopy(runtime_settings)


def get_yaml_baseline():
    return _copy_config(_yaml_config if _yaml_config is not None else get_config())


def managed_config_enabled():
    return bool(getattr(settings, "SSPP_MANAGED_CONFIG", False) and getattr(settings, "CONTROL_ENABLED", False))


def get_managed_runtime_version():
    return _running_version


def managed_runtime_changes(baseline, effective):
    changes = {name: value for name, value in effective.items() if value != baseline.get(name)}
    if not changes.keys() <= _MUTABLE_DJANGO_SETTINGS:
        raise ConfigurationError('managed.runtime', '此配置会更改由部署端维护的运行设置。')
    return changes


def _read_published_config():
    from apps.control.config_store import (
        ConfigStoreDestinationError, ConfigStoreError, ConfigStoreIntegrityError, get_published_configuration,
    )

    # Gunicorn may load the application in its master process before forking.
    database = connections["default"]
    connected = database.connection is not None
    try:
        return get_published_configuration()
    except DatabaseError:
        raise ImproperlyConfigured("无法读取已发布的管理配置，请检查管理数据库并执行 migrate。") from None
    except ConfigStoreDestinationError:
        raise ImproperlyConfigured("部署配置中的凭据使用目标已有变更，可使用 managed_config_rollback 恢复。") from None
    except ConfigStoreIntegrityError:
        raise ImproperlyConfigured("已发布的管理配置完整性校验失败，可使用 managed_config_rollback 恢复。") from None
    except ConfigStoreError:
        raise ImproperlyConfigured("无法加载已发布的管理配置，请核对管理配置开关和管理数据库。") from None
    finally:
        if not connected:
            database.close()


def _validate_revision(published):
    from utils.config.managed import validate_overrides

    if type(published.version) is not int or published.version < 1:
        raise ImproperlyConfigured("已发布的管理配置版本号无效，可使用 managed_config_rollback 恢复。")
    try:
        effective, derived = validate_overrides(
            get_yaml_baseline(), published.overrides, os.environ, baseline_runtime=_yaml_settings,
        )
    except ConfigurationError as error:
        raise ImproperlyConfigured(
            f"已发布的管理配置版本 {published.version} 校验失败（{error.field}），可使用 managed_config_rollback 恢复。"
        ) from None

    return effective, managed_runtime_changes(_yaml_settings, derived)


def activate_managed_config():
    """Load the release before middleware or worker code starts using settings."""
    global _initialized, _running_version
    if not getattr(settings, "SSPP_MANAGED_CONFIG", False):
        return
    if not managed_config_enabled():
        raise ImproperlyConfigured("设置 SSPP_MANAGED_CONFIG=1 时，部署 YAML 必须启用 control.enabled。")
    if not apps.ready or _yaml_config is None:
        raise ImproperlyConfigured("加载已发布的管理配置前需要完成 Django 初始化并读取部署 YAML。")

    with _lock:
        if _initialized:
            return
        published = _read_published_config()
        if published is not None:
            effective, derived = _validate_revision(published)
            get_config()._config = deepcopy(effective.to_dict())
            for name, value in derived.items():
                setattr(settings, name, value)

            reset_password_validator()
            # Some checks can initialize process-local providers before activation.
            sms_factory = sys.modules.get("utils.sms.factory")
            if sms_factory is not None:
                sms_factory.SMSFactory.reset_current_provider()
            _running_version = published.version
        _initialized = True
