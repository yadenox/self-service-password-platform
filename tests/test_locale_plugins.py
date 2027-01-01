import json
import re
from html import unescape
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.test import Client, SimpleTestCase, override_settings
from django.utils.translation import gettext, override

from apps.setup import settings as setup_settings
from apps.setup.server import SetupState
from utils import plugins
from utils.i18n import language_settings
from utils.i18n.locale_plugins import installed_locale_packs


PLUGIN_FIXTURES = Path(__file__).parent / 'fixtures' / 'plugins'


class LanguagePluginTests(SimpleTestCase):
    def setUp(self):
        installed_locale_packs.cache_clear()
        self.addCleanup(installed_locale_packs.cache_clear)
        with patch.object(plugins, 'ROOT', PLUGIN_FIXTURES):
            languages, paths = language_settings()
        self.assertIn(('ja', '日本語'), languages)
        self.enterContext(override_settings(LANGUAGES=languages, LOCALE_PATHS=paths, CONTROL_ENABLED=True))

    def _switch(self, browser, path):
        response = browser.get(path, HTTP_ACCEPT_LANGUAGE='en')
        self.assertContains(response, 'value="ja" lang="ja"')
        self.assertContains(response, '日本語')
        token = re.search(r'name="next" value="([^"]+)"', response.content.decode())
        self.assertIsNotNone(token)
        selected = browser.post('/i18n/set-language/', {
            'language': 'ja', 'next': unescape(token[1]),
            'csrfmiddlewaretoken': browser.cookies[settings.CSRF_COOKIE_NAME].value,
        })
        self.assertRedirects(selected, path, status_code=303)
        self.assertEqual(selected.cookies[settings.LANGUAGE_COOKIE_NAME].value, 'ja')
        response = browser.get(path, HTTP_ACCEPT_LANGUAGE='en')
        self.assertEqual(response['Content-Language'], 'ja')
        self.assertContains(response, '<html lang="ja">')
        return response

    def test_selects_plugin_language_on_the_employee_portal_and_console(self):
        for path, label in (('/help', 'メインコンテンツへ移動'), ('/console/login/', '管理コンソール')):
            with self.subTest(path=path):
                page = self._switch(Client(enforce_csrf_checks=True), path)
                self.assertContains(page, label)
                payload = re.search(r'id="sspp-language-pack"[^>]*>(.*?)</script>', page.content.decode())
                self.assertIsNotNone(payload)
                self.assertEqual(json.loads(payload[1])['javascript']['正在加载…'], '読み込み中…')

    def test_installed_language_negotiates_and_missing_messages_fall_back(self):
        browser = Client()
        self.assertContains(browser.get('/help', HTTP_ACCEPT_LANGUAGE='ja-JP'), '<html lang="ja">')
        with override('ja'):
            self.assertEqual(gettext('运维'), '運用')
            self.assertEqual(gettext('账号安全'), '账号安全')
        english = browser.get('/help', HTTP_ACCEPT_LANGUAGE='en')
        self.assertContains(english, 'Skip to main content')
        self.assertNotContains(english, 'sspp-language-pack')

    def test_setup_wizard_registers_the_same_pack_with_its_own_cookie(self):
        token_path = Path(self.enterContext(TemporaryDirectory())) / 'setup-token'
        state = SetupState(token_path, environ={})
        self.addCleanup(state.close)
        names = ('ROOT_URLCONF', 'ALLOWED_HOSTS', 'TEMPLATES', 'MIDDLEWARE', 'LANGUAGE_COOKIE_NAME', 'CSRF_COOKIE_NAME',
                 'SESSION_ENGINE', 'SESSION_COOKIE_NAME', 'CSRF_FAILURE_VIEW')
        setup = {name: getattr(setup_settings, name) for name in names}
        with override_settings(**setup, SETUP_STATE=state, SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False):
            browser = Client(enforce_csrf_checks=True, HTTP_HOST='127.0.0.1:8765')
            page = self._switch(browser, '/')
            self.assertContains(page, 'セットアップウィザードを開く')
            self.assertNotContains(page, token_path.read_text().strip())
            self.assertNotIn('django_language', browser.cookies)

    def test_invalid_optional_dictionary_falls_back_and_extra_catalog_is_rejected(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        pack_directory = root / 'locales' / 'ja'
        copytree(PLUGIN_FIXTURES / 'locales' / 'ja', pack_directory)
        (pack_directory / 'javascript.json').write_text('{"broken": false}', encoding='utf-8')
        with patch.object(plugins, 'ROOT', root):
            installed_locale_packs.cache_clear()
            pack, = installed_locale_packs()
            self.assertEqual(pack.plugin.id, 'ja')
            self.assertEqual(pack.javascript, {})

            (pack_directory / 'locale' / 'en').mkdir()
            installed_locale_packs.cache_clear()
            self.assertEqual(installed_locale_packs(), ())
