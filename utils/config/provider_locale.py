"""Localize presentation metadata from a trusted extension's own files."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import re
from sys import modules


_LANGUAGE = re.compile(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*')
_PACKAGED_SOURCES = {'__init__.py', 'provider.py', 'schema.json'}


def _load_locales(source):
    from utils.i18n import LANGUAGES

    source = Path(source).resolve()
    name = 'locales' if source.name in _PACKAGED_SOURCES else source.stem.removesuffix('.schema') + '.locales'
    directory = source.parent / name
    catalogs = {}
    for language, _ in LANGUAGES:
        if not isinstance(language, str):
            continue
        language = language.lower().replace('_', '-')
        if not _LANGUAGE.fullmatch(language):
            continue
        path = directory / f'{language}.json'
        if not path.is_file():
            continue
        if not path.resolve().is_relative_to(source.parent):
            raise ValueError('Extension locales must be shipped with the extension.')
        from utils.config.schema_i18n import load_messages

        catalogs[language] = load_messages(path)
    return catalogs


def _messages(catalogs, key):
    return {language: catalog[key] for language, catalog in catalogs.items() if key in catalog}


def _field_locale(field, section, extension_label, catalogs, declarations, label_key, group_key):
    from utils.config.schema_i18n import field_message_key

    path = f'{section}.{field.path}'
    declared = declarations.get(path, {})
    group = _messages(catalogs, field_message_key(path, declared, 'group'))
    if not group and field.group == '常规':
        group = _messages(catalogs, group_key) or _messages(catalogs, label_key)
    data = {
        'label': _messages(catalogs, field_message_key(path, declared, 'label')),
        'help': _messages(catalogs, field_message_key(path, declared, 'help')),
        'group': group,
        'choices': {key: found for key, _ in field.choices
                    if (found := _messages(catalogs, field_message_key(path, declared, 'choice', option=key)))},
    }
    if not any(data.values()):
        return field
    if group:
        data['groupSource'] = extension_label if field.group == '常规' else field.group
    return replace(field, _ui_schema={**(field._ui_schema or {}), 'pluginLocale': data})


def localize_extension(extension, *, source, section, field_keys=None, label_key='module.label', group_key='group.title'):
    """Attach an extension's display messages without translating its runtime metadata.

    Supply the trusted Python or Schema file path from the extension's code.
    Messages beside that file are selected when a page is rendered.
    """
    catalogs = _load_locales(source)
    if not catalogs:
        return extension
    declarations = field_keys or {}
    options = (section, extension.label, catalogs, declarations, label_key, group_key)
    return replace(
        extension,
        fields=tuple(_field_locale(field, *options) for field in extension.fields),
        realm_fields=tuple(_field_locale(field, *options) for field in extension.realm_fields),
        _localized_label=_messages(catalogs, label_key),
    )


def field_messages(field):
    """Project only the localized UI strings belonging to this trusted field."""
    messages = (field._ui_schema or {}).get('pluginLocale')
    return {'pluginLocale': deepcopy(messages)} if messages else {}


def _translated(messages):
    if not messages:
        return None
    from django.utils.translation import get_language

    from utils.config.schema_i18n import localized_message
    from utils.i18n import SOURCE_LANGUAGE

    current = (get_language() or SOURCE_LANGUAGE).lower().replace('_', '-')
    base = current.partition('-')[0]
    requested = {current, base, 'en'}
    if base == SOURCE_LANGUAGE.partition('-')[0]:
        requested.add(SOURCE_LANGUAGE)
    fallback = {language: {'value': text} for language, text in messages.items()
                if language in requested}
    return localized_message(fallback, 'value', language=current)


def field_label(item):
    return _translated(item.get('pluginLocale', {}).get('label'))


def field_help(item):
    return _translated(item.get('pluginLocale', {}).get('help'))


def field_choice(item, key):
    return _translated(item.get('pluginLocale', {}).get('choices', {}).get(key))


def group_label(item):
    messages = item.get('pluginLocale', {})
    translated = _translated(messages.get('group'))
    if translated is None:
        return None
    source = messages['groupSource']
    original = item.get('module_label', item.get('group', ''))
    if original == source or original.startswith(f'{source} ('):
        return translated + original[len(source):]
    if original.endswith(f' · {source}'):
        return original[:-len(source)] + translated
    return None


def adapter_label(kind, provider, original, *, module_label_only=False):
    """Translate the declared adapter label, preserving configured login labels."""
    from utils.config.extensions import _providers

    adapter = _providers(kind).get(provider)
    extension = getattr(adapter, 'config_extension', None)
    if not getattr(extension, '_localized_label', None):
        return None
    if module_label_only:
        return _translated(extension._localized_label) if original == extension.label else None
    login = getattr(adapter, 'login', None)
    if original in (extension.label, getattr(login, 'label', None), getattr(login, 'admin_label', None)):
        return _translated(extension._localized_label)
    return None


def registered_login(provider):
    """Look up a login that has already been registered, without starting discovery."""
    factory = getattr(modules.get('utils.oauth.factory'), 'OAuthFactory', None)
    return factory.login_for(provider) if factory is not None and type(provider) is str else None


def authentication_label(provider, original):
    login = registered_login(provider)
    if login is None or original not in (login.label, login.admin_label):
        return original
    distinct_labels = bool(login.admin_label and login.admin_label != login.label)
    return adapter_label('oauth', provider, original, module_label_only=distinct_labels) or original
