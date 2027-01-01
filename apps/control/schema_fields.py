"""Project declared fields from native YAML for the configuration form."""

import math
import os
import re
from copy import deepcopy

from django.utils.translation import gettext
from django.views.decorators.debug import sensitive_variables

from apps.password_manager.recovery_methods import METHOD_LABELS
from utils.config.config_manager import ConfigManager, ConfigurationError, _ENV_REFERENCE, _replace_env_vars
from utils.config.managed import _MISSING, _effective_value, _get, _module_metadata, managed_fields, normalize_editor_value
from utils.config.realms import use_realm
from utils.config.schema_catalog import DRAFT7, field_schema, field_ui_schema, validate_field
from utils.config.schema_i18n import schema_text
from utils.config.schema_manifest import schema_manifest

from .config_documents import _private_values
from .config_text import field_choices, field_help, field_label
from .config_yaml import ConfigYamlError, load_yaml_mapping
from .presentation import group_label


_READ_LIMIT = 512 * 1024
_PRIVATE_KEY = re.compile(
    r'pass(?:word|wd|phrase)|secret|token|private[_ -]?key|access[_ -]?key|api[_ -]?key|'
    r'credential|authorization|密码|口令|令牌|密钥|凭据',
    re.I,
)
_URL_CREDENTIALS = re.compile(r'://[^/\s]*@|[?&](?:access_?token|api_?key|password|secret|signature)=[^&\s]', re.I)
_APPLICATION_SECRET_FIELDS = {'application_secret', 'app_secret', 'agent_secret', 'client_secret'}
_REDACTED_HINT = '********'


def _configuration(data):
    result = ConfigManager()
    result._config = data
    return result


def _raw_mapping(source):
    if isinstance(source, str):
        return load_yaml_mapping(source, max_bytes=_READ_LIMIT)
    if isinstance(source, dict):
        return source
    raise ConfigYamlError(gettext('请核对提交的内容。'))


@sensitive_variables()
def _catalog(raw):
    # Discriminators and vendor declarations may depend on environment variables.
    # Values presented by the form are projected separately from the literal YAML.
    baseline = _configuration(_replace_env_vars(raw, os.environ))
    try:
        with use_realm(baseline.realm_names()[0], config=baseline):
            return baseline, managed_fields(baseline)
    except (ConfigurationError, TypeError, ValueError, IndexError, KeyError, AttributeError):
        raise ConfigYamlError(gettext('请检查配置类型、字段及文件路径。')) from None


def _text_leaves(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _text_leaves(item)


@sensitive_variables()
def _private_strings(raw, baseline, running, catalog):
    resolved = baseline.to_dict()
    snapshots = (raw, resolved, running.to_dict())
    values = set()
    for snapshot in snapshots:
        values.update(_private_values(snapshot))
        for field in catalog:
            if field.secret:
                values.update(_text_leaves(_get(snapshot, field.path)))
    for value in _text_leaves(raw):
        for reference in _ENV_REFERENCE.finditer(value):
            name, fallback = reference.groups()
            values.add(os.environ.get(name, fallback or ''))
            if fallback:
                values.add(fallback)
    values.discard('')
    return values


@sensitive_variables()
def _sensitive(value, private):
    if isinstance(value, str):
        return bool(
            '${' in value or _URL_CREDENTIALS.search(value) or value in private
            or any(len(secret) >= 8 and secret in value for secret in private)
        )
    if isinstance(value, list):
        return any(_sensitive(item, private) for item in value)
    if isinstance(value, dict):
        return any(not isinstance(key, str) or _PRIVATE_KEY.search(key)
                   or _sensitive(key, private) or _sensitive(item, private)
                   for key, item in value.items())
    return False


def _display_schema(field):
    schema = field_schema(field)
    if field.editor == 'recovery_policy':
        # The file accepts the legacy flat array, while the form edits verification groups.
        grouped = next((variant for variant in schema.get('anyOf', ())
                        if variant.get('items', {}).get('type') == 'array'), None)
        if grouped is not None:
            del schema['anyOf']
            schema.update(grouped)
    return schema


@sensitive_variables()
def _field_view(field, private):
    schema = _display_schema(field)
    ui = field_ui_schema(field)
    choices = field_choices(ui)
    if field.editor == 'recovery_policy':
        methods = schema.get('items', {}).get('items', {}).get('enum', ())
        choices = [(method, str(METHOD_LABELS.get(method, method))) for method in methods]
    ui.update(
        label=field_label(ui),
        help_text=field_help(ui),
        choices=[[key, label if isinstance(label, str) and not _sensitive(label, private) else key]
                 for key, label in choices],
    )
    # Display defaults in the data projection only, after applying its redaction rules.
    schema.pop('default', None)
    schema['title'] = ui['label']
    if ui['help_text']:
        schema['description'] = ui['help_text']
    return schema, ui


@sensitive_variables()
def _credential_hint(field, value):
    name = field.path.rsplit('.', 1)[-1].replace('-', '_')
    if (field.secret and field.credential_targets and name in _APPLICATION_SECRET_FIELDS
            and isinstance(value, str) and len(value) >= 16 and '${' not in value
            and value.isprintable() and not any(character.isspace() for character in value)):
        return f'{value[:4]}****{value[-4:]}'
    return _REDACTED_HINT


@sensitive_variables()
def _project_field(raw, literal, field, private):
    current = _get(raw, field.path)
    explicit = current is not _MISSING
    if explicit:
        source = 'deployment'
    else:
        current = _effective_value(literal, field)
        if current is _MISSING:
            current = field.default
            source = 'default' if current is not None else 'unset'
        else:
            source = 'inherited'
    info = {
        'source': source,
        'configured': source != 'default' and current is not None and current != '',
        'present': explicit,
        'removable': explicit and not field.read_only,
    }
    has_reference = any(_ENV_REFERENCE.search(item) is not None for item in _text_leaves(current))
    if has_reference:
        info['source'] = 'environment'
        reference = _ENV_REFERENCE.fullmatch(current) if isinstance(current, str) else None
        if reference is not None and len(reference[1]) <= 128:
            info['reference'] = '${' + reference[1] + '}'
    redacted = field.secret or has_reference or _sensitive(current, private)
    if redacted and isinstance(current, str) and not current.strip():
        info['configured'] = False
    if not redacted:
        if field.editor == 'recovery_policy':
            current = normalize_editor_value({'secret': False, 'kind': 'json', 'editor': field.editor}, current)
        if current is not None and validate_field(field, current):
            info['status'] = 'default' if source == 'default' else 'configured' if info['configured'] else 'unconfigured'
            return deepcopy(current), info
    if redacted and info['configured']:
        info.update(redacted=True, status='configured')
        if 'reference' not in info:
            info['credential_hint'] = _REDACTED_HINT if has_reference else _credential_hint(field, current)
    else:
        info['status'] = 'invalid' if info['configured'] else 'unconfigured'
    return _MISSING, info


@sensitive_variables()
def _realm_label(config, realm, private):
    if realm is None:
        return None
    if not config.has_realms:
        return gettext('默认目录')
    label = config.realm_label(realm)
    if (isinstance(label, str) and label.strip() and len(label) <= 80
            and label.isprintable() and not _sensitive(label, private)):
        return label
    return realm


@sensitive_variables()
def _group_view(path, metadata, categories, realm_labels):
    category = metadata['module_category']
    entry = categories.get(category, {})
    module_key = metadata['module_label_key']
    label = schema_text('common', module_key) if module_key else None
    realm = metadata['realm']
    return {
        'id': metadata['module_id'],
        'label': label or group_label({'path': path, **metadata}),
        'category': category,
        'categoryLabel': entry.get('label') or category,
        'categoryIcon': entry.get('icon'),
        'categoryOrder': entry.get('order', 10000),
        'icon': metadata['module_icon'] or entry.get('icon'),
        'order': metadata['module_order'],
        'realm': realm,
        'realmLabel': realm_labels.get(realm),
        'scope': 'realm' if realm is not None else 'global',
        'fields': [],
    }


@sensitive_variables()
def describe_schema_fields(source, config, *, private_from=None):
    """Describe authorized fields without any raw YAML or resolved environment values."""
    raw = _raw_mapping(source)
    baseline, catalog = _catalog(raw)
    literal = _configuration(raw)
    private = _private_strings(raw, baseline, config, catalog)
    if private_from is not None:
        other_raw = _raw_mapping(private_from)
        other_baseline, other_catalog = _catalog(other_raw)
        private.update(_private_strings(other_raw, other_baseline, config, other_catalog))
    categories = {
        entry['id']: {**entry, 'label': schema_text('common', entry['labelKey'])}
        for entry in schema_manifest()['categories']
    }
    realm_names = literal.realm_names()
    realm_labels = {realm: _realm_label(literal, realm, private) for realm in realm_names}
    realm_order = {realm: index for index, realm in enumerate(realm_names)}
    groups, properties, fields, data, sources = {}, {}, {}, {}, {}
    with use_realm(realm_names[0], config=literal):
        for field in catalog:
            path = field.path
            metadata = _module_metadata(field)
            module = metadata['module_id']
            group = groups.get(module)
            if group is None:
                group = groups[module] = _group_view(path, metadata, categories, realm_labels)
            group['fields'].append(path)
            properties[path], fields[path] = _field_view(field, private)
            value, sources[path] = _project_field(raw, literal, field, private)
            if value is not _MISSING:
                data[path] = value
    ordered_groups = sorted(groups.values(), key=lambda group: (
        group['categoryOrder'], group['order'], realm_order.get(group['realm'], -1), group['id'],
    ))
    return {
        'dataSchema': {'$schema': DRAFT7, 'type': 'object', 'properties': properties, 'additionalProperties': False},
        'uiSchema': {'groups': ordered_groups, 'fields': fields},
        'data': data, 'sources': sources,
    }


def _finite_json(value, depth=0):
    if depth > 20:
        return False
    if isinstance(value, (str, bool, int)) or value is None:
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_finite_json(item, depth + 1) for item in value)
    return isinstance(value, dict) and all(
        isinstance(key, str) and _finite_json(item, depth + 1) for key, item in value.items()
    )


@sensitive_variables()
def validate_schema_changes(raw, config, changes, remove):
    """Validate explicit user changes against the current native file's declarations."""
    if (not isinstance(changes, dict) or not isinstance(remove, list)
            or any(not isinstance(path, str) for path in (*changes, *remove))
            or len(remove) != len(set(remove)) or set(remove).intersection(changes)):
        raise ConfigYamlError(gettext('请核对提交的内容。'))
    raw = _raw_mapping(raw)
    _, catalog = _catalog(raw)
    editable = {field.path: field for field in catalog if not field.read_only}
    if any(path not in editable for path in (*changes, *remove)):
        raise ConfigYamlError(gettext('YAML 包含此范围之外或不支持在 YAML 中编辑的字段。'))
    if any(_get(raw, path) is _MISSING for path in remove):
        raise ConfigYamlError(gettext('请核对提交的内容。'))

    validated = {}
    for path, value in changes.items():
        field = editable[path]
        if field.secret and isinstance(value, str) and not value.strip():
            continue
        if field.editor == 'recovery_policy':
            valid_shape = isinstance(value, list) and all(isinstance(group, list) for group in value)
        else:
            valid_shape = _finite_json(value)
        if not valid_shape:
            raise ConfigYamlError(f"{path} · {gettext('请检查配置类型、字段及文件路径。')}")
        normalized = normalize_editor_value({
            'secret': field.secret, 'kind': field.kind, 'preserve_whitespace': field.preserve_whitespace,
        }, value)
        if not validate_field(field, normalized):
            raise ConfigYamlError(f"{path} · {gettext('请检查配置类型、字段及文件路径。')}")
        validated[path] = normalized
    return validated, list(remove)
