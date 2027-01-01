"""Load a trusted SMS provider's configuration and UI contract."""

import json
import re
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from django.views.decorators.debug import sensitive_variables
from jsonschema import Draft7Validator
from referencing import Registry

from utils.config.config_manager import ConfigurationError
from utils.config.schema_catalog import DRAFT7, field_from_declaration, validate_field
from utils.config.schema_manifest import bundled_document, rejected_plugin_schemas, validate_plugin_schema_document
from utils.config.sms_provider_contracts import SchemaSMSConfigExtension, _BUILTIN_CAPABILITIES, accepts_arguments


_NAME = re.compile(r"[a-z][a-z0-9_-]*")
_PATH = re.compile(r"[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)*")
_SCALARS = {"text", "textarea", "choice", "integer", "boolean"}
_MISSING = object()


def sms_extension_from_plugin(plugin, *, validate_values=None, field_validators=None):
    """Load the configuration contract packaged with a discovered SMS adapter."""
    if f"sms/{plugin.id}" in rejected_plugin_schemas():
        raise ValueError("The SMS plugin's configuration schema was rejected.")
    return sms_extension_from_schema(plugin.id, source=plugin.path / 'schema.json',
                                     validate_values=validate_values, field_validators=field_validators)


def _property(schema, path):
    for part in path.split('.'):
        schema = schema['properties'][part]
    return schema


def _required(schema, path):
    for part in path.split('.'):
        if part not in schema.get('required', ()):
            return False
        schema = schema['properties'][part]
    return True


def _uses_reference(value):
    if isinstance(value, dict):
        return '$ref' in value or any(_uses_reference(nested) for nested in value.values())
    return isinstance(value, list) and any(_uses_reference(nested) for nested in value)


def _schema_nodes(schema, path=''):
    if not isinstance(schema, dict):
        return
    yield path, schema
    prefix = path + '.' if path else ''
    for name, property_schema in schema.get('properties', {}).items():
        yield from _schema_nodes(property_schema, prefix + name)
    for keyword in ('allOf', 'anyOf', 'oneOf'):
        for variant in schema.get(keyword, ()):
            yield from _schema_nodes(variant, path)
    for keyword in ('if', 'then', 'else'):
        yield from _schema_nodes(schema.get(keyword), path)
    for dependency in schema.get('dependencies', {}).values():
        yield from _schema_nodes(dependency, path)
    for keyword in ('additionalProperties', 'additionalItems'):
        yield from _schema_nodes(schema.get(keyword), prefix + '*')
    for variant in schema.get('patternProperties', {}).values():
        yield from _schema_nodes(variant, prefix + '*')
    items = schema.get('items', ())
    for item in items if isinstance(items, list) else (items,):
        yield from _schema_nodes(item, prefix + '*')


def _paths(values, *, allowed, message):
    if (not isinstance(values, (list, tuple)) or any(not isinstance(value, str) or value not in allowed for value in values)
            or len(set(values)) != len(values)):
        raise ValueError(message)
    return tuple(values)


def _bindings(section, fields, ui_fields, default_targets):
    all_paths = {field.path for field in fields}
    public = {field.path for field in fields if not field.secret}
    targets = _paths(default_targets, allowed=public, message='An SMS credential must be bound to declared public fields.')
    credentials = {}
    for field in fields:
        ui = ui_fields[f'{section}.{field.path}']
        listed = ui.get('credential_targets')
        if not field.secret:
            if listed is not None or field.allow_default_target or field.required_on_target_change:
                raise ValueError('Only a write-only SMS field may declare credential targets.')
            continue
        if type(field.allow_default_target) is not bool or type(field.required_on_target_change) is not bool:
            raise ValueError('An SMS credential must declare boolean target settings.')
        if listed is None and 'credential_targets' not in ui:
            bound = targets
        else:
            allowed = {f'{section}.{path}' for path in all_paths - {field.path}}
            bound = tuple(path.removeprefix(f'{section}.') for path in _paths(
                listed, allowed=allowed, message='SMS credentials must target declared fields in their provider section.',
            ))
        if not bound:
            raise ValueError('An SMS credential must be bound to declared public fields.')
        credentials[field.path] = bound

    def check_ancestry(path, trail):
        if path in trail:
            raise ValueError('SMS credential targets cannot form a cycle.')
        for target in credentials[path]:
            if target in credentials:
                check_ancestry(target, trail | {path})

    for path in credentials:
        check_ancestry(path, set())
    return targets, tuple(replace(field, credential_targets=credentials.get(field.path, ())) for field in fields)


def _fields(section, provider, label, group, ui_fields, field_validators):
    if field_validators is None:
        field_validators = {}
    prefix = section + '.'
    if (not isinstance(field_validators, dict)
            or any(not isinstance(path, str) or prefix + path not in ui_fields or not accepts_arguments(callback, None)
                   for path, callback in field_validators.items())):
        raise ValueError('SMS field validators must name declared fields and be synchronous.')
    fields, dynamic = [], {}
    for full_path, ui in ui_fields.items():
        path = full_path.removeprefix(prefix)
        if not _PATH.fullmatch(path):
            raise ValueError('Invalid SMS configuration field path.')
        schema = _property(group, path)
        ui = {**ui, 'visibleWhen': ui.get('visibleWhen', {'path': 'sms.provider', 'equals': provider})}
        if ui.get('group') == f'{label} ({section})':
            ui['group'] = '常规'
        options = {'validator': field_validators.get(path), 'credential_targets': ()}
        field = field_from_declaration(full_path, schema, ui, instance_path=path, **options)
        fields.append(field)
        if ui.get('dynamic_kind'):
            alternate = 'text' if field.kind == 'integer' else 'integer'
            dynamic[path] = field_from_declaration(full_path, schema, ui, instance_path=path, kind=alternate, **options)
    return tuple(fields), dynamic


def _check_field_coverage(group, fields, ui_fields, section):
    known = {field.path for field in fields}
    secrets = {field.path for field in fields if field.secret}
    json_fields = {field.path for field in fields if field.kind == 'json'}
    required, write_only = set(), set()
    for path, schema in _schema_nodes(group):
        prefix = path + '.' if path else ''
        required.update(prefix + name for name in schema.get('required', ()))
        for names in schema.get('dependencies', {}).values():
            if isinstance(names, list):
                required.update(prefix + name for name in names)
        if schema.get('writeOnly') is True:
            write_only.add(path)
        if path in secrets and 'default' in schema:
            raise ValueError('A write-only SMS field cannot have a default.')
    if secrets != write_only or any(_property(group, path).get('writeOnly') is not True for path in write_only & known):
        raise ValueError('Every write-only SMS field must have a UI field declaration.')
    for path in required:
        covered = (path in known or any(key.startswith(path + '.') for key in known)
                   or any(path.startswith(key + '.') for key in json_fields))
        if not covered:
            raise ValueError('Every required SMS field must have a UI field declaration.')
    public_paths = {f'{section}.{path}' for path in known - secrets}
    for ui in ui_fields.values():
        condition = ui.get('visibleWhen')
        if condition is not None and condition['path'] != 'sms.provider' and condition['path'] not in public_paths:
            raise ValueError('SMS field visibility must refer to a declared public field or the provider chooser.')
    return required


def sms_extension_from_schema(provider, *, source=None, validate_values=None, field_validators=None):
    """Build an SMS contract from a trusted, self-contained Draft 7 document."""
    if not isinstance(provider, str) or not _NAME.fullmatch(provider):
        raise ValueError('Invalid SMS provider ID.')
    takes_capability = accepts_arguments(validate_values, '', {}, capability='verification')
    if validate_values is not None and not (takes_capability or accepts_arguments(validate_values, '', {})):
        raise ValueError('SMS value validation must be a synchronous callable accepting a path and values.')
    section = f'sms.{provider}'
    location = Path(source) if source is not None else None
    document = (bundled_document(section) if location is None
                else json.loads(location.read_text(encoding='utf-8')))
    validate_plugin_schema_document(document, section=section)
    schema = document['dataSchema']
    if document['id'] != section or schema.get('$schema') != DRAFT7 or _uses_reference(schema):
        raise ValueError('Use a self-contained Draft 7 schema for this SMS provider.')
    if set(schema.get('properties', ())) != {'sms'} or set(schema['properties']['sms'].get('properties', ())) != {provider}:
        raise ValueError('An SMS schema must describe only its provider configuration.')
    group = _property(schema, section)
    label = group.get('title')
    if group.get('type') != 'object' or not isinstance(label, str) or not label.strip():
        raise ValueError('An SMS provider configuration must be an object with a title.')
    metadata = document['provider']
    ui_fields = document['uiSchema']['fields']
    fields, dynamic = _fields(section, provider, label, group, ui_fields, field_validators)
    targets, fields = _bindings(section, fields, ui_fields, metadata.get('credential_targets', ()))
    required = _check_field_coverage(group, fields, ui_fields, section)
    capabilities = frozenset(_paths(metadata['capabilities'], allowed=_BUILTIN_CAPABILITIES,
                                    message='Invalid SMS capabilities.'))
    if not capabilities:
        raise ValueError('Invalid SMS capabilities.')
    for key in ('e164_numbers', 'builtin_notice_templates'):
        if type(metadata.get(key, False)) is not bool:
            raise ValueError('SMS capability flags must be boolean.')
    template = metadata.get('verification_template_field')
    templates = {field.path for field in fields if field.kind in ('text', 'choice', 'integer') and not field.secret}
    if template is not None and (not isinstance(template, str) or template not in templates
                                 or not capabilities & {'verification', 'recovery'}):
        raise ValueError('The SMS verification template must refer to a declared public field.')
    scalar_fields = tuple(field.path for field in fields if field.kind in _SCALARS)
    setup = _paths(metadata.get('setup_fields', scalar_fields), allowed=set(scalar_fields),
                   message='SMS setup fields must refer to declared scalar fields.')
    optional = _paths(metadata.get('optional_setup_fields', tuple(path for path in setup if not _required(group, path))),
                      allowed=set(setup), message='Optional SMS setup fields must belong to the setup fields.')
    if any(_required(group, path) and 'default' not in _property(group, path) for path in optional):
        raise ValueError('A required SMS field without a default cannot be an optional setup field.')
    validator = Draft7Validator(schema, registry=Registry())

    def current_field(field, value):
        alternate = dynamic.get(field.path)
        if alternate is not None and ((alternate.kind == 'integer' and type(value) is int)
                                      or (alternate.kind == 'text' and isinstance(value, str))):
            return replace(field, kind=alternate.kind, min_value=alternate.min_value, max_value=alternate.max_value,
                           max_length=alternate.max_length, _data_schema=alternate._data_schema)
        return field

    def project_fields(config):
        for field in fields:
            full_path = f'{section}.{field.path}'
            shown = current_field(field, config.get(full_path))
            yield replace(shown, path=full_path, yaml_first=True,
                          group=f'{label} ({section})' if shown.group == '常规' else shown.group,
                          credential_targets=tuple(f'{section}.{target}' for target in shown.credential_targets))

    @sensitive_variables('values', 'value', 'error', 'instance', 'parent')
    def read_values(config, path):
        if path != section:
            raise ConfigurationError(path, '短信服务商配置段无效。')
        values = deepcopy(config.get(section, {}))
        if isinstance(values, dict):
            for field in fields:
                if field.default is None or field.secret:
                    continue
                parts = field.path.split('.')
                parent = config._lookup(values, parts[:-1], None)
                if isinstance(parent, dict):
                    parent.setdefault(parts[-1], deepcopy(field.default))
        instance = {'sms': {provider: values}}
        error = next(validator.iter_errors(instance), None)
        if error is not None:
            parts = [str(part) for part in error.absolute_path]
            if error.validator == 'required':
                parts.append(next(key for key in error.validator_value if key not in error.instance))
            raise ConfigurationError('.'.join(parts) or section, '请核对短信服务商配置。') from None
        for field in fields:
            value = config._lookup(values, field.path.split('.'), _MISSING)
            if value is _MISSING or field.secret and value == '' and field.path not in required:
                continue
            if not validate_field(current_field(field, value), value):
                raise ConfigurationError(f'{section}.{field.path}', '请核对短信服务商配置。')
        return values

    @sensitive_variables('values')
    def check_values(config, path, *, capability=None):
        values = read_values(config, path)
        if validate_values is not None:
            if takes_capability:
                validate_values(path, values, capability=capability)
            else:
                validate_values(path, values)
        return values

    def validate(config, path, *, capability=None):
        if capability is not None:
            return check_values(config, path, capability=capability)

    extension = SchemaSMSConfigExtension(
        label, fields=fields, credential_targets=targets, validate=validate,
        capabilities=capabilities, verification_template_field=template,
        setup_fields=setup, optional_setup_fields=optional, read_values=read_values, validate_selection=check_values,
        project_fields=project_fields,
        e164_numbers=metadata.get('e164_numbers', False),
        builtin_notice_templates=metadata.get('builtin_notice_templates', False),
    )
    if location is not None:
        from utils.config.provider_locale import localize_extension

        extension = localize_extension(extension, source=location, section=section, field_keys=ui_fields,
                                       label_key=metadata.get('labelKey', 'module.label'),
                                       group_key=metadata.get('groupKey', 'group.title'))
        fields = extension.fields
    return extension
