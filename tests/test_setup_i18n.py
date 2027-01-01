import re
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.test import Client, SimpleTestCase, override_settings

from apps.setup import settings as setup_settings
from apps.setup.server import SetupState
from apps.setup.wizard import _result


HOST = '127.0.0.1:8765'
ORIGIN = f'http://{HOST}'
SITE = 'https://passwords.example.test'
FIXTURE_PASSWORD = 'Setup-test-password123!'
ACTIVATION_CODE = 'test-activation-' + 'A' * 27
SET_LANGUAGE = '/i18n/set-language/'


@override_settings(
    ROOT_URLCONF=setup_settings.ROOT_URLCONF,
    ALLOWED_HOSTS=setup_settings.ALLOWED_HOSTS,
    TEMPLATES=setup_settings.TEMPLATES,
    MIDDLEWARE=setup_settings.MIDDLEWARE,
    LANGUAGE_CODE=setup_settings.LANGUAGE_CODE,
    LANGUAGES=setup_settings.LANGUAGES,
    LOCALE_PATHS=setup_settings.LOCALE_PATHS,
    LANGUAGE_COOKIE_NAME=setup_settings.LANGUAGE_COOKIE_NAME,
    CSRF_FAILURE_VIEW=setup_settings.CSRF_FAILURE_VIEW,
    CSRF_COOKIE_NAME=setup_settings.CSRF_COOKIE_NAME,
    SESSION_ENGINE=setup_settings.SESSION_ENGINE,
    SESSION_COOKIE_NAME=setup_settings.SESSION_COOKIE_NAME,
    SESSION_COOKIE_SECURE=False,
    CSRF_COOKIE_SECURE=False,
)
class SetupLanguageTests(SimpleTestCase):
    def setUp(self):
        token_file = Path(self.enterContext(TemporaryDirectory())) / 'setup-token'
        self.state = SetupState(token_file, environ={'LDAP_LOGIN_USER': 'fixture-directory-user'})
        self.addCleanup(self.state.close)
        self.enterContext(override_settings(SETUP_STATE=self.state))
        self.token = token_file.read_text().strip()
        self.browser = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)

    def post(self, path='/', **fields):
        return self.browser.post(path, {
            'csrfmiddlewaretoken': self.browser.cookies[settings.CSRF_COOKIE_NAME].value,
            **fields,
        }, HTTP_ORIGIN=ORIGIN)

    def switch(self, language):
        page = self.browser.get('/')
        destination = re.search(r'name="next" value="([^"]+)"', page.content.decode())
        self.assertIsNotNone(destination)
        response = self.post(SET_LANGUAGE, language=language, next=unescape(destination[1]))
        self.assertRedirects(response, '/', status_code=303)
        self.assertEqual(response.cookies[setup_settings.LANGUAGE_COOKIE_NAME].value, language)
        return self.browser.get('/')

    def reach_preflight(self):
        self.assertRedirects(self.post(action='authorize', token=self.token), '/')
        self.assertRedirects(self.post(action='continue', step='site', home_url=SITE), '/')
        self.assertContains(self.browser.get('/'), 'Primary directory host name or IP address')
        self.assertRedirects(self.post(
            action='continue', step='directory', ldap_type='openldap', host='directory.example.test',
            base_dn='dc=example,dc=test', disable_policy='shadow_expire',
        ), '/')
        self.assertContains(self.browser.get('/'), 'Password reset verification methods')
        self.assertRedirects(self.post(action='continue', step='authentication', directory_login='on'), '/')
        self.assertRedirects(self.post(action='continue', step='administrator', username='first-admin'), '/')

    def test_wizard_language_cookie_is_separate_and_token_is_not_returned(self):
        self.browser.cookies['django_language'] = 'en'
        initial = self.browser.get('/')
        self.assertContains(initial, '进入安装向导')
        self.assertEqual(initial['Content-Language'], 'zh-hans')
        self.assertNotContains(initial, self.token)
        self.assertContains(initial, 'class="language-selector ui-dropdown" data-ui-dropdown')
        self.assertContains(initial, 'src="/assets/setup.js" defer')
        self.assertContains(self.browser.get('/assets/setup.js'), 'details[data-ui-dropdown]')
        self.assertContains(self.browser.get('/assets/setup.css'), '.language-options .ui-dropdown-item')

        english = self.switch('en')
        self.assertContains(english, '<html lang="en">')
        self.assertContains(english, 'Open the setup wizard')
        self.assertEqual(self.browser.cookies['django_language'].value, 'en')

        self.assertContains(
            self.post(action='authorize', token='wrong'), 'The token is incorrect, expired, or already used.',
            status_code=403,
        )
        self.assertContains(self.browser.get('/missing'), 'Page not found', status_code=404)
        self.assertContains(self.browser.get(f'/?token={self.token}'), 'Open the setup wizard')
        self.assertNotContains(self.browser.get(f'/?token={self.token}'), SET_LANGUAGE)
        self.assertContains(self.switch('zh-hans'), '进入安装向导')

    def test_real_preflight_results_are_translated_again_after_switching(self):
        self.switch('en')
        self.reach_preflight()
        self.assertRedirects(self.post(action='preflight', step='preflight'), '/')
        english = self.browser.get('/')
        self.assertContains(english, 'Set DJANGO_SECRET_KEY, LDAP_LOGIN_PASSWORD in the deployment environment.')
        self.assertContains(english, 'Production configuration')
        self.assertNotContains(english, 'fixture-directory-user')
        self.assertContains(self.switch('zh-hans'), '请设置部署变量 DJANGO_SECRET_KEY、LDAP_LOGIN_PASSWORD。')

    def test_language_switch_preserves_preflight_and_downloaded_yaml(self):
        self.switch('en')
        self.reach_preflight()
        checks = [_result('生产配置', True, '已通过生产配置校验。')]
        with patch('apps.setup.wizard.preflight', return_value=checks) as preflight:
            self.assertRedirects(self.post(action='preflight', step='preflight'), '/')
            status = self.browser.get('/')
            self.assertContains(status, 'Initializing the management database. Keep this page open.')
            self.assertContains(status, 'Production configuration validation passed.')
            english = self.post(action='backup', step='preflight')
            self.assertEqual(english.status_code, 200)
            self.assertContains(self.switch('zh-hans'), '已通过生产配置校验。')
            chinese = self.post(action='backup', step='preflight')
            self.assertEqual(chinese.content, english.content)
            self.assertNotContains(chinese, 'fixture-directory-user')
            self.assertContains(self.switch('en'), 'Production configuration validation passed.')
            preflight.assert_called_once()

        mismatch = self.post(
            action='finish', step='preflight', password=FIXTURE_PASSWORD, password_confirm='different-value',
        )
        self.assertContains(mismatch, 'The passwords do not match.', status_code=422)
        self.assertNotContains(mismatch, FIXTURE_PASSWORD, status_code=422)
        with patch('apps.setup.bootstrap.run_bootstrap', return_value=ACTIVATION_CODE) as bootstrap:
            finished = self.post(
                action='finish', step='preflight', password=FIXTURE_PASSWORD, password_confirm=FIXTURE_PASSWORD,
            )
            self.assertContains(finished, 'Save the administrator activation code')
            self.assertContains(finished, 'Administrator <strong>first-admin</strong> was created.')
            self.assertContains(finished, ACTIVATION_CODE, count=1)
            self.assertNotContains(finished, SET_LANGUAGE)
            self.assertNotContains(finished, '/assets/setup.js')
            bootstrap.assert_called_once_with(english.content.decode(), 'first-admin', FIXTURE_PASSWORD, self.state.environ)
