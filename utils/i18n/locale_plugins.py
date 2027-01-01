"""Load local language packs once for each application process."""

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from gettext import GNUTranslations
from pathlib import Path
from struct import error as StructError

from django.utils.translation import to_locale

from utils import plugins


LANGUAGE_ID = re.compile(r'[a-z]{2,8}(?:-[a-z0-9]{2,8}){0,3}')
MAX_CATALOG_BYTES = 2 * 1024 * 1024
MAX_DICTIONARY_BYTES = 256 * 1024


@dataclass(frozen=True)
class LocalePack:
    plugin: plugins.Plugin
    label: str
    locale_path: Path
    frontend: dict[str, str]
    javascript: dict[str, str]


def locale_path(plugin):
    """Resolve the catalog within its own pack, including regional locale names."""
    root = plugin.path / 'locale'
    locale = to_locale(plugin.id)
    path = root / locale / 'LC_MESSAGES' / 'django.po'
    if not path.resolve().is_relative_to(plugin.path.resolve()):
        return None
    if root.is_dir() and any(child.name != locale and child.is_dir() for child in root.iterdir()):
        return None
    return path


def eligible_locale_plugins():
    from . import BUILTIN_LANGUAGES

    builtins = dict(BUILTIN_LANGUAGES)
    for plugin in plugins.discover('locales'):
        if (plugin.id not in builtins and LANGUAGE_ID.fullmatch(plugin.id)
                and 'translations' in plugin.manifest['capabilities']):
            yield plugin


def _dictionary(directory, name):
    file = directory / name
    try:
        if not file.resolve().is_relative_to(directory.resolve()) or not file.is_file():
            return {}
        with file.open('rb') as stream:
            content = stream.read(MAX_DICTIONARY_BYTES + 1)
        if len(content) > MAX_DICTIONARY_BYTES:
            return {}
        value = json.loads(content)
    except (OSError, ValueError, RuntimeError):
        return {}
    if not isinstance(value, dict) or any(not isinstance(text, str) for text in value.values()):
        return {}
    return {key: text for key, text in value.items() if text}


@lru_cache(maxsize=1)
def installed_locale_packs():
    loaded = []
    for plugin in eligible_locale_plugins():
        try:
            source = locale_path(plugin)
            if source is None:
                continue
            binary = source.with_suffix('.mo')
            if not binary.resolve().is_relative_to(plugin.path.resolve()) or not binary.is_file():
                continue
            if binary.stat().st_size > MAX_CATALOG_BYTES:
                continue
            with binary.open('rb') as stream:
                GNUTranslations(stream)
            loaded.append(LocalePack(
                plugin, plugin.manifest['label'], plugin.path / 'locale',
                _dictionary(plugin.path, 'frontend.json'), _dictionary(plugin.path, 'javascript.json'),
            ))
        except (OSError, ValueError, StructError, LookupError, RuntimeError):
            continue
    return tuple(loaded)


def locale_plugins():
    return tuple(pack.plugin for pack in installed_locale_packs())
