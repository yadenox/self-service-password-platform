"""Read an installed authentication plugin's local configuration schema."""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from django.views.decorators.debug import sensitive_variables
from jsonschema import Draft7Validator
from referencing import Registry

from utils.config.config_manager import ConfigurationError
from utils.config.extensions import ConfigExtension, LoginCredentials
from utils.config.provider_locale import localize_extension
from utils.config.schema_catalog import DRAFT7, field_from_declaration, validate_field
from utils.config.schema_manifest import _read_json, validate_plugin_schema_document


_NAME = re.compile(r'[a-z][a-z0-9_-]*')
_ENVIRONMENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
_SETUP_REFERENCES = {'text', 'textarea', 'choice', 'identifier'}
_SETUP_LISTS = {'string_list', 'choices'}
_SETUP_KINDS = _SETUP_REFERENCES | _SETUP_LISTS | {'boolean', 'integer'}
_MISSING = object()


@dataclass(frozen=True)
class AuthenticationSetupField:
    path: str
    environment: str
    kind: str
    required: bool = True
    write_when_unset: bool = False
    lowercase: bool = False
    field: object = None


@dataclass(frozen=True)
class AuthenticationSchemaExtension(ConfigExtension):
    """A provider's configuration fields derived from its packaged schema."""

    setup_fields: tuple[AuthenticationSetupField, ...] | None = None


@dataclass(frozen=True)
class AuthenticationSchemaCredentials(LoginCredentials):
    """Retain the existing credential editor and callback contract for migrated providers."""

    setup_fields: tuple[AuthenticationSetupField, ...] | None = None
    validate_schema: Callable | None = None


def _has_reference(value):
    if isinstance(value, dict):
        return '$ref' in value or any(map(_has_reference, value.values()))
    return isinstance(value, list) and any(map(_has_reference, value))


def _properties(schema, prefix=''):
    for name, rule in schema.get('properties', {}).items():
        if not isinstance(rule, dict):
            continue
        path = prefix + name
        yield path, rule
        yield from _properties(rule, path + '.')


def _required_paths(schema, prefix='', *, include_alternatives=False):
    if isinstance(schema, dict):
        yield from (prefix + name for name in schema.get('required', ()))
        for name, rule in schema.get('properties', {}).items():
            yield from _required_paths(rule, f'{prefix}{name}.', include_alternatives=include_alternatives)
        keywords = ('allOf', 'anyOf', 'oneOf') if include_alternatives else ('allOf',)
        for keyword in keywords:
            for rule in schema.get(keyword, ()):
                yield from _required_paths(rule, prefix, include_alternatives=include_alternatives)
        if include_alternatives:
            for keyword in ('then', 'else'):
                yield from _required_paths(schema.get(keyword), prefix, include_alternatives=True)


def _parents_and_paths(paths):
    result = set()
    for path in paths:
        parts = path.split('.')
        result.update('.'.join(parts[:end]) for end in range(1, len(parts) + 1))
    return result


def authentication_setup_fields(provider_class, login):
    """Return environment bindings for an installed adapter, or None for deployment-only setup."""
    extension = getattr(provider_class, 'config_extension', None)
    if isinstance(extension, (AuthenticationSchemaExtension, AuthenticationSchemaCredentials)):
        return extension.setup_fields
    if any(not isinstance(item.environment, str) or not _ENVIRONMENT.fullmatch(item.environment)
           for item in login.required):
        return None
    return tuple(AuthenticationSetupField(item.name, item.environment, item.kind) for item in login.required)


def _setup_fields(provider, group, fields, login, metadata, *, compatibility=False):
    declared = {item.name: item for item in login.required}
    field_map = {field.path: field for field in fields}
    rules = metadata.get('setup', {})
    if not isinstance(rules, dict) or not set(rules) <= set(declared) | set(field_map):
        raise ValueError('Authentication setup must identify declared fields.')

    schema_required = set(_required_paths(group))
    required = set(declared) | {path for path in schema_required if _parents_and_paths((path,)) <= schema_required}
    extra = (path for path in field_map if not compatibility or path in rules or path in required)
    paths = (*declared, *(path for path in extra if path not in declared))
    bindings = []
    for path in paths:
        rule = rules.get(path, {})
        if (not isinstance(rule, dict) or set(rule) - {'environment', 'writeWhenUnset', 'lowercase'}
                or any(type(rule.get(key, False)) is not bool for key in ('writeWhenUnset', 'lowercase'))):
            raise ValueError('Invalid authentication setup field.')
        field, original = field_map.get(path), declared.get(path)
        kind = original.kind if original is not None else field.kind
        if kind not in _SETUP_KINDS or field is not None and field.secret and kind not in _SETUP_REFERENCES:
            continue
        if rule.get('lowercase') and (kind not in _SETUP_LISTS or field is not None and field.secret):
            raise ValueError('Lowercase setup values require a public list field.')
        default_environment = original.environment if original else ''
        if not default_environment and (not compatibility or original is None and path in required):
            suffix = (provider + '_' + path).upper().replace('-', '_').replace('.', '_')
            default_environment = 'SSPP_AUTH_' + suffix
        environment = rule.get('environment', default_environment)
        if not isinstance(environment, str) or not _ENVIRONMENT.fullmatch(environment):
            continue
        bindings.append(AuthenticationSetupField(path, environment, kind, path in required,
                                                 rule.get('writeWhenUnset', False), rule.get('lowercase', False), field))

    covered = _parents_and_paths(binding.path for binding in bindings)
    if not required <= covered or len({item.environment for item in bindings}) != len(bindings):
        return None
    return tuple(bindings)


def _schema_fields(section, properties, declarations, validators):
    prefix = section + '.'
    for path, ui in declarations.items():
        relative = path.removeprefix(prefix)
        if not path.startswith(prefix) or relative not in properties:
            raise ValueError('An authentication UI field must belong to its provider section.')
        rule = properties[relative]
        if ui.get('dynamic_kind'):
            raise ValueError('An authentication plugin must declare a stable field type.')
        yield field_from_declaration(path, rule, ui, instance_path=relative, credential_targets=(),
                                     required_on_target_change=rule.get('writeOnly') is True,
                                     validator=validators.get(relative))


def _read_authentication_schema(provider, directory, *, compatibility=False):
    if not isinstance(provider, str) or _NAME.fullmatch(provider) is None:
        raise ValueError('Invalid authentication plugin ID.')
    directory = Path(directory).resolve()
    source = (directory / 'schema.json').resolve()
    if source.parent != directory:
        raise ValueError('The authentication schema must be shipped with the plugin.')
    document = _read_json(source)
    section = f'oauth_providers.{provider}'
    schema = document.get('dataSchema') if isinstance(document, dict) else None
    if (not isinstance(schema, dict) or document.get('id') != section
            or schema.get('$schema') != DRAFT7 or _has_reference(schema)):
        raise ValueError('Use a self-contained Draft 7 schema for this authentication plugin.')
    aliases = (f'oauth.user_identifier_mapping.{provider}',) if compatibility else ()
    validate_plugin_schema_document(document, section=section, aliases=aliases)
    if not isinstance(document.get('provider', {}), dict) or 'uiSchema' not in document:
        raise ValueError('Invalid authentication provider metadata.')
    group = schema['properties']['oauth_providers']['properties'][provider]
    if group.get('type') != 'object':
        raise ValueError('An authentication schema must declare a provider object.')
    return source, section, document, group


def _write_only_marked(value):
    if isinstance(value, dict):
        return value.get('writeOnly') is True or any(map(_write_only_marked, value.values()))
    return isinstance(value, list) and any(map(_write_only_marked, value))


def _check_projection(section, group, properties, declarations, login):
    prefix = section + '.'
    paths = {path.removeprefix(prefix) for path in declarations if path.startswith(prefix)}
    required = set(_required_paths(group, include_alternatives=True)) | {field.name for field in login.required}
    if not required <= _parents_and_paths(paths):
        raise ValueError('Every required authentication setting must be available in the form.')
    private = {path for path, rule in properties.items() if rule.get('writeOnly') is True}
    if group.get('writeOnly') is True or not private <= paths:
        raise ValueError('Every authentication credential must have a UI field declaration.')
    schema_keywords = ('if', 'then', 'else', 'not', 'allOf', 'anyOf', 'oneOf', 'items', 'additionalProperties',
                       'patternProperties', 'dependencies')
    for rule in (group, *properties.values()):
        if rule.get('writeOnly') is True:
            continue
        if any(_write_only_marked(rule.get(key)) for key in schema_keywords):
            raise ValueError('Declare write-only authentication values directly on their fields.')
    public = paths - private
    identifiers = {field.name for field in login.required if field.application_id}
    if not identifiers <= public or not set(login.identity_fields) <= public:
        raise ValueError('OAuth identity fields must be declared as public fields in the schema.')
    return public, identifiers


def _check_targets(targets, public, identifiers, *, has_credentials):
    if not isinstance(targets, (tuple, list)) or any(
        not isinstance(target, str) or _NAME.fullmatch(target) is None or target not in public for target in targets
    ) or len(set(targets)) != len(targets):
        raise ValueError('Authentication credentials must bind to public provider fields in the schema.')
    if has_credentials and (not targets or not identifiers <= set(targets)):
        raise ValueError('Authentication credentials must bind to all declared application identifiers.')
    return tuple(targets)


def _field_credential_targets(prefix, field, declarations):
    ui = declarations[prefix + field.path]
    if 'credential_targets' not in ui:
        return None
    values = ui['credential_targets']
    if (not field.secret or not isinstance(values, list)
            or not all(isinstance(value, str) and value.startswith(prefix) for value in values)):
        raise ValueError('Invalid authentication credential destinations.')
    return tuple(value.removeprefix(prefix) for value in values)


def compatibility_credentials(provider, login, *, source, validators=None):
    """Project a migrated provider's editable fields without changing its deployed settings contract."""
    source, section, document, group = _read_authentication_schema(provider, Path(source).parent, compatibility=True)
    all_declarations = document['uiSchema']['fields']
    properties = dict(_properties(group))
    public, identifiers = _check_projection(section, group, properties, all_declarations, login)
    prefix = section + '.'
    declarations = {
        path: ui for path, ui in all_declarations.items()
        if path.startswith(prefix) and path.removeprefix(prefix) not in identifiers
    }
    field_validators = {field.name: field.validator for field in login.required if field.validator is not None}
    field_validators.update(validators or {})
    fields = tuple(_schema_fields(section, properties, declarations, field_validators))
    destinations = set()
    for field in fields:
        paths = _field_credential_targets(prefix, field, declarations)
        if field.secret:
            destinations.add(_check_targets(paths, public, identifiers, has_credentials=True))
    if len(destinations) != 1:
        raise ValueError('Migrated authentication credentials must retain their declared destinations.')
    targets = destinations.pop()
    metadata = document.get('provider', {})
    if 'credential_targets' in metadata and _check_targets(
        metadata['credential_targets'], public, identifiers, has_credentials=True,
    ) != targets:
        raise ValueError('Conflicting authentication credential destinations.')
    setup = _setup_fields(provider, group, fields, login, metadata, compatibility=True)
    # Historical schemas apply in the editor. Declared required rules also apply when enabling login.
    required = set(_required_paths(group, include_alternatives=True))
    required_fields = tuple(field for field in fields if field.path in required)
    validate = _configuration_validator(section, group, properties, required_fields) if required else None
    extension = AuthenticationSchemaCredentials(login.admin_label or login.label, realm_fields=fields,
                                                credential_targets=targets, setup_fields=setup,
                                                validate_schema=validate)
    return localize_extension(extension, source=source, section=section, field_keys=declarations,
                              label_key=document.get('manifest', {}).get('labelKey', 'module.label'))


def _configuration_validator(section, group, properties, fields):
    validator = Draft7Validator(group, registry=Registry())

    @sensitive_variables()
    def validate(config):
        values = config.get(section, {})
        error = next(validator.iter_errors(values), None)
        if error is not None:
            path = list(error.absolute_path)
            if error.validator == 'required':
                path.append(next(name for name in error.validator_value if name not in error.instance))
            relative = '.'.join(map(str, path))
            field_path = f'{section}.{relative}' if relative in properties else section
            raise ConfigurationError(field_path, '请核对认证平台配置。') from None
        for field in fields:
            path = f'{section}.{field.path}'
            value = config.get(path, _MISSING)
            if value is not _MISSING and not validate_field(field, value):
                raise ConfigurationError(path, '请核对认证平台配置。')
    return validate


def authentication_schema(provider, login, *, directory):
    """Bind configuration and identity destination checks to a trusted OAuth login."""
    source, section, document, group = _read_authentication_schema(provider, directory)
    metadata = document.get('provider', {})
    declarations = document['uiSchema']['fields']
    deployment_only = metadata.get('deploymentOnly', False)
    if type(deployment_only) is not bool or deployment_only and (login.protocol != 'saml' or declarations):
        raise ValueError('Invalid deployment-only authentication schema.')
    if deployment_only:
        # SAML trust anchors and signing keys are maintained at deployment.
        return login, None
    label = group.get('title', document.get('title', login.admin_label or login.label))
    if not isinstance(label, str) or not label.strip():
        raise ValueError('An authentication provider must have a title.')
    properties = dict(_properties(group))
    public, identifiers = _check_projection(section, group, properties, declarations, login)
    fields = tuple(_schema_fields(section, properties, declarations, {}))
    targets = _check_targets(metadata.get('credential_targets', ()), public, identifiers,
                             has_credentials=any(field.secret for field in fields))
    for field in fields:
        declared_targets = _field_credential_targets(section + '.', field, declarations)
        if declared_targets is not None and declared_targets != targets:
            raise ValueError('Conflicting authentication credential destinations.')

    setup = _setup_fields(provider, group, fields, login, metadata)
    extension = AuthenticationSchemaExtension(label, realm_fields=fields, credential_targets=targets,
                                              capabilities=frozenset({'login'}), setup_fields=setup)
    extension = localize_extension(extension, source=source, section=section, field_keys=declarations,
                                   label_key=metadata.get('labelKey', 'module.label'),
                                   group_key=metadata.get('groupKey', 'group.title'))
    destinations = tuple(target for target in targets if target not in identifiers)
    identity_fields = tuple(dict.fromkeys(login.identity_fields + destinations))
    validate = _configuration_validator(section, group, properties, fields)
    return replace(login, identity_fields=identity_fields, validate_schema=validate, validate_in_development=True), extension
