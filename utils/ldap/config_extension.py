"""Load and validate configuration declared by a directory adapter."""

from pathlib import Path

from django.views.decorators.debug import sensitive_variables
from jsonschema import Draft7Validator
from referencing import Registry

from utils.config.config_manager import ConfigurationError
from utils.config.extensions import ConfigExtension, _valid_extension, _valid_name
from utils.config.provider_locale import localize_extension
from utils.config.schema_catalog import DRAFT7, catalog_paths, field_from_declaration, validate_field
from utils.config.schema_manifest import _read_json, validate_plugin_schema_document


_CORE_SETTINGS = {'authentication', 'tls'}
_MISSING = object()


def _fields(extension):
    return extension.fields + extension.realm_fields


def validate_directory_declaration(name, extension):
    if not _valid_name(name) or not _valid_extension(extension, kind='directory'):
        raise ValueError('Invalid directory configuration declaration.')
    shared = {
        path.split('.')[1] for module in ('ldap', 'deployment') for path in catalog_paths(module)
        if path.startswith('ldap.')
    } - {'ad', 'openldap'}
    public = {field.path for field in _fields(extension) if not field.secret}
    if (name in shared or not set(extension.credential_targets) <= public
            or any(field.path.split('.', 1)[0] in _CORE_SETTINGS for field in _fields(extension))):
        raise ValueError('Directory fields conflict with shared settings or declare an invalid credential target.')


def validate_directory_schema_compatibility(explicit, packaged):
    """Keep legacy Python checks without hiding any packaged fields or credential bindings."""
    if not _fields(packaged):
        return
    projected = {field.path: (field.secret, field.read_only) for field in _fields(packaged)}
    for field in _fields(explicit):
        if (projected.get(field.path) != (field.secret, field.read_only) or field.secret
                and explicit.credential_targets != packaged.credential_targets):
            raise ValueError('Python directory fields conflict with the packaged schema.')


@sensitive_variables()
def validate_directory_extension(config, name, extension, *, legacy=False):
    section = f'ldap.{name}'
    if not legacy and not isinstance(config.get(section, {}), dict):
        raise ConfigurationError(section, '目录适配器配置必须为映射。')
    for field in _fields(extension):
        path = f'{section}.{field.path}'
        value = config.get(path, _MISSING)
        if value is not _MISSING and not validate_field(field, value):
            raise ConfigurationError(path, '请核对目录适配器配置。')
    if extension.validate is not None:
        extension.validate(config, section)


def _schema_nodes(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _schema_nodes(child)
    elif isinstance(value, list):
        for child in value:
            yield from _schema_nodes(child)


def _property_paths(schema, prefix=()):
    if isinstance(schema, dict):
        for name, rule in schema.get('properties', {}).items():
            path = (*prefix, name)
            yield path
            yield from _property_paths(rule, path)


def _required_paths(schema, prefix=()):
    if not isinstance(schema, dict):
        return
    yield from ((*prefix, name) for name in schema.get('required', ()))
    for name, rule in schema.get('properties', {}).items():
        yield from _required_paths(rule, (*prefix, name))
    for key in ('allOf', 'anyOf', 'oneOf'):
        for rule in schema.get(key, ()):
            yield from _required_paths(rule, prefix)
    for key in ('then', 'else'):
        yield from _required_paths(schema.get(key), prefix)
    for dependency in schema.get('dependencies', {}).values():
        if isinstance(dependency, list):
            yield from ((*prefix, name) for name in dependency)
        else:
            yield from _required_paths(dependency, prefix)


def _field_coverage(fields, paths):
    for field in fields:
        if not field.read_only:
            parts = tuple(field.path.split('.'))
            yield from (parts[:size] for size in range(1, len(parts) + 1))
            if field.kind == 'json':
                yield from (path for path in paths if path[:len(parts)] == parts)


def _validation_path(error, paths):
    parts = tuple(error.absolute_path)
    if error.validator == 'required':
        missing = next(name for name in error.validator_value if name not in error.instance)
        parts = (*parts, missing)
    while parts and parts not in paths:
        parts = parts[:-1]
    return '.'.join(parts)


def _directory_schema(source, name, section):
    path = Path(source)
    try:
        if path.resolve().parent != path.parent.resolve():
            raise ValueError('The directory schema must be shipped with the adapter.')
        document = _read_json(path)
        rules = validate_plugin_schema_document(document, section=section)
        schema = document.get('dataSchema', {})
        if document.get('id') != section or schema.get('$schema') != DRAFT7:
            raise ValueError('Use a self-contained Draft 7 schema for this directory adapter.')
        if any({'$ref', '$dynamicRef', '$recursiveRef'} & node.keys() for node in _schema_nodes(schema)):
            raise ValueError('Directory adapter schemas must be self-contained.')
    except (OSError, RecursionError, RuntimeError):
        raise ValueError('Cannot read the directory adapter schema.') from None

    ldap = schema.get('properties', {})
    adapters = ldap['ldap'].get('properties', {}) if set(ldap) == {'ldap'} and isinstance(ldap['ldap'], dict) else {}
    if set(adapters) != {name}:
        raise ValueError('A directory schema may declare only its own LDAP settings.')
    group = adapters[name]
    if not isinstance(group, dict) or group.get('type') != 'object':
        raise ValueError('A directory adapter configuration must be a titled object.')
    return path, document, schema, group, rules


def directory_extension_from_schema(name, *, source):
    """Read an installed adapter's fields under ldap.<id> from its local Draft 7 schema."""
    if not _valid_name(name):
        raise ValueError('Invalid directory adapter ID.')
    section = f'ldap.{name}'
    prefix = section + '.'
    path, document, schema, group, rules = _directory_schema(source, name, section)
    label = group.get('title')
    if not isinstance(label, str) or not label.strip():
        raise ValueError('A directory adapter configuration must be a titled object.')
    if set(group.get('properties', {})).intersection(_CORE_SETTINGS):
        raise ValueError('LDAP authentication and TLS settings use the shared schema.')

    fields = []
    ui_fields = document.get('uiSchema', {}).get('fields', {})
    for field_path, ui in ui_fields.items():
        if not field_path.startswith(prefix):
            raise ValueError('A directory configuration field must belong to this adapter.')
        rule = rules[field_path]
        if ui.get('dynamic_kind'):
            raise ValueError('A directory plugin must declare a stable field type.')
        ui = {**ui, 'visibleWhen': ui.get('visibleWhen') or {'path': 'ldap.type', 'equals': name}}
        field_validator = Draft7Validator(rule, registry=Registry()).is_valid if ui['kind'] == 'json' else None
        fields.append(field_from_declaration(field_path, rule, ui, instance_path=field_path.removeprefix(prefix),
                                             validator=field_validator))

    private_rules = {id(node) for node in _schema_nodes(schema) if node.get('writeOnly') is True}
    if private_rules != {id(rule) for rule in rules.values() if rule.get('writeOnly') is True}:
        raise ValueError('Declare each write-only directory value as a separate configuration field.')

    section_parts = ('ldap', name)
    required = set(_required_paths(schema)) - {('ldap',), section_parts}
    covered = {section_parts + field for field in _field_coverage(fields, tuple(_property_paths(group)))}
    if not required <= covered:
        raise ValueError('Declare an editable field for each required directory setting.')

    options = document.get('provider', {})
    if not isinstance(options, dict):
        raise ValueError('Invalid directory provider metadata.')
    targets = options.get('credential_targets', [])
    if not isinstance(targets, list) or any(not isinstance(target, str) for target in targets):
        raise ValueError('Declare directory credential targets as a list of public fields.')
    validator = Draft7Validator(schema, registry=Registry())
    paths = set(_property_paths(schema))

    @sensitive_variables()
    def validate(config, field_path):
        raw = config.get(field_path, {})
        values = {key: value for key, value in raw.items() if key not in _CORE_SETTINGS} if isinstance(raw, dict) else {}
        error = next(validator.iter_errors({'ldap': {name: values}}), None)
        if error is not None:
            raise ConfigurationError(_validation_path(error, paths) or field_path, '请核对目录适配器配置。') from None

    extension = ConfigExtension(
        label, fields=tuple(fields), credential_targets=tuple(targets), validate=validate,
        capabilities=frozenset({'directory'}),
    )
    validate_directory_declaration(name, extension)
    return localize_extension(
        extension, source=path, section=section, field_keys=ui_fields,
        label_key=options.get('labelKey', 'module.label'), group_key=options.get('groupKey', 'group.title'),
    )
