import re
from dataclasses import dataclass, replace
from functools import partial
from inspect import signature
from urllib.parse import urlsplit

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
    setup_fields: tuple[str, ...] = ()
    optional_setup_fields: tuple[str, ...] = ()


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


def _supports_capability(provider, capability):
    if (is_deferred_callback(provider.validate_config)
            or not accepts_arguments(provider, **sms_constructor_kwargs(provider, capability))):
        return False
    if capability == 'expiry':
        return accepts_arguments(getattr(provider, 'send_expiry_notice', None), None, '', template_id='', expires_at='')
    send = getattr(provider, 'send_verification_code', None)
    if capability == 'contact_notice':
        return accepts_arguments(send, None, '', '', template_id='')
    return accepts_arguments(send, None, mobile='', code='')


def _validate_builtin(config, section_path, *, required, capability=None):
    for name in required:
        field = f'{section_path}.{name}'
        value = config.get(field)
        if name == 'sdk_app_id' and type(value) is int and value > 0:
            continue
        if not isinstance(value, str) or not value.strip():
            raise ConfigurationError(field, '请填写短信服务商配置')


def _region(value):
    return bool(re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', value))


def valid_huawei_sms_endpoint(value):
    if not isinstance(value, str) or any(ch.isspace() or ch in '\\?#' for ch in value):
        return False
    try:
        endpoint = urlsplit(value)
        return (endpoint.scheme == 'https' and bool(endpoint.hostname) and endpoint.username is None
                and endpoint.password is None and endpoint.path in ('', '/') and not endpoint.query
                and not endpoint.fragment and endpoint.port != 0)
    except ValueError:
        return False


def _validate_huawei(config, section_path, *, capability=None):
    _validate_builtin(config, section_path, required=('app_key', 'app_secret', 'sender'))
    field = f'{section_path}.api_url'
    if not valid_huawei_sms_endpoint(config.get(field, 'https://smsapi.cn-north-4.myhuaweicloud.com:443')):
        raise ConfigurationError(field, '请填写短信应用的 HTTPS 接入地址')


BUILTIN_SMS_EXTENSIONS = {
    'aliyun': SMSConfigExtension(
        '阿里云', fields=(), connection_fields=(('region_id', '短信地域 ID', _region),),
        credential_targets=('region_id', 'access_key_id'),
        secret_labels=(('access_key_id', 'AccessKey ID'), ('access_key_secret', 'AccessKey Secret')),
        text_labels=(('sign_name', '短信签名'),),
        identifier_labels=(('template_code', '短信模板代码'),),
        validate=partial(_validate_builtin, required=('access_key_id', 'access_key_secret', 'sign_name')),
        capabilities=_BUILTIN_CAPABILITIES, verification_template_field='template_code',
        setup_fields=('access_key_id', 'access_key_secret', 'sign_name', 'template_code'),
    ),
    'tencent': SMSConfigExtension(
        '腾讯云', fields=(), connection_fields=(('region', '短信地域', _region),),
        credential_targets=('region', 'secret_id', 'sdk_app_id'),
        secret_labels=(('secret_id', 'SecretId'), ('secret_key', 'SecretKey')),
        text_labels=(('sign_name', '短信签名'),),
        identifier_labels=(('sdk_app_id', '短信应用 ID'), ('template_id', '短信模板 ID')),
        validate=partial(_validate_builtin, required=('secret_id', 'secret_key', 'sdk_app_id', 'sign_name')),
        capabilities=_BUILTIN_CAPABILITIES, verification_template_field='template_id',
        setup_fields=('secret_id', 'secret_key', 'sdk_app_id', 'sign_name', 'template_id'),
    ),
    'huawei': SMSConfigExtension(
        '华为云', fields=(), connection_fields=(('api_url', '短信 HTTPS 接入地址', valid_huawei_sms_endpoint),),
        credential_targets=('api_url', 'app_key', 'sender'), validate=_validate_huawei,
        secret_labels=(('app_key', 'APP Key'), ('app_secret', 'APP Secret')),
        text_labels=(('signature', '短信签名'),),
        identifier_labels=(('sender', '短信通道号'), ('template_id', '短信模板 ID')),
        capabilities=_BUILTIN_CAPABILITIES, verification_template_field='template_id',
        setup_fields=('app_key', 'app_secret', 'sender', 'template_id', 'signature', 'api_url'),
        optional_setup_fields=('signature', 'api_url'),
    ),
}


def sms_provider_extensions():
    from utils.sms.factory import SMSFactory

    result = {}
    for name, extension in provider_extensions('sms').items():
        if name == 'mock':
            continue
        provider = SMSFactory._providers[name]
        supported = frozenset(capability for capability in extension.capabilities & _CAPABILITY_LABELS.keys()
                              if _supports_capability(provider, capability))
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


def is_legacy_sms_provider(name):
    """Recognize an installed adapter that predates SMS configuration declarations."""
    from utils.sms.factory import SMSFactory

    provider = SMSFactory._providers.get(name) if isinstance(name, str) else None
    return provider is not None and not hasattr(provider, 'config_extension')


def validate_sms_provider(config, capability=None, *, provider_name=None):
    name = config.get('sms.provider') if provider_name is None else provider_name
    extension = sms_provider_extension(name, capability)
    if extension is None:
        label = _CAPABILITY_LABELS.get(capability)
        message = f'请选择支持{label}的实际短信服务商' if label else '请选择实际短信服务商'
        raise ConfigurationError('sms.provider', message)

    path = f'sms.{name}'
    if extension.validate is not None:
        try:
            extension.validate(config, path, capability=capability)
        except ConfigurationError:
            raise
        except Exception:
            raise ConfigurationError(path, '无法校验短信服务商配置。') from None
    if capability in _OTP_CAPABILITIES and extension.verification_template_field:
        template_field = f'{path}.{extension.verification_template_field}'
        template = config.get(template_field)
        if (type(template) is not int or template <= 0) and (not isinstance(template, str) or not template.strip()):
            raise ConfigurationError(template_field, '请填写已审核的短信验证码模板')
    return extension
