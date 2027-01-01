"""Deployment-selected OTP backends for the existing external sign-in factor."""

import re
from abc import ABC, abstractmethod
from copy import deepcopy
from functools import lru_cache
from inspect import signature
from pathlib import Path

from django.views.decorators.debug import sensitive_variables
from jsonschema import Draft7Validator
from referencing import Registry

from utils.config.config_manager import ConfigurationError
from utils.config.extensions import is_deferred_callback
from utils.config.schema_manifest import DRAFT7, _read_json
from utils.plugins import provider_classes


_SECTION = 'mfa.radius'
_ID = re.compile(r'[a-z][a-z0-9_-]{0,62}')
_DEFAULT_PROVIDER = 'radius'
_BUNDLED_RADIUS = Path(__file__).resolve().parents[1] / 'plugins' / 'mfa' / 'radius'
_SCALAR_TYPES = {'boolean', 'integer', 'number', 'string'}


class BaseOTPProvider(ABC):
    """Validate the OTP for an identity already bound by the application."""

    provider_type: str

    @staticmethod
    @abstractmethod
    def validate_config(section):
        """Validate provider-specific deployment settings without network access."""

    @staticmethod
    @abstractmethod
    def verify_otp(settings, *, realm, username, otp, has_realms):
        """Return a strict boolean from the provider, or raise on service failure."""


def _accepts(callback, *args, **kwargs):
    if is_deferred_callback(callback):
        return False
    try:
        signature(callback).bind(*args, **kwargs)
    except (ValueError, TypeError):
        return False
    return True


def _local_schema(value, *, public):
    if isinstance(value, dict):
        return ('$ref' not in value and (not public or value.get('writeOnly') is not True)
                and all(_local_schema(item, public=public) for item in value.values()))
    return not isinstance(value, list) or all(_local_schema(item, public=public) for item in value)


def _options_validator(plugin):
    builtin = plugin.id == _DEFAULT_PROVIDER
    if builtin and plugin.path != _BUNDLED_RADIUS.resolve():
        raise ValueError('The RADIUS ID is reserved for the bundled adapter')
    source = (plugin.path / 'schema.json').resolve()
    if not source.is_relative_to(plugin.path):
        raise ValueError('The OTP schema must be shipped with its adapter')
    document = _read_json(source)
    schema = document['dataSchema']
    if schema.get('$schema', DRAFT7) != DRAFT7 or not _local_schema(schema, public=not builtin):
        raise ValueError('Use a self-contained Draft 7 schema for the OTP adapter')
    Draft7Validator.check_schema(schema)
    segments = _SECTION.split('.')
    if not builtin:
        segments += ['providers', plugin.id]
    for part in segments:
        schema = schema['properties'][part]
    fields = schema['properties']
    if schema.get('type') != 'object':
        raise ValueError('The OTP configuration must declare an object')
    if builtin:
        secret = fields.get('secret', {})
        if (document.get('id') != _SECTION or secret.get('writeOnly') is not True
                or secret.get('type') != 'string' or 'default' in secret):
            raise ValueError('The RADIUS shared secret must remain write-only')
    elif (schema.get('additionalProperties') is not False or schema.get('patternProperties')
          or any(not isinstance(field, dict) or field.get('type') not in _SCALAR_TYPES for field in fields.values())
          or any(field.get('secret') is True or field.get('ui:widget') == 'password'
                 for field in document.get('uiSchema', {}).get('fields', {}).values())):
        # Third-party credentials belong to the provider's deployment environment.
        raise ValueError('External OTP provider options must declare public scalar fields')
    return Draft7Validator(schema, registry=Registry(),
                           format_checker=Draft7Validator.FORMAT_CHECKER if builtin else None)


@lru_cache(maxsize=1)
def _registry():
    available, rejected = {}, {}

    def failed(name):
        available.pop(name, None)
        rejected[name] = 'provider-import'

    for name, provider in provider_classes('mfa', BaseOTPProvider, failed):
        if name in rejected:
            continue
        if (name in available or getattr(provider, 'provider_type', None) != name
                or provider.__plugin__.capabilities != ('otp',)
                or not _accepts(provider.validate_config, {})
                or not _accepts(provider.verify_otp, None, realm='', username='', otp='', has_realms=False)):
            available.pop(name, None)
            rejected[name] = 'provider-interface'
            continue
        try:
            validator = _options_validator(provider.__plugin__)
        except Exception:
            rejected[name] = 'provider-interface'
        else:
            available[name] = provider, validator
    return available, rejected


def otp_provider_statuses(*, initialize=True):
    """Return registry status without loading deployment credentials."""
    if not initialize and not _registry.cache_info().currsize:
        return ()
    available, rejected = _registry()
    return tuple(
        {'id': name, 'status': 'rejected' if name in rejected else 'available', 'reason': rejected.get(name, '')}
        for name in sorted(available.keys() | rejected.keys())
    )


@sensitive_variables()
def _configured_backend(config):
    section = config.get(_SECTION, {})
    if not isinstance(section, dict):
        raise ConfigurationError(_SECTION, '此项必须为映射')
    enabled = section.get('enabled', False)
    if type(enabled) is not bool:
        raise ConfigurationError(f'{_SECTION}.enabled', '此项必须为布尔值')
    if not enabled:
        return None

    name = section.get('provider', _DEFAULT_PROVIDER)
    if not isinstance(name, str) or not _ID.fullmatch(name):
        raise ConfigurationError(f'{_SECTION}.provider', '请选择已安装的外部 OTP 服务商。')
    backend = _registry()[0].get(name)
    if backend is None:
        raise ConfigurationError(f'{_SECTION}.provider', '所选外部 OTP 服务商不可用。')
    provider, validator = backend

    builtin = name == _DEFAULT_PROVIDER
    if builtin:
        path = _SECTION
        options = {key: value for key, value in section.items() if key not in ('enabled', 'provider', 'providers')}
    else:
        path = f'{_SECTION}.providers.{name}'
        configured = section.get('providers', {})
        if not isinstance(configured, dict):
            raise ConfigurationError(f'{_SECTION}.providers', '此项必须为映射')
        options = configured.get(name, {})
        if not isinstance(options, dict):
            raise ConfigurationError(path, '此项必须为映射')
        if not validator.is_valid(options):
            raise ConfigurationError(path, '请核对外部 OTP 服务商的公开配置。')

    try:
        settings = provider.validate_config(deepcopy(options))
    except ConfigurationError:
        # Keep the built-in validator's established field-specific deployment diagnostics.
        if builtin:
            raise
    except Exception:
        pass
    else:
        if not builtin or validator.is_valid({'enabled': enabled, **options}):
            return provider, settings
    raise ConfigurationError(path, '无法校验外部 OTP 服务商配置。') from None


def validate_external_otp_config(config):
    _configured_backend(config)


@sensitive_variables()
def verify_external_otp(config, realm, username, otp):
    backend = _configured_backend(config)
    if backend is None:
        return False
    provider, settings = backend
    try:
        decision = provider.verify_otp(settings, realm=realm, username=username, otp=otp, has_realms=config.has_realms)
    except Exception:
        raise RuntimeError('External OTP provider failed') from None
    if type(decision) is not bool:
        raise RuntimeError('External OTP provider returned an invalid result')
    return decision
