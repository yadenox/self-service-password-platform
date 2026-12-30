import logging

from django.apps import AppConfig
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from utils.config.realms import current_realm, use_realm


logger = logging.getLogger(__name__)


class PasswordManagerConfig(AppConfig):
    name = "apps.password_manager"
    verbose_name = "Password Manager Application"


def validate_ldap_startup():
    modes = getattr(settings, "LDAP_STARTUP_CHECK_MODES", {}) or {
        current_realm(): getattr(settings, "LDAP_STARTUP_CHECK_MODE", "disabled")
    }
    valid = True
    for realm, mode in modes.items():
        if mode != "disabled":
            with use_realm(realm):
                if not _validate_ldap_realm(realm, mode) and mode == "strict":
                    valid = False
    if not valid:
        raise ImproperlyConfigured("LDAP 服务账号权限验证失败，无法启动")


def _validate_ldap_realm(realm, mode):
    adapter = None
    valid = False
    try:
        from utils.ldap.factory import LDAPFactory
        from utils.ldap.security_validator import LDAPSecurityValidator

        adapter = LDAPFactory.create_adapter()
        validator = LDAPSecurityValidator(adapter)
        validator.validation_mode = mode
        valid, _ = validator.validate_service_account()
    except Exception:
        logger.warning("启动时无法完成 LDAP 服务账号权限验证，realm=%s", realm)
    finally:
        if adapter is not None:
            try:
                adapter.disconnect()
            except Exception:
                logger.warning("启动检查后无法关闭 LDAP 连接，realm=%s", realm)

    if not valid:
        logger.warning("LDAP 服务账号权限验证未通过，realm=%s，mode=%s", realm, mode)
    return valid
