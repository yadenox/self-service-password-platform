"""Build Django catalogs for registered target languages with polib.

Run `python -m utils.i18n.compile_catalogs` from the repository root.
Use `--check` to verify that all checked-in binaries match their sources.
"""

import argparse

from django.utils.translation import to_locale

from . import BUILTIN_LANGUAGES as LANGUAGES
from . import BUILTIN_LOCALE_PATHS as LOCALE_PATHS
from . import SOURCE_LANGUAGE
from .locale_plugins import eligible_locale_plugins, locale_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args(argv)
    try:
        import polib
    except ImportError:
        parser.exit(1, 'Install polib in the development environment to compile catalogs.\n')

    sources = {
        language: [directory / to_locale(language) / 'LC_MESSAGES' / 'django.po' for directory in LOCALE_PATHS]
        for language, _label in LANGUAGES if language != SOURCE_LANGUAGE
    }
    for plugin in eligible_locale_plugins():
        source = locale_path(plugin)
        if source is None:
            parser.exit(1, f'Invalid catalog layout for language pack: {plugin.id}\n')
        if not source.with_suffix('.mo').resolve().is_relative_to(plugin.path.resolve()):
            parser.exit(1, f'Catalog destination leaves the language pack: {plugin.id}\n')
        sources[plugin.id] = [source]

    catalogs = []
    conflicts = []
    for language, language_sources in sources.items():
        translations = {}
        for source in language_sources:
            if not source.is_file():
                parser.exit(1, f'Missing catalog source: {source}\n')
            catalog = polib.pofile(str(source), check_for_duplicates=True)
            directory = source.parents[2].name
            for entry in catalog.translated_entries():
                key = (entry.msgctxt, entry.msgid)
                value = (entry.msgstr, entry.msgid_plural, entry.msgstr_plural)
                first_value, first_directory = translations.setdefault(key, (value, directory))
                if first_value != value:
                    conflicts.append(f'{language} ({first_directory}, {directory}): {entry.msgid!r}')
            catalogs.append((source.with_suffix('.mo'), catalog.to_binary()))

    if conflicts:
        parser.exit(1, 'Conflicting translations across catalogs:\n' + '\n'.join(conflicts) + '\n')

    if args.check:
        stale = [path for path, binary in catalogs if not path.is_file() or path.read_bytes() != binary]
        if stale:
            parser.exit(1, 'Catalogs need recompilation:\n' + '\n'.join(map(str, stale)) + '\n')
    else:
        for path, binary in catalogs:
            path.write_bytes(binary)


if __name__ == '__main__':
    main()
