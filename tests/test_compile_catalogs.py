from contextlib import redirect_stderr
from gettext import GNUTranslations
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from utils import plugins
from utils.i18n import SOURCE_LANGUAGE, compile_catalogs


@skipUnless(find_spec('polib'), 'Catalog compilation requires the development dependency polib.')
class CompileCatalogTests(TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        self.directories = (base / 'first', base / 'second')
        self.plugin_root = base / 'plugins'
        self.enterContext(patch.object(plugins, 'ROOT', self.plugin_root))
        self.enterContext(patch.object(compile_catalogs, 'LOCALE_PATHS', self.directories))
        self.enterContext(patch.object(compile_catalogs, 'LANGUAGES', [
            (SOURCE_LANGUAGE, '简体中文'), ('en', 'English'), ('pt-br', 'Português (Brasil)'),
        ]))
        for directory in self.directories:
            self._catalog(directory, 'en', 'Language')
            self._catalog(directory, 'pt_BR', 'Idioma')

    @staticmethod
    def _catalog(directory, locale, translation=None):
        source = directory / locale / 'LC_MESSAGES' / 'django.po'
        if translation is not None:
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(
                'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                f'msgid "语言"\nmsgstr "{translation}"\n',
                encoding='utf-8',
            )
        return source

    def _failure(self, args):
        output = StringIO()
        with redirect_stderr(output), self.assertRaises(SystemExit) as error:
            compile_catalogs.main(args)
        self.assertEqual(error.exception.code, 1)
        return output.getvalue()

    def test_compiles_registered_non_source_languages_and_checks_stale_binaries(self):
        compile_catalogs.main([])
        compile_catalogs.main(['--check'])
        for directory in self.directories:
            for locale, expected in (('en', 'Language'), ('pt_BR', 'Idioma')):
                with self._catalog(directory, locale).with_suffix('.mo').open('rb') as stream:
                    self.assertEqual(GNUTranslations(stream).gettext('语言'), expected)
        self._catalog(self.directories[0], 'pt_BR').with_suffix('.mo').unlink()
        self.assertIn('pt_BR', self._failure(['--check']))

    def test_reports_conflicts_within_the_affected_language_before_writing(self):
        self._catalog(self.directories[1], 'pt_BR', 'Língua')
        error = self._failure([])
        self.assertIn('pt-br (first, second)', error)
        self.assertNotIn('en (first, second)', error)
        for directory in self.directories:
            self.assertEqual(list(directory.rglob('*.mo')), [])

    def test_missing_registered_catalog_fails_the_check(self):
        self._catalog(self.directories[1], 'pt_BR').unlink()
        self.assertIn('Missing catalog source:', self._failure(['--check']))

    def test_builds_optional_plugin_catalog_from_source(self):
        fixture = Path(__file__).parent / 'fixtures' / 'plugins' / 'locales' / 'ja'
        target = self.plugin_root / 'locales' / 'ja'
        copytree(fixture, target)
        relative_binary = Path('locale/ja/LC_MESSAGES/django.mo')
        binary = target / relative_binary
        binary.unlink()

        compile_catalogs.main([])
        compile_catalogs.main(['--check'])

        self.assertEqual(binary.read_bytes(), (fixture / relative_binary).read_bytes())
