import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from inspect import signature

from utils.config.config_manager import ConfigurationError
from utils.config.extensions import ConfigExtension, is_deferred_callback, provider_extensions
from utils.config.realms import use_realm


_BUILTIN_CAPABILITIES = frozenset({'verification', 'recovery', 'expiry', 'contact_notice'})
_OTP_CAPABILITIES = frozenset({'verification', 'recovery'})
_CAPABILITY_LABELS = {
    'verification': '原有认证流程的短信验证',
    'recovery': '独立找回',
    'expiry': '密码到期提醒',
    'contact_notice': '备用手机号变更通知',
}


@dataclass(frozen=True, kw_only=True)
class SMSConfigExtension(ConfigExtension):
    secret_labels: tuple[tuple[str, str], ...] = ()
    connection_fields: tuple = ()
    text_labels: tuple[tuple[str, str], ...] = ()
    identifier_labels: tuple[tuple[str, str], ...] = ()
    integer_identifiers: tuple[str, ...] = ()
    setup_fields: tuple[str, ...] = ()
    optional_setup_fields: tuple[str, ...] = ()
    e164_numbers: bool = False
    builtin_notice_templates: bool = False


@dataclass(frozen=True, kw_only=True)
class SchemaSMSConfigExtension(SMSConfigExtension):
    read_values: Callable
    validate_selection: Callable
    project_fields: Callable


def accepts_arguments(target, *args, **kwargs):
    if is_deferred_callback(target):
        return False
    try:
        signature(target).bind(*args, **kwargs)
    except (TypeError, ValueError):
        return False
    return True


def sms_constructor_kwargs(provider, capability):
    bypass_otp_template = {'require_verification_template': False}
    if capability in ('expiry', 'contact_notice') and accepts_arguments(provider, **bypass_otp_template):
        return bypass_otp_template
    return {}


def _supports_capability(provider, capability, extension):
    if (is_deferred_callback(provider.validate_config)
            or not accepts_arguments(provider, **sms_constructor_kwargs(provider, capability))):
        return False
    if capability == 'expiry':
        return accepts_arguments(getattr(provider, 'send_expiry_notice', None), None, '', template_id='', expires_at='')
    send = getattr(provider, 'send_verification_code', None)
    if capability == 'contact_notice':
        if getattr(extension, 'builtin_notice_templates', False) is True:
            return accepts_arguments(getattr(provider, 'send_contact_notice', None), None, '', template_id='', operation='')
        return accepts_arguments(send, None, '', '', template_id='')
    return accepts_arguments(send, None, mobile='', code='')


def validate_required_sms_values(config, section_path, *, required, integer_identifiers=(), capability=None):
    for name in required:
        field = f'{section_path}.{name}'
        value = config.get(field)
        if name in integer_identifiers and type(value) is int and value > 0:
            continue
        if not isinstance(value, str) or not value.strip():
            raise ConfigurationError(field, '请填写短信服务商配置')


def valid_sms_region(value):
    return bool(re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', value))


def sms_provider_extensions():
    from utils.sms.factory import SMSFactory

    result = {}
    for name, extension in provider_extensions('sms').items():
        if name == 'mock':
            continue
        provider = SMSFactory._providers[name]
        supported = frozenset(capability for capability in extension.capabilities & _CAPABILITY_LABELS.keys()
                              if _supports_capability(provider, capability, extension))
        if supported:
            result[name] = replace(extension, capabilities=supported)
    return result


def sms_setup_references(name, extension):
    """Map recovery adapter fields to their deployment environment variables."""
    fields = getattr(extension, 'setup_fields', ())
    optional = getattr(extension, 'optional_setup_fields', ())
    if not fields:
        managed = tuple(field.path for field in extension.fields)
        template = (extension.verification_template_field,) if extension.verification_template_field else ()
        fields = tuple(dict.fromkeys((*managed, *extension.credential_targets, *template)))
        optional = fields
    prefix = 'SSPP_SMS_' + name.upper().replace('-', '_')
    return {field: (prefix + '_' + field.upper().replace('-', '_').replace('.', '_'), field in optional)
            for field in fields}


def configured_sms_capabilities(config):
    from utils.config.recovery import recovery_policy

    enabled = []
    if config.get('sms.enabled', False) is True:
        enabled.append('verification')
    if config.get('mock.enabled', False) is not True:
        if config.get('notifications.expiry.sms.enabled', False) is True:
            enabled.append('expiry')
        for realm in config.realm_names():
            with use_realm(realm, config=config):
                if any('sms' in group for operation in ('reset', 'unlock')
                       for group in recovery_policy(operation, config=config)):
                    enabled.append('recovery')
                    if config.get('recovery.allow_personal_contacts', False) and config.get('ldap.type', 'ad') == 'ad':
                        enabled.append('contact_notice')
    return tuple(dict.fromkeys(enabled))


def sms_provider_extension(name, capability=None):
    if not isinstance(name, str) or name == 'mock':
        return None
    extension = sms_provider_extensions().get(name)
    if extension is None or capability is not None and capability not in extension.capabilities:
        return None
    return extension


def sms_uses_e164(config, capability):
    extension = sms_provider_extension(config.get('sms.provider'), capability)
    return isinstance(extension, SMSConfigExtension) and extension.e164_numbers is True


def sms_uses_builtin_notice_templates(config, capability):
    extension = sms_provider_extension(config.get('sms.provider'), capability)
    return isinstance(extension, SMSConfigExtension) and extension.builtin_notice_templates is True


def is_legacy_sms_provider(name):
    """Recognize an installed adapter that predates SMS configuration declarations."""
    from utils.sms.factory import SMSFactory

    provider = SMSFactory._providers.get(name) if isinstance(name, str) else None
    return provider is not None and not hasattr(provider, 'config_extension')


def validate_sms_provider(config, capability=None, *, provider_name=None):
    name = config.get('sms.provider') if provider_name is None else provider_name
    extension = sms_provider_extension(name, capability)
    if extension is None:
        from utils.sms.factory import SMSFactory

        if isinstance(name, str) and name in SMSFactory.rejected:
            raise ConfigurationError('sms.provider', '所选短信服务商未能加载，请检查插件及其配置声明。')
        label = _CAPABILITY_LABELS.get(capability)
        message = f'请选择支持{label}的实际短信服务商' if label else '请选择实际短信服务商'
        raise ConfigurationError('sms.provider', message)

    path = f'sms.{name}'
    _validate_provider_values(config, path, extension, capability)
    return extension


def _validate_provider_values(config, path, extension, capability):
    values = None
    validate = (extension.validate_selection if capability is None and isinstance(extension, SchemaSMSConfigExtension)
                else extension.validate)
    if validate is not None:
        try:
            values = validate(config, path, capability=capability)
        except ConfigurationError:
            raise
        except Exception:
            raise ConfigurationError(path, '无法校验短信服务商配置。') from None
    _validate_template(config, path, extension, capability)
    return values


def _validate_template(config, path, extension, capability):
    if capability in _OTP_CAPABILITIES and extension.verification_template_field:
        template_field = f'{path}.{extension.verification_template_field}'
        template = config.get(template_field)
        if (type(template) is not int or template <= 0) and (not isinstance(template, str) or not template.strip()):
            raise ConfigurationError(template_field, '请填写已审核的短信验证码模板')


def sms_provider_values(config, name, *, path=None, capability=None):
    """Read a schema-driven adapter's configuration and its public defaults."""
    path = f'sms.{name}' if path is None else path
    extension = sms_provider_extension(name, capability)
    if not isinstance(extension, SchemaSMSConfigExtension):
        raise ConfigurationError('sms.provider', '所选短信服务商未能加载，请检查插件及其配置声明。')
    if capability is None:
        return extension.read_values(config, path)
    return _validate_provider_values(config, path, extension, capability)
