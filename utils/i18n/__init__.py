"""Shared language settings for the application and standalone setup wizard."""

from pathlib import Path

from .locale_plugins import installed_locale_packs


SOURCE_LANGUAGE = 'zh-hans'
BUILTIN_LANGUAGES = ((SOURCE_LANGUAGE, '简体中文'), ('en', 'English'))
CATALOG_DIRECTORIES = (
    'common', 'employee', 'employee_views', 'console', 'console_config', 'console_views', 'setup',
)
BUILTIN_LOCALE_PATHS = [Path(__file__).resolve().parent / name for name in CATALOG_DIRECTORIES]


def language_settings():
    packs = installed_locale_packs()
    languages = [*BUILTIN_LANGUAGES, *((pack.plugin.id, pack.label) for pack in packs)]
    locale_paths = [*BUILTIN_LOCALE_PATHS, *(pack.locale_path for pack in packs)]
    return languages, locale_paths


LANGUAGES, LOCALE_PATHS = language_settings()
