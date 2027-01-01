"""Load the bundled configuration schema manifest and its local fragments."""

import json
import logging
import re
from copy import deepcopy
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from jsonschema import Draft7Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable


DRAFT7 = 'http://json-schema.org/draft-07/schema#'
_ROOT = Path(__file__).resolve().parents[2] / 'conf' / 'schemas'
_ID = re.compile(r'[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)*')
_FILENAME = re.compile(r'[a-z][a-z0-9_-]*(?:/[a-z][a-z0-9_-]*)*\.json')
_LOCALE_NAME = re.compile(r'[a-z]{2,8}(?:-[a-z0-9]{1,8}){0,3}')
_FIELD_TYPES = {
    'text': ('string', None), 'textarea': ('string', None), 'choice': ('string', None),
    'integer': ('integer', None), 'boolean': ('boolean', None), 'json': (None, None),
    'choices': ('array', 'string'), 'string_list': ('array', 'string'), 'integer_list': ('array', 'integer'),
}
_WIDGET_KINDS = {'password': {'text', 'textarea'}, 'textarea': {'text', 'textarea'},
                 'tags': {'string_list'}, 'checkboxes': {'choices'}, 'multiSelect': {'choices'}}
WIDGET_FLAGS = {'checkboxes': ('inline',), 'multiSelect': ('searchable', 'clearable', 'showSelectedTags')}
_MESSAGE_KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,255}')
_PLUGIN_SECTIONS = {
    'sms': 'sms', 'authentication': 'oauth_providers', 'notifications': 'notifications.office', 'directory': 'ldap',
}
_LOGGER = logging.getLogger(__name__)


class _Bundle(NamedTuple):
    manifest: dict
    documents: dict
    categories: dict
    matches: dict
    locale_packages: dict
    locale_labels: dict
    rejected: tuple[str, ...]


def _read_json(path):
    def unique_members(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'Duplicate JSON member in {path.name}: {key}')
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError(f'Invalid JSON constant in {path.name}: {value}')

    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_members,
                      parse_constant=invalid_constant)


def _names(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _records(value, kind):
    if not isinstance(value, list) or not value:
        raise ValueError(f'Invalid schema manifest {kind}.')
    ids, orders = set(), set()
    for item in value:
        if not isinstance(item, dict) or not _names(item.get('id')):
            raise ValueError(f'Invalid schema manifest {kind} ID.')
        identifier, order = item['id'], item.get('order')
        if identifier in ids or type(order) is not int or order < 0 or order in orders:
            raise ValueError(f'Duplicate ID or invalid order in schema manifest {kind}: {identifier}')
        ids.add(identifier)
        orders.add(order)
    return sorted(value, key=lambda item: item['order'])


def _fragment_path(root, filename):
    if not isinstance(filename, str) or _FILENAME.fullmatch(filename) is None:
        raise ValueError('Invalid schema fragment path.')
    path = root.joinpath(*PurePosixPath(filename).parts).resolve()
    if not path.is_relative_to(root) or path == root / 'manifest.json' or not path.is_file():
        raise ValueError(f'Schema fragment is outside the schema directory or missing: {filename}')
    return path


def _merge_properties(target, source, path):
    for key, value in source.items():
        if key not in target:
            target[key] = value
            continue
        if isinstance(value, dict) and isinstance(target[key], dict) and key == 'properties':
            for name, rule in value.items():
                previous = target[key].get(name)
                if name not in target[key]:
                    target[key][name] = rule
                elif (isinstance(previous, dict) and isinstance(rule, dict)
                      and 'properties' in previous and 'properties' in rule):
                    _merge_properties(previous, rule, f'{path}.{name}')
                else:
                    raise ValueError(f'Duplicate schema property: {path}.{name}')
        elif target[key] != value:
            raise ValueError(f'Conflicting schema fragment keyword: {path}.{key}')


def _fields(document, identifier):
    ui = document.get('uiSchema')
    fields = ui.get('fields') if isinstance(ui, dict) else None
    if not isinstance(fields, dict) or any(not _names(path) or not isinstance(field, dict)
                                          for path, field in fields.items()):
        raise ValueError(f'Invalid UI fields in schema: {identifier}')
    return fields


def _merge_document(target, source, identifier):
    _merge_properties(target['dataSchema'], source['dataSchema'], identifier)
    target_fields, source_fields = _fields(target, identifier), _fields(source, identifier)
    if target_fields.keys() & source_fields.keys():
        raise ValueError(f'Duplicate schema UI field in module: {identifier}')
    target_fields.update(source_fields)
    for key, value in source['uiSchema'].items():
        if key == 'fields':
            continue
        if key in target['uiSchema'] and target['uiSchema'][key] != value:
            raise ValueError(f'Conflicting schema UI fragment keyword: {identifier}.{key}')
        target['uiSchema'][key] = value
    for key, value in source.items():
        if key in ('id', 'dataSchema', 'uiSchema'):
            continue
        if key in target and target[key] != value:
            raise ValueError(f'Conflicting schema fragment metadata: {identifier}.{key}')
        target[key] = value


def _load_module(root, item, paths):
    identifier = item['id']
    sources = item.get('schema')
    if isinstance(sources, str):
        sources = [sources]
    if not isinstance(sources, list) or not sources:
        raise ValueError(f'Missing schema fragments for module: {identifier}')
    document = None
    for filename in sources:
        path = _fragment_path(root, filename)
        if path in paths:
            raise ValueError(f'Duplicate schema fragment: {filename}')
        paths.add(path)
        fragment = _read_json(path)
        if (not isinstance(fragment, dict) or fragment.get('id') != identifier
                or not isinstance(fragment.get('dataSchema'), dict)
                or fragment['dataSchema'].get('$schema') != DRAFT7):
            raise ValueError(f'Invalid Draft 7 schema fragment: {filename}')
        _fields(fragment, identifier)
        if document is None:
            document = fragment
        else:
            _merge_document(document, fragment, identifier)
    _validate_document(document, identifier)
    return document


def _field_rules(schema, fields):
    rules = {}
    for path in fields:
        rule = schema
        for part in path.split('.'):
            properties = rule.get('properties', {}) if isinstance(rule, dict) else {}
            if part not in properties:
                raise ValueError(f'Schema UI field has no data declaration: {path}')
            rule = properties[part]
        rules[path] = rule
    return rules


def _validate_document(document, identifier):
    schema = document.get('dataSchema')
    if not isinstance(schema, dict) or schema.get('$schema') != DRAFT7 or document.get('id') != identifier:
        raise ValueError(f'Invalid Draft 7 schema: {identifier}')
    Draft7Validator.check_schema(schema)
    _field_rules(schema, _fields(document, identifier))


def _in_section(path, sections):
    return isinstance(path, str) and any(path == section or path.startswith(section + '.') for section in sections)


def validate_plugin_schema_document(document, *, section, aliases=()):
    """Check a package's editable fields against its own Draft 7 data rules."""
    if not isinstance(document, dict):
        raise ValueError(f'Invalid plugin schema: {section}')
    if document.get('id', section) != section:
        raise ValueError(f'Invalid plugin schema ID: {section}')
    if 'provider' in document and not isinstance(document['provider'], dict):
        raise ValueError(f'Invalid plugin provider metadata: {section}')
    schema = document.get('dataSchema', document)
    if not isinstance(schema, dict) or schema.get('$schema', DRAFT7) != DRAFT7:
        raise ValueError(f'Invalid Draft 7 schema: {section}')
    try:
        Draft7Validator.check_schema(schema)
    except SchemaError:
        raise ValueError(f'Invalid Draft 7 schema: {section}') from None
    fields = _fields(document, section) if 'uiSchema' in document else {}
    sections = (section, *aliases)
    if not all(_in_section(path, sections) for path in fields):
        raise ValueError(f'Plugin schema declaration is outside its configuration section: {section}')
    rules = _field_rules(schema, fields)
    for path, ui in fields.items():
        _validate_plugin_field(path, ui, rules[path])
    _validate_visibility_fields(section, fields, rules)
    if 'manifest' not in document:
        return rules
    item = document['manifest']
    if (not isinstance(item, dict) or document.get('id') != section or item.get('id') != section
            or schema is document or schema.get('$schema') != DRAFT7 or 'uiSchema' not in document
            or 'schema' in item):
        raise ValueError(f'Invalid plugin schema manifest: {section}')
    matches = item.get('matches')
    if not isinstance(matches, list) or not all(_in_section(path, sections) for path in matches):
        raise ValueError(f'Plugin schema declaration is outside its configuration section: {section}')
    if len(set(matches)) != len(matches):
        raise ValueError(f'Duplicate plugin schema module match: {section}')
    return rules


def _plugin_structure(plugin):
    if plugin.kind == 'mfa':
        section = 'mfa.radius' if plugin.id == 'radius' else f'mfa.radius.providers.{plugin.id}'
        return section, ()
    section = f'{_PLUGIN_SECTIONS[plugin.kind]}.{plugin.id}'
    aliases = (f'oauth.user_identifier_mapping.{plugin.id}',) if plugin.kind == 'authentication' else ()
    return section, aliases


def _read_plugin_schema(plugin):
    section, aliases = _plugin_structure(plugin)
    source = _plugin_asset(plugin.path.resolve(), 'schema.json')
    try:
        document = _read_json(source)
        validate_plugin_schema_document(document, section=section, aliases=aliases)
    except (OSError, RecursionError):
        raise ValueError(f'Cannot read plugin schema: {section}') from None
    return document


def check_plugin_schema(plugin):
    """Read and validate a single package without importing any adapter code."""
    if plugin.kind == 'locales':
        return None
    document = _read_plugin_schema(plugin)
    if 'manifest' in document:
        categories = {row['id'] for row in _read_json(_ROOT / 'manifest.json')['categories']}
        _module_definition(document['manifest'], categories)
    return document


def _plugin_document(plugin):
    document = _read_plugin_schema(plugin)
    item = document.pop('manifest', None)
    if item is None:
        return None
    item['schema'] = f'plugins/{plugin.kind}/{plugin.id}/schema.json'
    return item, document, plugin.path.resolve()


def _validate_plugin_field(path, ui, rule):
    label, kind = ui.get('label'), ui.get('kind')
    if (not isinstance(rule, dict) or not isinstance(label, str) or not label.strip()
            or not isinstance(kind, str) or kind not in _FIELD_TYPES):
        raise ValueError(f'Invalid plugin field metadata: {path}')
    if (any(key in ui and not isinstance(ui[key], str) for key in ('group', 'help_text'))
            or any(key in ui and type(ui[key]) is not bool for key in ('dynamic_kind', 'dynamic_choices'))):
        raise ValueError(f'Invalid plugin field metadata: {path}')
    for key, keyword in (('secret', 'writeOnly'), ('read_only', 'readOnly')):
        if key in ui and ui[key] is not rule.get(keyword, False):
            raise ValueError(f'Plugin field flag contradicts its schema: {path}')
    if rule.get('writeOnly') is True and 'default' in rule:
        raise ValueError(f'Write-only plugin field cannot have a default: {path}')
    _validate_message_keys(path, ui)
    scalar = rule.get('items') if _FIELD_TYPES[kind][1] else rule
    _validate_plugin_field_type(path, ui, rule, kind, scalar)
    choices = ui.get('choices', [])
    if not isinstance(choices, list) or any(not isinstance(row, list) or len(row) != 2
                                            or not all(isinstance(item, str) for item in row) for row in choices):
        raise ValueError(f'Invalid plugin field choices: {path}')
    _validate_plugin_choices(path, ui, kind, scalar, choices)
    _validate_plugin_widget(path, ui, rule, kind, scalar)
    condition = ui.get('visibleWhen')
    if condition is not None and (not isinstance(condition, dict) or not _names(condition.get('path'))
                                  or 'equals' not in condition or isinstance(condition['equals'], (list, dict))):
        raise ValueError(f'Invalid plugin field visibility condition: {path}')


def _validate_plugin_field_type(path, ui, rule, kind, scalar):
    data_type, item_type = _FIELD_TYPES[kind]
    if ui.get('dynamic_kind'):
        variants = rule.get('oneOf', ())
        if (kind not in ('text', 'integer') or
                not all(any(isinstance(item, dict) and item.get('type') == wanted for item in variants)
                        for wanted in ('string', 'integer'))):
            raise ValueError(f'Invalid dynamic plugin field types: {path}')
    elif ((data_type and rule.get('type') != data_type)
          or (item_type and (not isinstance(scalar, dict) or scalar.get('type') != item_type))):
        raise ValueError(f'Plugin field kind contradicts its schema: {path}')


def _validate_plugin_choices(path, ui, kind, scalar, choices):
    messages = ui.get('choiceKeys', {})
    if kind not in ('choice', 'choices'):
        if choices or ui.get('dynamic_choices') or messages:
            raise ValueError(f'Plugin field choices require a choice kind: {path}')
        return
    keys = {key for key, _ in choices}
    validator = Draft7Validator(scalar, registry=Registry())
    try:
        invalid = any(not validator.is_valid(key) for key in keys | messages.keys())
    except Unresolvable:
        raise ValueError(f'Invalid plugin field choice schema: {path}') from None
    if (len(keys) != len(choices) or invalid or (not ui.get('dynamic_choices') and 'enum' not in scalar)
            or any(not isinstance(value, str) for value in scalar.get('enum', ()))):
        raise ValueError(f'Plugin field choices contradict its schema: {path}')


def _validate_plugin_widget(path, ui, rule, kind, scalar):
    widget = ui.get('ui:widget')
    if widget is not None and (not isinstance(widget, str) or kind not in _WIDGET_KINDS.get(widget, ())):
        raise ValueError(f'Plugin field widget contradicts its kind: {path}')
    if (widget == 'password' and rule.get('writeOnly') is not True
            or widget == 'tags' and any(key in scalar for key in ('enum', 'const', 'oneOf', 'anyOf'))
            or widget in ('checkboxes', 'multiSelect') and rule.get('uniqueItems') is not True):
        raise ValueError(f'Plugin field widget contradicts its schema: {path}')
    options = ui.get('ui:options', {})
    if (not isinstance(options, dict) or set(options) - set(WIDGET_FLAGS.get(widget, ()))
            or any(type(value) is not bool for value in options.values())):
        raise ValueError(f'Invalid plugin field widget options: {path}')


def _validate_visibility_fields(section, fields, rules):
    selector = {'sms': 'sms.provider', 'ldap': 'ldap.type'}.get(section.split('.', 1)[0])
    for path, ui in fields.items():
        condition = ui.get('visibleWhen')
        if condition is None:
            continue
        source = condition['path']
        if source == selector:
            if not isinstance(condition['equals'], str):
                raise ValueError(f'Plugin selector visibility requires a text value: {path}')
            continue
        if source not in rules:
            raise ValueError(f'Plugin field visibility requires a declared field: {path}')
        try:
            if Draft7Validator(rules[source], registry=Registry()).is_valid(condition['equals']):
                continue
        except Unresolvable:
            pass
        raise ValueError(f'Plugin field visibility contradicts its schema: {path}')


def _validate_message_keys(path, ui):
    def valid(value):
        return isinstance(value, str) and _MESSAGE_KEY.fullmatch(value) is not None

    keys = ui.get('choiceKeys', {})
    if (not isinstance(keys, dict) or not all(valid(value) for value in keys.values())
            or any(key in ui and not valid(ui[key]) for key in ('labelKey', 'helpKey', 'groupKey'))):
        raise ValueError(f'Invalid plugin translation keys: {path}')


def _plugin_asset(package, *parts):
    try:
        path = package.joinpath(*parts).resolve()
    except RuntimeError as error:
        raise ValueError('Invalid plugin resource path.') from error
    if not path.is_relative_to(package):
        raise ValueError('Plugin resource is outside its package.')
    return path


def _metadata(item, categories):
    if (not _names(item.get('category')) or item['category'] not in categories
            or not _names(item.get('legacyCategory')) or not _names(item.get('topic'))
            or type(item.get('defaultRealm', False)) is not bool):
        raise ValueError('Invalid category, topic or realm metadata in schema manifest.')


def _module_definition(item, categories):
    _metadata(item, categories)
    order = item.get('order')
    if (type(order) is not int or order < 0 or not _names(item.get('labelKey'))
            or not isinstance(item.get('matches'), list)):
        raise ValueError(f"Invalid schema module metadata: {item['id']}")


def _load_bundle(root, *, plugins=(), strict_plugins=True):
    root = root.resolve()
    manifest_path = (root / 'manifest.json').resolve()
    if not manifest_path.is_relative_to(root):
        raise ValueError('Schema manifest is outside the schema directory.')
    manifest = _read_json(manifest_path)
    if not isinstance(manifest, dict) or type(manifest.get('version')) is not int or manifest['version'] != 1:
        raise ValueError('Unsupported configuration schema manifest version.')

    manifest['categories'] = _records(manifest.get('categories'), 'categories')
    categories = {category['id']: category for category in manifest['categories']}
    for category in categories.values():
        if not _names(category.get('icon')) or not _names(category.get('labelKey')):
            raise ValueError(f"Invalid schema category metadata: {category['id']}")

    core = _records(manifest.get('modules'), 'modules')
    core_labels = {item['labelKey'] for item in (*manifest['categories'], *core) if _names(item.get('labelKey'))}
    documents, matches, locale_packages, locale_labels = {}, {}, {}, {}
    modules, paths, managed_fields, rejected = [], set(), set(), []

    def register(item, document, package=None):
        identifier = item['id']
        if identifier in documents:
            raise ValueError(f'Duplicate ID in schema manifest modules: {identifier}')
        _module_definition(item, categories)
        match, label = item['matches'], item['labelKey']
        new_matches = {}
        for prefix in match:
            if not _names(prefix) or prefix in matches or prefix in new_matches:
                raise ValueError(f'Invalid or duplicate schema module match: {prefix}')
            new_matches[prefix] = item
        if package is not None and (label in core_labels or label in locale_labels):
            raise ValueError(f'Duplicate plugin schema label key: {label}')
        if identifier != 'deployment':
            fields = document['uiSchema']['fields'].keys()
            conflict = managed_fields.intersection(fields)
            if conflict:
                raise ValueError(f'Duplicate managed field schemas: {", ".join(sorted(conflict))}')
            managed_fields.update(fields)
        if package is not None:
            locale_packages[identifier] = package
            locale_labels[label] = identifier
        matches.update(new_matches)
        modules.append(item)
        documents[identifier] = document

    for item in core:
        register(item, _load_module(root, item, paths))
    for plugin in plugins:
        try:
            if declaration := _plugin_document(plugin):
                register(*declaration)
        except (OSError, ValueError, SchemaError, RecursionError):
            if strict_plugins:
                raise
            _LOGGER.warning('Skipped invalid configuration schema for plugin %s/%s', plugin.kind, plugin.id)
            rejected.append(f'{plugin.kind}/{plugin.id}')

    manifest['modules'] = sorted(modules, key=lambda item: (item['order'], item['id']))
    documents = {item['id']: documents[item['id']] for item in manifest['modules']}
    dynamic = manifest.get('dynamicModules', [])
    if not isinstance(dynamic, list):
        raise ValueError('Invalid dynamic schema modules.')
    dynamic_matches = set()
    for item in dynamic:
        if not isinstance(item, dict) or not _names(item.get('prefix')) or item['prefix'] in dynamic_matches:
            raise ValueError('Invalid or duplicate dynamic schema module prefix.')
        _metadata(item, categories)
        excluded = item.get('exclude', [])
        if not isinstance(excluded, list) or not all(_names(name) and '.' not in name for name in excluded):
            raise ValueError('Invalid dynamic schema module exclusions.')
        dynamic_matches.add(item['prefix'])
    return _Bundle(manifest, documents, categories, matches, locale_packages, locale_labels, tuple(rejected))


@lru_cache(maxsize=1)
def _bundle():
    from utils.plugins import discover

    return _load_bundle(_ROOT, plugins=(plugin for kind in _PLUGIN_SECTIONS for plugin in discover(kind)),
                        strict_plugins=False)


def schema_manifest() -> dict:
    """Return the category order, module metadata and relative schema paths."""
    return deepcopy(_bundle().manifest)


def bundled_documents() -> dict:
    """Return all logical schemas from the validated bundle."""
    return deepcopy(_bundle().documents)


def bundled_document(identifier) -> dict:
    """Return one logical schema without copying the rest of the bundle."""
    return deepcopy(_bundle().documents[identifier])


def module_locale_path(module, language) -> Path | None:
    """Return the package-owned translation path for a self-describing plugin module."""
    package = _bundle().locale_packages.get(module)
    if package is None:
        return None
    if not isinstance(language, str) or not _LOCALE_NAME.fullmatch(language):
        raise ValueError('Invalid plugin schema locale.')
    return _plugin_asset(package, 'locales', f'{language}.json')


def plugin_owns_schema(plugin) -> bool:
    """Check that the registered adapter owns its aggregated schema module."""
    section = _PLUGIN_SECTIONS.get(plugin.kind)
    return section is not None and _bundle().locale_packages.get(f'{section}.{plugin.id}') == plugin.path


def plugin_module_for_label(key) -> str | None:
    """Find the plugin package that owns a shared module heading."""
    return _bundle().locale_labels.get(key)


def check_plugin_schema_manifests():
    """Report skipped package declarations during offline validation."""
    if rejected := rejected_plugin_schemas():
        raise ValueError(f'Invalid configuration schemas for plugins: {", ".join(rejected)}')


def rejected_plugin_schemas() -> tuple[str, ...]:
    """Return the kind and ID of each package with a rejected schema."""
    return _bundle().rejected


def canonical_field_path(path):
    if not path.startswith('realms.') or path.count('.') < 2:
        return path
    scoped = path.split('.', 2)[2]
    return f'auth.{scoped}' if scoped in ('directory_login', 'providers') else scoped


def module_metadata(path) -> dict | None:
    """Find a field's most specific bundled or registered module topic."""
    bundle = _bundle()
    scoped = canonical_field_path(path)
    parts = scoped.split('.')
    match_length, selected = 0, None
    for length in range(len(parts), 0, -1):
        selected = bundle.matches.get('.'.join(parts[:length]))
        if selected is not None:
            match_length = length
            break
    for item in bundle.manifest.get('dynamicModules', ()):
        prefix_parts = item['prefix'].split('.')
        length = len(prefix_parts)
        if match_length > length or parts[:length] != prefix_parts or len(parts) <= length + 1:
            continue
        name = parts[length]
        if not _names(name) or name in item.get('exclude', ()):
            continue
        identifier = f"{item['topic']}.{name}"
        selected = {**item, 'id': identifier, 'topic': identifier, 'labelKey': f'module.{identifier}',
                    'order': bundle.manifest['modules'][-1]['order'] + 1}
        match_length = length + 1
    if selected is None:
        return None
    return {**deepcopy(selected), 'icon': bundle.categories[selected['category']]['icon']}
