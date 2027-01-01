import re
from unittest.mock import patch

from django.conf import settings
from django.core import signing
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve, reverse

from utils.config.managed import ManagedField
from utils.i18n.navigation import DESTINATION_SALT, page_destination


class LanguageSelectionTests(SimpleTestCase):
    def setUp(self):
        self.browser = Client(enforce_csrf_checks=True)
        self.endpoint = reverse('set_language')

    def _selection(self, response, language):
        match = re.search(rb'name="next" value="([^"]+)"', response.content)
        self.assertIsNotNone(match)
        return {
            'language': language,
            'next': match[1].decode(),
            'csrfmiddlewaretoken': self.browser.cookies[settings.CSRF_COOKIE_NAME].value,
        }

    def test_browser_language_and_chinese_fallback(self):
        for accepted, language, label in (
            ('', 'zh-hans', '跳到主要内容'),
            ('fr-CA,fr;q=0.9', 'zh-hans', '跳到主要内容'),
            ('en-US,en;q=0.8', 'en', 'Skip to main content'),
            ('zh-CN,zh;q=0.9,en;q=0.8', 'zh-hans', '跳到主要内容'),
        ):
            with self.subTest(accepted=accepted):
                page = self.browser.get('/help', HTTP_ACCEPT_LANGUAGE=accepted)
                self.assertContains(page, f'<html lang="{language}">')
                self.assertContains(page, label)
                self.assertEqual(page.headers['Content-Language'], language)

    def test_switch_preserves_navigation_and_verification_session(self):
        session = self.browser.session
        session['pending_verification'] = 'active'
        session.save()
        session_key = session.session_key
        location = '/login?method=directory&next=security'

        form = self._selection(self.browser.get(location + '&extra=discarded'), 'en')
        response = self.browser.post(self.endpoint, form)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['Location'], location)
        cookie = response.cookies[settings.LANGUAGE_COOKIE_NAME]
        self.assertEqual(cookie.value, 'en')
        self.assertTrue(cookie['httponly'])
        self.assertEqual(cookie['samesite'], 'Lax')
        self.assertEqual(self.browser.session.session_key, session_key)
        self.assertEqual(self.browser.session['pending_verification'], 'active')

        page = self.browser.get(location, HTTP_ACCEPT_LANGUAGE='zh-CN')
        self.assertContains(page, '<html lang="en">')
        self.assertContains(page, 'value="zh-hans"')

        response = self.browser.post(self.endpoint, self._selection(page, 'zh-hans'))
        self.assertEqual(response.headers['Location'], location)
        page = self.browser.get(location, HTTP_ACCEPT_LANGUAGE='en-GB')
        self.assertContains(page, '<html lang="zh-hans">')

    def test_switch_post_requires_csrf_and_supported_language(self):
        form = self._selection(self.browser.get('/help'), 'en')
        self.assertEqual(self.browser.get(self.endpoint).status_code, 405)
        self.assertEqual(self.browser.post(self.endpoint, {'language': 'en', 'next': form['next']}).status_code, 403)
        for language in ('fr', 'en-US', ('en', 'zh-hans')):
            with self.subTest(language=language):
                response = self.browser.post(self.endpoint, {**form, 'language': language})
                self.assertEqual(response.status_code, 400)
                self.assertNotIn(settings.LANGUAGE_COOKIE_NAME, response.cookies)

    @override_settings(LANGUAGES=[('zh-hans', '简体中文'), ('en', 'English'), ('de', 'Deutsch')])
    def test_language_menu_uses_configured_names_and_marks_current_language(self):
        page = self.browser.get('/help', HTTP_ACCEPT_LANGUAGE='en')
        self.assertContains(page, 'class="language-selector ui-dropdown" data-ui-dropdown')
        self.assertContains(page, '<span lang="en">English</span>', html=True)
        self.assertContains(page, 'value="en" lang="en" aria-current="true" disabled')
        self.assertContains(page, 'value="de" lang="de"')
        result = self.browser.post(self.endpoint, self._selection(page, 'de'))
        self.assertEqual(result.status_code, 303)
        self.assertEqual(result.cookies[settings.LANGUAGE_COOKIE_NAME].value, 'de')

    @override_settings(SSPP_FILE_CONFIG=True)
    def test_signed_configuration_form_may_replace_only_its_group(self):
        url = reverse('console_settings') + '?mode=form&group=appearance'
        request = RequestFactory().get(url)
        request.resolver_match = resolve(request.path)
        request.console_file_config = True
        markup = render_to_string('language_selector.html', request=request)
        self.assertIn('name="group" value="" data-config-language-group', markup)
        form = self._selection(self.browser.get('/help'), 'en')
        form.update(next=page_destination(request), group='password-policy')
        response = self.browser.post(self.endpoint, form)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response['Location'], reverse('console_settings') + '?mode=form&group=password-policy')

        form['group'] = ''
        self.assertURLEqual(self.browser.post(self.endpoint, form)['Location'], url)

    @override_settings(SSPP_FILE_CONFIG=True)
    def test_group_id_may_include_a_long_realm_path(self):
        realm = 'a' * 63
        group = f'{realm}.oauth_providers.wework'
        field = ManagedField(f'realms.{realm}.oauth_providers.wework.corp_id', 'Corp ID')
        request = RequestFactory().get(reverse('console_settings'), {'mode': 'form', 'group': group})
        request.resolver_match = resolve(request.path)
        form = self._selection(self.browser.get('/help'), 'en')
        with patch('utils.config.managed.managed_fields', return_value=[field]):
            result = self.browser.post(self.endpoint, {**form, 'group': group, 'next': page_destination(request)})
        self.assertEqual(result.status_code, 303)
        self.assertURLEqual(result['Location'], request.get_full_path())

    @override_settings(SSPP_FILE_CONFIG=True)
    def test_group_override_remains_bound_to_the_signed_form_and_installed_modules(self):
        form = self._selection(self.browser.get('/help'), 'en')
        base = reverse('console_settings')
        for path, group in (
            ('/help', 'password-policy'), (base + '?mode=yaml', 'password-policy'),
            (base + '?mode=form', 'unknown'), (base + '?mode=form', 'a' * 101),
            (base + '?mode=form', 'https://external.example.invalid'),
            (base + '?mode=form', ['appearance', 'password-policy']),
        ):
            with self.subTest(path=path, group=group):
                request = RequestFactory().get(path)
                request.resolver_match = resolve(request.path)
                response = self.browser.post(self.endpoint, {**form, 'group': group, 'next': page_destination(request)})
                self.assertEqual(response.status_code, 400)
                self.assertNotIn(settings.LANGUAGE_COOKIE_NAME, response.cookies)
                self.assertNotIn('Location', response.headers)

    def test_return_destination_cannot_be_supplied_by_client(self):
        form = self._selection(self.browser.get('/help'), 'en')
        external = 'https://external.example.invalid/'
        for destination in (external, signing.dumps(external, salt=DESTINATION_SALT)):
            with self.subTest(destination=destination):
                response = self.browser.post(self.endpoint, {**form, 'next': destination})
                self.assertEqual(response.status_code, 400)
                self.assertNotIn('Location', response.headers)

    def test_callback_and_post_pages_do_not_offer_a_language_return(self):
        factory = RequestFactory()
        for request in (
            factory.get('/resetPassword', {'code': 'pending-code', 'state': 'pending-state'}),
            factory.get('/help', {'token': 'sensitive-token'}),
            factory.post('/verify', {'response': 'one-time-proof'}),
        ):
            with self.subTest(path=request.path, method=request.method):
                request.resolver_match = resolve(request.path)
                self.assertEqual(page_destination(request), '')
