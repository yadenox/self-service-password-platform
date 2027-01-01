"""Load configuration field schemas and adapt registered runtime fields."""

import json
from copy import deepcopy
from dataclasses import replace
from functools import lru_cache
from typing import TYPE_CHECKING

from jsonschema import Draft7Validator, validators
from referencing import Registry
from referencing.exceptions import Unresolvable

from utils.config.provider_locale import field_messages
from utils.config.schema_manifest import DRAFT7, WIDGET_FLAGS, bundled_documents, canonical_field_path

if TYPE_CHECKING:
    from utils.config.managed import ManagedField


_LOCAL_REFERENCES = Registry()
_StrictDraft7 = validators.extend(
    Draft7Validator,
    type_checker=Draft7Validator.TYPE_CHECKER.redefine('integer', lambda _checker, value: type(value) is int),
)
_STRING_KINDS = {'text', 'textarea', 'choice', 'string_list', 'choices'}


def _bounds(minimum, maximum):
    return {key: value for key, value in {'minimum': minimum, 'maximum': maximum}.items() if value is not None}


def _choice_values(field):
    values = list(dict.fromkeys(value for value, _ in field.choices))
    return {'enum': values} if values else {'not': {}}


def _project_data_schema(field):
    """Project a plugin declaration without serializing values or inferred defaults."""
    kind = field.kind
    if kind in _STRING_KINDS:
        schema = {'type': 'string'}
        if field.max_length is not None:
            schema['maxLength'] = field.max_length
        if kind in ('choice', 'choices'):
            schema.update(_choice_values(field))
        if kind in ('string_list', 'choices'):
            schema = {'type': 'array', 'items': schema}
            if kind == 'choices':
                schema['uniqueItems'] = True
    elif kind in ('integer', 'integer_list'):
        schema = {'type': 'integer', **_bounds(field.min_value, field.max_value)}
        if kind == 'integer_list':
            schema = {'type': 'array', 'items': schema}
    elif kind == 'boolean':
        schema = {'type': 'boolean'}
    else:
        schema = {} if kind == 'json' and field.validator is not None else {'not': {}}
    if field.secret:
        schema['writeOnly'] = True
        schema['minLength'] = 1
        schema['pattern'] = r'\S'
    if field.read_only:
        schema['readOnly'] = True
    return schema


def field_schema(field: 'ManagedField') -> dict:
    """Return the field's Draft 7 schema without exposing a configured value."""
    schema = getattr(field, '_data_schema', None)
    result = deepcopy(schema) if schema is not None else _project_data_schema(field)
    if field.secret:
        result['writeOnly'] = True
        result.pop('default', None)
    return result


def field_ui_schema(field: 'ManagedField') -> dict:
    """Return field presentation and credential metadata with no runtime values."""
    result = {
        'path': field.path, 'label': field.label, 'kind': field.kind, 'group': field.group,
        'choices': [list(choice) for choice in field.choices], 'help_text': field.help_text,
        'secret': field.secret, 'read_only': field.read_only,
        'preserve_whitespace': field.preserve_whitespace, 'editor': field.editor,
        'module': field.module, 'category': field.category, 'yaml_first': field.yaml_first,
        'deployment_editable': field.deployment_editable,
        'credential_targets': list(field.credential_targets), 'allow_default_target': field.allow_default_target,
        'required_on_target_change': field.required_on_target_change,
        'runtime_validation': field.validator is not None,
        **field_messages(field),
    }
    scoped = _canonical_path(field.path)
    declaration = _field_catalog().get(scoped)
    ui = getattr(field, '_ui_schema', None)
    if ui is None:
        ui = declaration[1] if declaration is not None else {}
    if declaration is None:
        widget = 'password' if field.secret else 'textarea' if field.kind == 'textarea' else None
        condition = ui['visibleWhen'] if 'visibleWhen' in ui else _extension_visibility(scoped)
    else:
        widget = None
        condition = ui.get('visibleWhen')
    widget = ui.get('ui:widget', widget)
    if isinstance(widget, str):
        result['ui:widget'] = widget
    options = ui.get('ui:options')
    if isinstance(widget, str) and isinstance(options, dict):
        safe_options = {key: options[key] for key in WIDGET_FLAGS.get(widget, ()) if type(options.get(key)) is bool}
        if safe_options:
            result['ui:options'] = safe_options
    if condition is not None:
        condition = deepcopy(condition)
        if field.path.startswith('realms.'):
            prefix = '.'.join(field.path.split('.')[:2])
            condition['path'] = f"{prefix}.{condition['path']}"
        result['visibleWhen'] = condition
    return result


def _extension_visibility(path):
    parts = path.split('.', 2)
    if len(parts) != 3 or parts[0] != 'sms':
        return None
    from utils.config.sms_provider_contracts import sms_provider_extensions

    provider = parts[1]
    if provider in sms_provider_extensions():
        return {'path': 'sms.provider', 'equals': provider}
    return None


@lru_cache(maxsize=1024)
def _validator(serialized):
    return _StrictDraft7(json.loads(serialized), registry=_LOCAL_REFERENCES)


def validate_field_shape(field: 'ManagedField', value) -> bool:
    """Validate JSON structure and preserve the editor's exact text restrictions."""
    schema = getattr(field, '_data_schema', None)
    if schema is None:
        schema = _project_data_schema(field)
    try:
        if not _validator(json.dumps(schema, sort_keys=True)).is_valid(value):
            return False
    except Unresolvable:
        return False
    if field.kind in _STRING_KINDS:
        if field.kind in ('string_list', 'choices'):
            if not isinstance(value, list):
                return False
            strings = value
        else:
            strings = (value,)
        return (all(isinstance(text, str) and all(character.isprintable()
                    or field.kind == 'textarea' and character in '\n\r\t' for character in text) for text in strings)
                and (not field.secret or isinstance(value, str) and bool(value.strip())))
    return True


def validate_field(field: 'ManagedField', value) -> bool:
    """Check a field's schema and run its existing runtime or plugin validator."""
    if not validate_field_shape(field, value):
        return False
    try:
        return field.validator is None or field.validator(value) is True
    except Exception:
        # Extension failures reject the value without exposing their arguments.
        return False


@lru_cache(maxsize=1)
def _catalogs():
    return bundled_documents()


def schema_documents() -> dict:
    """Return the bundled data and UI schemas keyed by module ID."""
    return deepcopy(_catalogs())


def _canonical_path(path):
    return canonical_field_path(path)


@lru_cache(maxsize=1)
def _field_catalog():
    result = {}
    for identifier, document in _catalogs().items():
        if identifier == 'deployment':
            continue
        for path, ui in document['uiSchema']['fields'].items():
            schema = document['dataSchema']
            for name in path.split('.'):
                schema = schema['properties'][name]
            result[path] = schema, ui
    return result


def catalog_paths(identifier):
    """List a module's built-in fields in declaration order."""
    return tuple(_catalogs()[identifier]['uiSchema']['fields'])


def _kind_from_schema(schema, preferred):
    kind = schema.get('type')
    if preferred == 'json':
        return 'json'
    if kind == 'string':
        return preferred if preferred in ('textarea', 'choice') else 'text'
    if kind == 'array':
        item_type = schema.get('items', {}).get('type')
        if preferred == 'choices':
            return 'choices'
        if item_type in ('integer', 'string'):
            return f'{item_type}_list'
    return kind or preferred


def _resolve_schema(source, ui, field_kind, choices):
    schema = deepcopy(source)
    if ui.get('dynamic_kind'):
        value_type = 'integer' if field_kind == 'integer' else 'string'
        schema = next(variant for variant in schema['oneOf'] if variant['type'] == value_type)
    if ui.get('dynamic_choices'):
        target = schema.get('items', schema)
        values = list(dict.fromkeys(value for value, _ in choices))
        target.update({'enum': values} if values else {'not': {}})
    return schema


def _field_settings(schema, ui, kind, choices):
    numeric_or_text = schema.get('items', schema) if kind != 'json' else schema
    return {
        'kind': _kind_from_schema(schema, kind),
        'choices': choices,
        'label': ui['label'],
        'max_length': numeric_or_text.get('maxLength'),
        'min_value': numeric_or_text.get('minimum'),
        'max_value': numeric_or_text.get('maximum'),
        '_data_schema': schema,
        '_ui_schema': {key: deepcopy(ui[key]) for key in ('ui:widget', 'ui:options', 'visibleWhen') if key in ui},
    }


def field_from_schema(path, *, instance_path=None, **overrides) -> 'ManagedField':
    """Instantiate a migrated built-in declaration with optional runtime bindings."""
    source, ui = _field_catalog()[path]
    return field_from_declaration(path, source, ui, instance_path=instance_path, **overrides)


def field_from_declaration(path, source, ui, *, instance_path=None, **overrides) -> 'ManagedField':
    """Instantiate a field from a trusted module or extension declaration."""
    from utils.config.managed import ManagedField

    kind = overrides.get('kind', ui['kind'])
    choices = tuple(tuple(choice) for choice in overrides.get('choices', ui.get('choices', ())))
    schema = _resolve_schema(source, ui, kind, choices)
    settings = _field_settings(schema, ui, kind, choices)
    for name in ('group', 'help_text', 'preserve_whitespace', 'editor', 'category',
                 'module', 'deployment_editable', 'yaml_first', 'allow_default_target',
                 'required_on_target_change'):
        if name in ui:
            settings[name] = ui[name]
    settings.update(
        default=deepcopy(schema.get('default')),
        secret=schema.get('writeOnly', False), read_only=schema.get('readOnly', False),
        credential_targets=tuple(ui.get('credential_targets', ())),
    )
    settings.update(overrides)
    return ManagedField(instance_path or path, **settings)


def apply_field_schema(field: 'ManagedField') -> 'ManagedField':
    """Attach a built-in schema while retaining instance-specific behavior."""
    if field._data_schema is not None:
        return field
    declaration = _field_catalog().get(_canonical_path(field.path))
    if declaration is None:
        return field
    source, ui = declaration
    kind = field.kind if ui.get('dynamic_kind') else ui['kind']
    choices = field.choices if ui.get('dynamic_choices') else tuple(tuple(choice) for choice in ui.get('choices', ()))
    schema = _resolve_schema(source, ui, kind, choices)
    settings = _field_settings(schema, ui, kind, choices)
    if not ui.get('dynamic_default') and not field.secret:
        settings['default'] = deepcopy(schema.get('default'))
    if not ui.get('dynamic_help'):
        settings['help_text'] = ui.get('help_text', '')
    return replace(field, **settings)
