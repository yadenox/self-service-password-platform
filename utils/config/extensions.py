"""Discover configuration extensions shipped with the application's code."""

from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import KW_ONLY, dataclass, replace
from importlib import import_module
from inspect import isabstract, isasyncgenfunction, iscoroutinefunction, isgeneratorfunction
from logging import getLogger
from pkgutil import iter_modules
import re
from typing import TYPE_CHECKING

from utils.config.config_manager import ConfigurationError
from utils.config.module_registry import ModuleMetadata, module_catalog, module_diagnostics, module_extensions
from utils.config.realms import use_realm

if TYPE_CHECKING:
    from utils.config.managed import ManagedField


logger = getLogger(__name__)
_NAME = re.compile(r'[a-z][a-z0-9_-]*')
_PATH = re.compile(r'[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)*')
_FIELD_KINDS = {'text', 'textarea', 'integer', 'boolean', 'choice', 'integer_list', 'string_list', 'choices', 'json'}
_FIELD_CATEGORIES = {'module': 'extensions', 'oauth': 'directory', 'sms': 'notifications'}
_MISSING = object()


@dataclass(frozen=True)
class ConfigExtension:
    """Describe the relative fields and credential destinations of a section."""

    label: str
    _: KW_ONLY
    fields: tuple['ManagedField', ...] = ()
    realm_fields: tuple['ManagedField', ...] = ()
    credential_targets: tuple[str, ...] = ()
    validate: Callable | None = None
    capabilities: frozenset[str] = frozenset()
    verification_template_field: str | None = None


class LoginCredentials(ConfigExtension):
    """Use the identifiers and realm restrictions from the provider's OAuthLogin."""


def is_deferred_callback(target):
    """A synchronous caller needs the result, not a coroutine or generator."""
    return any(iscoroutinefunction(fn) or isasyncgenfunction(fn) or isgeneratorfunction(fn)
               for fn in (target, getattr(target, '__call__', None)))


def _valid_name(value):
    return isinstance(value, str) and _NAME.fullmatch(value) is not None


def _valid_path(value):
    return isinstance(value, str) and _PATH.fullmatch(value) is not None


def _import_extensions(package, *, suffix='', on_error=None):
    try:
        package_path = import_module(package).__path__
    except ModuleNotFoundError as error:
        if error.name != package:
            logger.warning('Could not import extension package %s', package)
        return
    except Exception:
        logger.warning('Could not import extension package %s', package)
        return
    for entry in iter_modules(package_path):
        name = entry.name.removesuffix(suffix) if suffix else entry.name
        if not _valid_name(name) or suffix and not entry.name.endswith(suffix):
            continue
        try:
            yield name, import_module(f'{package}.{entry.name}')
        except Exception:
            logger.warning('Could not import extension module %s.%s', package, entry.name)
            if on_error is not None:
                on_error(name)


def discover_provider_classes(package, base_class, *, suffix='_provider', on_error=None):
    """Yield only unambiguous concrete implementations defined in their named module."""
    for name, module in _import_extensions(package, suffix=suffix, on_error=on_error):
        classes = {
            value for value in vars(module).values()
            if isinstance(value, type) and value is not base_class
            and issubclass(value, base_class) and value.__module__ == module.__name__
            and not isabstract(value)
        }
        if len(classes) == 1:
            yield name, next(iter(classes))
        else:
            logger.warning('Expected one provider implementation in %s', module.__name__)
            if on_error is not None:
                on_error(name)


def add_provider(registry, name, provider, base_class):
    if (not _valid_name(name) or not isinstance(provider, type) or provider is base_class
            or not issubclass(provider, base_class) or isabstract(provider)):
        raise ValueError('Invalid provider registration')
    if name in registry and registry[name] is not provider:
        raise ValueError('Duplicate provider registration')
    registry[name] = provider


def _overlaps(left, right):
    return left == right or left.startswith(right + '.') or right.startswith(left + '.')


def _valid_field(item, field_class, *, category):
    return (
        isinstance(item, field_class) and _valid_path(item.path) and not item.credential_targets
        and isinstance(item.kind, str) and item.kind in _FIELD_KINDS
        and item.category in ('', category)
        and (item.module == '' or _valid_name(item.module) and len(item.module) <= 63)
        and all(isinstance(value, str) and value.strip() and value.isprintable() for value in (item.label, item.group))
        and (item.validator is None or callable(item.validator) and not is_deferred_callback(item.validator))
        and (item.kind != 'json' or item.validator is not None)
        and (item.kind not in ('choice', 'choices') or isinstance(item.choices, tuple) and all(
            isinstance(choice, tuple) and len(choice) == 2 and all(isinstance(value, str) for value in choice)
            for choice in item.choices
        ))
    )


def _valid_extension(extension, *, kind):
    from utils.config.managed import ManagedField, _valid

    if (not isinstance(extension, ConfigExtension) or not isinstance(extension.label, str)
            or not extension.label.strip() or not extension.label.isprintable()
            or not isinstance(extension.fields, tuple) or not isinstance(extension.realm_fields, tuple)
            or not isinstance(extension.credential_targets, tuple)
            or not all(_valid_path(path) for path in extension.credential_targets)
            or len(set(extension.credential_targets)) != len(extension.credential_targets)
            or not isinstance(extension.capabilities, frozenset)
            or not all(_valid_name(name) for name in extension.capabilities)
            or extension.validate is not None and (not callable(extension.validate) or is_deferred_callback(extension.validate))
            or extension.verification_template_field is not None and not _valid_path(extension.verification_template_field)
            or kind == 'sms' and extension.realm_fields):
        return False
    items = extension.fields + extension.realm_fields
    if not all(_valid_field(item, ManagedField, category=_FIELD_CATEGORIES[kind]) for item in items):
        return False
    paths = [item.path for item in items]
    if any(_overlaps(path, other) for index, path in enumerate(paths) for other in paths[index + 1:]):
        return False
    for item in items:
        try:
            valid_default = item.default is None or (item.secret and item.default == '') or _valid(item, item.default)
        except Exception:
            valid_default = False
        if not valid_default:
            return False
        if item.secret and (item.kind not in ('text', 'textarea')
                            or not item.read_only and not extension.credential_targets
                            or item.allow_default_target
                            or any(_overlaps(item.path, target) for target in extension.credential_targets)):
            return False
    return True


def _providers(kind):
    if kind == 'sms':
        from utils.sms.factory import SMSFactory

        return SMSFactory._providers
    if kind == 'oauth':
        from utils.oauth.factory import OAuthFactory

        return OAuthFactory._providers
    raise ValueError('Unknown provider kind')


def provider_extensions(kind):
    """Return the explicit configuration declarations of registered providers."""
    result = {}
    for name, provider in _providers(kind).items():
        extension = vars(provider).get('config_extension')
        if extension is None:
            continue
        # Packaged SMS providers still describe their fields with label tuples.
        legacy_sms = False
        if kind == 'sms' and not getattr(extension, 'fields', None):
            from utils.config.sms_provider_contracts import BUILTIN_SMS_EXTENSIONS

            legacy_sms = BUILTIN_SMS_EXTENSIONS.get(name) is extension
        if _valid_extension(extension, kind=kind) and (extension.fields or extension.realm_fields or legacy_sms):
            result[name] = extension
        else:
            logger.warning('Invalid configuration extension for %s provider %s', kind, name)
    return result


def unmanaged_providers(kind):
    ignored = {'mock'} if kind == 'sms' else set()
    return tuple(sorted(_providers(kind).keys() - ignored - provider_extensions(kind).keys()))


def login_credential_extensions():
    # The identity editor projects these fields alongside the pinned login identifiers.
    return {name: extension for name, extension in provider_extensions('oauth').items()
            if isinstance(extension, LoginCredentials)}


def _sections(config):
    for root, declarations in (
        ('extensions', module_extensions()),
        ('sms', provider_extensions('sms').items()),
        ('oauth_providers', provider_extensions('oauth').items()),
    ):
        for name, extension in declarations:
            if root == 'oauth_providers' and isinstance(extension, LoginCredentials):
                continue
            path = f'{root}.{name}'
            global_fields, realm_fields = extension.fields, extension.realm_fields
            is_module = root == 'extensions'
            deployment_only = is_module and extension.validate is not None and not (global_fields or realm_fields)
            if root == 'oauth_providers':
                global_fields, realm_fields = (), global_fields + realm_fields
            if root == 'sms' or not config.has_realms:
                yield path, None, extension, global_fields + realm_fields, is_module
                continue
            if global_fields or deployment_only:
                yield path, None, extension, global_fields, is_module
            if realm_fields or root == 'oauth_providers' or deployment_only:
                for realm in config.realm_names():
                    yield f'realms.{realm}.{path}', realm, extension, realm_fields, is_module


def extension_fields(section, extension, fields, *, group_label=None):
    for item in fields:
        group = extension.label if item.group == '常规' else item.group
        targets = tuple(f'{section}.{target}' for target in extension.credential_targets) if item.secret else ()
        yield replace(item, path=f'{section}.{item.path}', group=group_label or f'{group} ({section})',
                      credential_targets=targets, yaml_first=True)


def managed_extension_fields(config):
    """Use the same extension fields for drafts, deployment projection and destination checks."""
    from apps.password_manager.office_notifications import managed_office_message_fields

    yield from managed_office_message_fields(config)
    for section, _, extension, fields, _ in _sections(config):
        yield from extension_fields(section, extension, fields)


def validate_config_extensions(config):
    """Validate nonempty extension sections. Modules may declare deployment-only validation."""
    from utils.config.managed import _valid

    for diagnostic in module_diagnostics(config):
        if diagnostic['severity'] == 'error':
            raise ConfigurationError(diagnostic['path'], diagnostic['message'])

    data = config.to_dict()
    for section, realm, extension, fields, is_module in _sections(config):
        values = config._lookup(data, section.split('.'), _MISSING)
        if values is _MISSING:
            continue
        if not isinstance(values, dict):
            raise ConfigurationError(section, '扩展配置项必须为映射。')
        scope = use_realm(realm, config=config) if realm is not None else nullcontext()
        with scope:
            for item in extension_fields(section, extension, fields):
                value = config._lookup(data, item.path.split('.'), _MISSING)
                if value is _MISSING or item.secret and value == '':
                    continue
                if not _valid(item, value):
                    raise ConfigurationError(item.path, '扩展配置值不符合字段要求。')
            if values and (fields or is_module) and extension.validate is not None:
                try:
                    extension.validate(config, section, capability=None)
                except ConfigurationError:
                    raise
                except Exception:
                    raise ConfigurationError(section, '无法校验扩展配置。') from None


def validate_extension_destination_changes(baseline, effective, overrides, fields):
    """Keep an inherited deployment secret bound to its deployment destination."""
    from utils.config.managed import extension_target_value, same_config_value

    data = baseline.to_dict()
    candidate = effective.to_dict()
    schema = {item.path: item for item in fields}
    for item in fields:
        if not item.secret or not item.credential_targets:
            continue
        previous = baseline._lookup(data, item.path.split('.'), None)
        if not previous and not item.required_on_target_change:
            continue
        if overrides.get(item.path, previous) != previous:
            continue
        for path in item.credential_targets:
            if not same_config_value(extension_target_value(candidate, path, schema),
                                     extension_target_value(data, path, schema)):
                raise ConfigurationError(item.path, '修改部署凭据使用目标时，请同时提供新的凭据。')
