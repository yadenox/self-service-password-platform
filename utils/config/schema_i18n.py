"""Shared lookup of localized configuration metadata by stable schema keys."""

import json
import re
from collections.abc import Mapping
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

from django.utils.translation import get_language

from .schema_manifest import (
    _plugin_asset, canonical_field_path, check_plugin_schema, check_plugin_schema_manifests, module_locale_path,
    plugin_module_for_label, schema_manifest,
)


REQUIRED_SCHEMA_LANGUAGES = ('zh-hans', 'en')
LOCALE_ROOT = Path(__file__).resolve().parents[2] / 'conf' / 'schemas' / 'locales'
_MODULE = re.compile(r'[a-z0-9]+(?:[._-][a-z0-9]+)*')
_LANGUAGE = re.compile(r'[a-z]{2,8}(?:-[a-z0-9]{1,8}){0,3}')
_KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,255}')
_MAX_BYTES = 256 * 1024
_COMMON_KEYS = frozenset({'ui.realm_group', 'ui.choice_separator'})


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('A schema language pack contains duplicate message keys.')
        result[key] = value
    return result


def load_messages(path):
    """Load one UTF-8 JSON language pack without permitting duplicate or empty entries."""
    with Path(path).open('rb') as stream:
        contents = stream.read(_MAX_BYTES + 1)
    if len(contents) > _MAX_BYTES:
        raise ValueError('A schema language pack exceeds the size limit.')
    messages = json.loads(contents.decode('utf-8'), object_pairs_hook=_unique_object)
    if (not isinstance(messages, dict) or not messages
            or any(not _KEY.fullmatch(key) or not isinstance(value, str) or not value.strip()
                   for key, value in messages.items())):
        raise ValueError('A schema language pack must contain nonempty text at stable message keys.')
    return MappingProxyType(messages)


def _language_order(language):
    current = (language or get_language() or 'zh-hans').lower().replace('_', '-')
    base = current.partition('-')[0]
    normalized = 'zh-hans' if base == 'zh' else base
    return dict.fromkeys((current, normalized, 'en', 'zh-hans'))


def localized_message(catalogs, key, *, language=None, fallback=None):
    """Try the requested locale, its base language and the bundled fallback languages."""
    for code in _language_order(language):
        values = catalogs.get(code)
        if isinstance(values, Mapping) and isinstance(value := values.get(key), str) and value:
            return value
    return fallback


@lru_cache(maxsize=192)
def _builtin_messages(language, module):
    try:
        return load_messages(_locale_path(language, module))
    except (OSError, ValueError):
        return {}


def _locale_path(language, module):
    return module_locale_path(module, language) or LOCALE_ROOT / language / f'{module}.json'


@lru_cache(maxsize=192)
def _installed_messages(language, module):
    if language in REQUIRED_SCHEMA_LANGUAGES:
        return {}
    from utils.i18n.locale_plugins import locale_plugins

    for plugin in locale_plugins():
        if plugin.id != language:
            continue
        try:
            directory = plugin.path.resolve() / 'schemas'
            path = (directory / f'{module}.json').resolve()
            if path.is_relative_to(directory):
                return load_messages(path)
        except (OSError, ValueError, RuntimeError):
            break
    return {}


def schema_text(module, key, *, language=None):
    """Translate a known module key, falling back to English and Simplified Chinese."""
    if not isinstance(module, str) or not _MODULE.fullmatch(module):
        return None
    if module == 'common':
        module = plugin_module_for_label(key) or module
    for code in _language_order(language):
        if not _LANGUAGE.fullmatch(code):
            continue
        value = _installed_messages(code, module).get(key) or _builtin_messages(code, module).get(key)
        if value:
            return value
    return None


def field_message_key(path, ui, attribute, *, option=None):
    """Resolve optional message-key declarations, with stable field paths as defaults."""
    if attribute == 'choice':
        return ui.get('choiceKeys', {}).get(option) or f'field.{path}.choice.{option}'
    key = {'label': 'labelKey', 'help': 'helpKey', 'group': 'groupKey'}[attribute]
    return ui.get(key) or f'field.{path}.{attribute}'


@lru_cache(maxsize=1)
def _declared_fields():
    from .schema_catalog import schema_documents

    documents = schema_documents()
    # The deployment schema can supplement managed paths, but cannot relabel them.
    order = ('deployment', *(module for module in documents if module != 'deployment'))
    return {
        path: (module, ui)
        for module in order if module in documents
        for path, ui in documents[module]['uiSchema']['fields'].items()
    }


def field_declaration(path):
    """Return the stable namespace, canonical field path and bundled UI declaration."""
    canonical = canonical_field_path(path)
    if declaration := _declared_fields().get(canonical):
        module, ui = declaration
        return module, canonical, deepcopy(ui)
    return None


def schema_field_text(path, attribute, *, option=None, language=None):
    declaration = field_declaration(path)
    if declaration is None:
        return None
    module, canonical, ui = declaration
    key = field_message_key(canonical, ui, attribute, option=option)
    return schema_text(module, key, language=language)


def _field_message_keys(document, *, include_implicit_groups):
    keys = set()
    for path, ui in document.get('uiSchema', {}).get('fields', {}).items():
        keys.add(field_message_key(path, ui, 'label'))
        if ui.get('help_text') or ui.get('helpKey'):
            keys.add(field_message_key(path, ui, 'help'))
        if ui.get('groupKey') or include_implicit_groups and ui.get('group'):
            keys.add(field_message_key(path, ui, 'group'))
        for option, _ in ui.get('choices', ()):
            keys.add(field_message_key(path, ui, 'choice', option=option))
    return keys


def _check_locale_keys(module, required, paths):
    try:
        loaded = [set(load_messages(path)) for path in paths]
    except OSError:
        raise ValueError(f'Missing schema language pack for {module}.') from None
    common = set.intersection(*loaded)
    incomplete = (required | set.union(*loaded)) - common
    if incomplete:
        raise ValueError(f'Incomplete schema language pack for {module}: {sorted(incomplete)}')


def check_plugin_locale_coverage(plugin, document=None):
    """Validate a package's declared UI messages without opening other plugins."""
    if plugin.kind == 'locales':
        return
    if document is None:
        document = check_plugin_schema(plugin)
    paths = tuple(_plugin_asset(plugin.path.resolve(), 'locales', f'{language}.json')
                  for language in REQUIRED_SCHEMA_LANGUAGES)
    module = document.get('manifest')
    if module is None and not any(path.exists() for path in paths):
        return
    required = _field_message_keys(document, include_implicit_groups=module is not None)
    heading = (module or document.get('provider', {})).get('labelKey')
    if heading:
        required.add(heading)
    _check_locale_keys(document.get('id', plugin.id), required, paths)


def check_locale_coverage():
    """Require both languages to cover the bundled field declarations and the same extra keys."""
    from .schema_catalog import schema_documents

    check_plugin_schema_manifests()
    documents = schema_documents()
    manifest = schema_manifest()
    expected = {'common': _COMMON_KEYS | {
        item['labelKey'] for item in (*manifest['categories'], *manifest['modules'])
        if plugin_module_for_label(item['labelKey']) is None
    }}
    plugin_labels = {item['id']: item['labelKey'] for item in manifest['modules']
                     if plugin_module_for_label(item['labelKey']) == item['id']}
    for module, document in documents.items():
        keys = _field_message_keys(document, include_implicit_groups=True)
        if module in plugin_labels:
            keys.add(plugin_labels[module])
        expected[module] = keys

    for module, required in expected.items():
        _check_locale_keys(module, required, (_locale_path(language, module) for language in REQUIRED_SCHEMA_LANGUAGES))
