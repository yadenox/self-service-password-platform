import re
import stat
import sys
import time
from base64 import b64decode, b64encode
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import Mock, patch

from django import forms
from django.test import Client, SimpleTestCase, override_settings
from django.urls import Resolver404, resolve

from apps.setup import settings as wizard_settings
from apps.setup.bootstrap import BootstrapError
from apps.setup.server import ATTEMPT_LIMIT, SetupState


ORIGIN = 'http://127.0.0.1:8765'
HOST = '127.0.0.1:8765'
PASSWORD = 'Only!a-fixture-password8'
ACTIVATION = 'fixture-activation-' + 'A' * 24
ENCRYPTION_FIXTURE = 'this-is-an-environment-secret-never-sent-to-the-browser'
CONFIG = '''app:
  secret_key: ${DJANGO_SECRET_KEY}
ldap:
  login_user: ${LDAP_LOGIN_USER}
  login_password: ${LDAP_LOGIN_PASSWORD}
'''


class Site(forms.Form):
    home_url = forms.URLField(label='站点地址')


class Directory(forms.Form):
    host = forms.CharField(label='目录服务器')


class Authentication(forms.Form):
    directory_login = forms.BooleanField(label='目录账号登录', required=False)


class Administrator(forms.Form):
    username = forms.CharField(label='账号')


class WizardError(ValueError):
    pass


@override_settings(
    ROOT_URLCONF=wizard_settings.ROOT_URLCONF, ALLOWED_HOSTS=wizard_settings.ALLOWED_HOSTS,
    TEMPLATES=wizard_settings.TEMPLATES, MIDDLEWARE=wizard_settings.MIDDLEWARE,
    CSRF_FAILURE_VIEW=wizard_settings.CSRF_FAILURE_VIEW, CSRF_COOKIE_NAME=wizard_settings.CSRF_COOKIE_NAME,
    SESSION_ENGINE=wizard_settings.SESSION_ENGINE, SESSION_COOKIE_NAME=wizard_settings.SESSION_COOKIE_NAME,
    SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False,
)
class SetupWebTests(SimpleTestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.token_file = root / 'private-token'
        self.environ = {
            'DJANGO_SECRET_KEY': ENCRYPTION_FIXTURE, 'LDAP_LOGIN_USER': 'directory-service',
            'LDAP_LOGIN_PASSWORD': 'directory-service-password',
        }
        self.state = SetupState(self.token_file, environ=self.environ)
        self.addCleanup(self.state.close)
        self.enterContext(override_settings(SETUP_STATE=self.state))
        self.token = self.token_file.read_text().strip()
        self.browser = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
        self.wizard = ModuleType('apps.setup.wizard')
        self.wizard.STEP_FORMS = {'site': Site, 'directory': Directory,
                                  'authentication': Authentication, 'administrator': Administrator}
        self.wizard.WizardError = WizardError
        self.wizard.build_config = Mock(return_value=CONFIG)
        self.wizard.preflight = Mock(return_value=[{'name': '目录连接', 'ok': True, 'message': '只读校验通过。'}])
        self.enterContext(patch.dict(sys.modules, {'apps.setup.wizard': self.wizard}))
        self.bootstrap = self.enterContext(patch('apps.setup.bootstrap.run_bootstrap', return_value=ACTIVATION))

    def post(self, browser=None, *, origin=ORIGIN, csrf=True, **form):
        browser = self.browser if browser is None else browser
        if csrf:
            if wizard_settings.CSRF_COOKIE_NAME not in browser.cookies:
                browser.get('/')
            form['csrfmiddlewaretoken'] = browser.cookies[wizard_settings.CSRF_COOKIE_NAME].value
        return browser.post('/', form, HTTP_ORIGIN=origin)

    def unlock(self):
        self.assertEqual(self.post(action='authorize', token=self.token).status_code, 302)

    def enter_values(self):
        values = {
            'site': {'home_url': 'https://passwords.example.test'},
            'directory': {'host': 'directory.example.test'},
            'authentication': {'directory_login': 'on'},
            'administrator': {'username': 'first-admin'},
        }
        for step, fields in values.items():
            self.assertEqual(self.post(action='continue', step=step, **fields).status_code, 302)

    def prepare_final_step(self):
        self.unlock()
        self.enter_values()
        self.assertEqual(self.post(action='preflight', step='preflight').status_code, 302)

    def test_standalone_urls_and_configuration(self):
        self.assertEqual(resolve('/').url_name, 'setup_wizard')
        with self.assertRaises(Resolver404):
            resolve('/assets/setup.css', urlconf='config.urls')
        for path in ('/', '/assets/setup.css', '/assets/setup.js'):
            response = self.browser.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn('no-store', response['Cache-Control'])
            self.assertEqual(response['X-Frame-Options'], 'DENY')
            self.assertEqual(response['Referrer-Policy'], 'same-origin')
            self.assertNotIn(self.token.encode(), response.content)

    def test_token_file_mode_and_file_cannot_be_replaced_at_start(self):
        self.assertEqual(stat.S_IMODE(self.token_file.stat().st_mode), 0o600)
        with self.assertRaises(FileExistsError):
            SetupState(self.token_file)
        self.assertEqual(self.token_file.read_text().strip(), self.token)

    def test_token_is_consumed_once_and_never_returned(self):
        self.unlock()
        self.assertFalse(self.token_file.exists())
        self.assertNotIn(self.token.encode(), self.browser.get('/').content)
        other = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
        rejected = self.post(other, action='authorize', token=self.token)
        self.assertEqual(rejected.status_code, 403)
        self.assertNotIn(self.token.encode(), rejected.content)
        self.assertContains(self.browser.get('/'), '站点地址')

    def test_foreign_host_origin_and_missing_csrf_are_rejected(self):
        self.assertEqual(self.browser.get('/', HTTP_HOST='foreign.example').status_code, 400)
        self.assertEqual(self.post(action='authorize', token=self.token, csrf=False).status_code, 403)
        self.assertEqual(self.post(action='authorize', token=self.token, origin='http://foreign.example').status_code, 403)
        self.assertTrue(self.token_file.exists())
        self.unlock()

    def test_expiry_and_throttle(self):
        for _ in range(ATTEMPT_LIMIT):
            self.assertEqual(self.post(action='authorize', token='incorrect').status_code, 403)
        limited = self.post(action='authorize', token=self.token)
        self.assertEqual(limited.status_code, 429)
        self.assertGreater(int(limited['Retry-After']), 0)
        self.state.deadline = time.monotonic() - 1
        self.assertEqual(self.browser.get('/').status_code, 410)

    def test_only_nonsecret_known_fields_are_retained_and_steps_cannot_be_skipped(self):
        self.unlock()
        self.assertEqual(self.post(action='continue', step='administrator', username='early').status_code, 409)
        self.assertEqual(self.post(action='continue', step='site', home_url='https://passwords.example.test',
                                   password=PASSWORD).status_code, 302)
        self.assertEqual(self.post(action='back', step='directory').status_code, 302)
        restored = self.browser.get('/')
        self.assertContains(restored, 'https://passwords.example.test')
        self.assertNotContains(restored, PASSWORD)
        self.assertNotIn(PASSWORD, repr(dict(self.browser.session)))

    def test_failed_preflight_blocks_export_and_creating_administrator(self):
        self.unlock()
        self.enter_values()
        self.wizard.preflight.return_value = [{'name': '目录连接', 'ok': False, 'message': '证书校验未通过。'}]
        self.assertEqual(self.post(action='preflight', step='preflight').status_code, 302)
        self.assertContains(self.browser.get('/'), '证书校验未通过')
        self.assertEqual(self.post(action='backup', step='preflight').status_code, 409)
        self.assertEqual(self.post(action='finish', step='preflight', password=PASSWORD, password_confirm=PASSWORD).status_code, 409)
        self.bootstrap.assert_not_called()

    def test_deployment_summary_reports_presence_without_returning_secrets(self):
        redis_url = 'redis://:private-redis-fixture@redis.example.test/1'
        with patch.object(self.state, 'environ', {**self.environ, 'REDIS_URL': redis_url, 'SSPP_DB_ENGINE': 'postgresql'}):
            self.unlock()
            summary = self.browser.get('/')
        self.assertContains(summary, 'PostgreSQL')
        self.assertContains(summary, 'Redis')
        self.assertContains(summary, '数据库密码')
        self.assertContains(summary, '缺失')
        for hidden in (*self.environ.values(), redis_url):
            self.assertNotContains(summary, hidden)

    def test_backup_and_final_download_match_and_activation_is_shown_once(self):
        self.prepare_final_step()
        self.assertContains(self.browser.get('/'), '备份 config.yaml')
        backup = self.post(action='backup', step='preflight')
        self.assertIn('attachment', backup['Content-Disposition'])
        self.assertEqual(backup.content.decode(), CONFIG)
        self.assertNotIn(ACTIVATION.encode(), backup.content)
        self.bootstrap.assert_not_called()
        self.assertFalse(self.state.finished)
        result = self.post(action='finish', step='preflight', password=PASSWORD, password_confirm=PASSWORD)
        self.assertEqual(result.status_code, 200)
        self.assertContains(result, '保存管理员激活凭证')
        self.assertContains(result, ACTIVATION, count=1)
        encoded = re.search(rb'href="data:application/yaml;base64,([A-Za-z0-9+/=]+)"', result.content)
        self.assertEqual(b64decode(encoded.group(1), validate=True), backup.content)
        stylesheet = re.search(rb'<style>(.*?)</style>', result.content, re.DOTALL).group(1)
        digest = b64encode(sha256(stylesheet).digest()).decode('ascii')
        self.assertIn(f"'sha256-{digest}'", result['Content-Security-Policy'])
        self.assertIn('no-store', result['Cache-Control'])
        self.assertNotContains(result, ENCRYPTION_FIXTURE)
        self.assertNotContains(result, PASSWORD)
        self.bootstrap.assert_called_once_with(CONFIG, 'first-admin', PASSWORD, self.state.environ)
        self.assertTrue(self.state.finished)
        self.assertNotIn(ACTIVATION, repr(dict(self.browser.session)))
        repeated = self.post(action='finish', step='preflight', password=PASSWORD, password_confirm=PASSWORD)
        self.assertNotContains(repeated, ACTIVATION, status_code=410)
        self.assertEqual(self.bootstrap.call_count, 1)

    def test_password_errors_do_not_echo_and_unknown_outcome_stops(self):
        self.prepare_final_step()
        mismatch = self.post(action='finish', step='preflight', password=PASSWORD, password_confirm='not-matching')
        self.assertContains(mismatch, '两次输入的密码不一致', status_code=422)
        self.assertNotContains(mismatch, PASSWORD, status_code=422)
        self.bootstrap.assert_not_called()
        self.bootstrap.side_effect = BootstrapError('UNKNOWN_RESULT')
        unknown = self.post(action='finish', step='preflight', password=PASSWORD, password_confirm=PASSWORD)
        self.assertContains(unknown, '无法确认初始化结果', status_code=409)
        self.assertContains(unknown, 'console_mfa --activate=', status_code=409)
        self.assertNotContains(unknown, PASSWORD, status_code=409)
        self.assertTrue(self.state.finished)
