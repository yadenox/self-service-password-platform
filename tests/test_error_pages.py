from copy import deepcopy
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import PermissionDenied, SuspiciousOperation
from django.http import Http404, HttpResponse
from django.template import TemplateDoesNotExist
from django.test import Client, SimpleTestCase, override_settings
from django.urls import get_resolver, path, reverse

from config import urls as application_urls


_PATH_MARKER = 'private-path-fixture'
_QUERY_MARKER = 'private-query-fixture'
_POST_MARKER = 'private-post-fixture'
_EXCEPTION_MARKER = 'private-exception-fixture'
_ORIGIN_MARKER = 'private-origin.invalid'


def _fail(request, status):
    exception = {400: SuspiciousOperation, 403: PermissionDenied, 404: Http404, 500: RuntimeError}[status]
    raise exception(_EXCEPTION_MARKER)


def _accept_post(request):
    return HttpResponse('accepted', status=201)


def forbidden_context_processor(request):
    raise AssertionError('Error pages must not run ordinary application context processors.')


urlpatterns = [
    *(path(f'{prefix}error-check/<int:status>/{_PATH_MARKER}/', _fail)
      for prefix in ('', 'console/', 'api/')),
    path('console/error-check/valid-post/', _accept_post),
    *application_urls.urlpatterns,
]
handler400 = application_urls.handler400
handler403 = application_urls.handler403
handler404 = application_urls.handler404
handler500 = application_urls.handler500


@override_settings(DEBUG=False, ROOT_URLCONF=__name__)
class ErrorPageTests(SimpleTestCase):
    def setUp(self):
        self.client = Client(raise_request_exception=False)

    def assert_safe_body(self, response):
        for marker in (_PATH_MARKER, _QUERY_MARKER, _POST_MARKER, _EXCEPTION_MARKER, _ORIGIN_MARKER,
                       'DEBUG = True', 'Traceback', 'CSRF cookie not set', 'Origin checking failed'):
            self.assertNotContains(response, marker, status_code=response.status_code)

    def assert_error_page(self, response, status, return_route):
        self.assertEqual(response.status_code, status)
        self.assertTrue(response.headers['Content-Type'].startswith('text/html'))
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertTemplateUsed(response, 'error.html')
        self.assertContains(response, f'href="{reverse(return_route)}"', status_code=status)
        self.assert_safe_body(response)

    def test_exception_handlers_use_the_right_status_and_entry(self):
        templates = deepcopy(settings.TEMPLATES)
        templates[0]['OPTIONS']['context_processors'].append(f'{__name__}.forbidden_context_processor')
        with override_settings(TEMPLATES=templates):
            for status in (400, 403, 404, 500):
                self.assertEqual(get_resolver().resolve_error_handler(status),
                                 get_resolver('config.urls').resolve_error_handler(status))
                for prefix, return_route in (('', 'index'), ('console/', 'console_login')):
                    with self.subTest(status=status, prefix=prefix):
                        response = self.client.post(f'/{prefix}error-check/{status}/{_PATH_MARKER}/?q={_QUERY_MARKER}',
                                                    {'password': _POST_MARKER})
                        self.assert_error_page(response, status, return_route)

    @override_settings(ROOT_URLCONF='config.urls')
    def test_unmatched_production_routes_get_the_correct_entry(self):
        for prefix, return_route in (('', 'index'), ('console/', 'console_login'), ('console-other/', 'index')):
            with self.subTest(prefix=prefix):
                response = self.client.get(f'/{prefix}{_PATH_MARKER}/?next={_QUERY_MARKER}')
                self.assert_error_page(response, 404, return_route)

    def test_template_failure_still_returns_a_safe_500_page(self):
        with patch('config.error_views.render_to_string', side_effect=TemplateDoesNotExist(_EXCEPTION_MARKER)):
            response = self.client.get(f'/console/error-check/500/{_PATH_MARKER}/?q={_QUERY_MARKER}')
        self.assertEqual(response.status_code, 500)
        self.assertContains(response, f'href="{reverse("console_login")}"', status_code=500)
        self.assert_safe_body(response)

    @override_settings(ROOT_URLCONF='config.urls')
    def test_configuration_lookup_failure_does_not_block_error_rendering(self):
        with patch('config.error_views.get_config', side_effect=RuntimeError(_EXCEPTION_MARKER)):
            response = self.client.get(f'/{_PATH_MARKER}/?q={_QUERY_MARKER}')
        self.assert_error_page(response, 404, 'index')

    @override_settings(DEBUG=True)
    def test_console_login_csrf_uses_the_custom_page_even_in_debug_mode(self):
        browser = Client(enforce_csrf_checks=True)
        for language, title, message, return_label in (
            ('zh-hans', '请求验证未通过', '请重新打开页面后再试。', '返回控制台登录'),
            ('en', 'Could not complete the request', 'Reopen the page and try again.', 'Back to console sign-in'),
        ):
            with self.subTest(language=language):
                browser.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = browser.post(f'{reverse("console_login")}?next={_QUERY_MARKER}',
                                        {'username': 'example-user', 'password': _POST_MARKER})
                self.assert_error_page(response, 403, 'console_login')
                self.assertContains(response, f'lang="{language}"', status_code=403)
                self.assertContains(response, f'<h1>{title}</h1>', status_code=403, html=True)
                self.assertContains(response, message, status_code=403)
                self.assertContains(response, return_label, status_code=403)
                self.assertNotContains(response, 'CSRF verification failed', status_code=403)

    def test_matching_csrf_token_still_requires_a_valid_origin(self):
        browser = Client(enforce_csrf_checks=True)
        token = 'a' * 32
        browser.cookies[settings.CSRF_COOKIE_NAME] = token
        route = '/console/error-check/valid-post/'
        refused = browser.post(route, {'csrfmiddlewaretoken': token}, HTTP_ORIGIN=f'https://{_ORIGIN_MARKER}')
        self.assert_error_page(refused, 403, 'console_login')
        accepted = browser.post(route, {'csrfmiddlewaretoken': token}, HTTP_ORIGIN='http://testserver')
        self.assertEqual(accepted.status_code, 201)

    def test_api_failures_keep_the_employee_json_contract(self):
        for status, code in ((400, 'BAD_REQUEST'), (403, 'FORBIDDEN'), (404, 'NOT_FOUND'), (500, 'INTERNAL_ERROR')):
            with self.subTest(status=status):
                response = self.client.get(f'/api/error-check/{status}/{_PATH_MARKER}/?q={_QUERY_MARKER}',
                                           HTTP_ACCEPT='text/html')
                self.assertEqual(response.status_code, status)
                content = response.json()
                self.assertEqual(set(content), {'success', 'error_code', 'data', 'message'})
                self.assertFalse(content['success'])
                self.assertEqual(content['error_code'], code)
                self.assertEqual(content['data'], {})
                self.assertTrue(content['message'])
                self.assert_safe_body(response)

    def test_console_error_negotiation_prefers_html_unless_json_is_requested(self):
        route = f'/console/error-check/403/{_PATH_MARKER}/'
        for accept in ('*/*', 'text/html;q=1, application/json;q=0.2', 'application/json;q=0'):
            with self.subTest(accept=accept):
                self.assert_error_page(self.client.get(route, HTTP_ACCEPT=accept), 403, 'console_login')
        for accept in ('application/json', 'application/json;q=1, text/html;q=0.2'):
            with self.subTest(accept=accept):
                response = self.client.get(route, HTTP_ACCEPT=accept)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()['code'], 'forbidden')
                self.assertTrue(response.json()['error'])
                self.assert_safe_body(response)

    def test_json_csrf_preserves_the_console_and_employee_contracts(self):
        browser = Client(enforce_csrf_checks=True)
        console = browser.post(reverse('console_login'), {'password': _POST_MARKER}, content_type='application/json')
        self.assertEqual(console.status_code, 403)
        self.assertEqual(set(console.json()), {'code', 'error'})
        self.assertEqual(console.json()['code'], 'reauth_required')
        self.assert_safe_body(console)

        employee = browser.post(reverse('send_sms_code'), {'password': _POST_MARKER}, HTTP_ACCEPT='*/*')
        self.assertEqual(employee.status_code, 403)
        body = employee.json()
        self.assertFalse(body['success'])
        self.assertEqual(body['error_code'], 'CSRF_FAILED')
        self.assert_safe_body(employee)

    @override_settings(ROOT_URLCONF='config.urls')
    def test_employee_login_csrf_points_back_to_the_employee_front_page(self):
        browser = Client(enforce_csrf_checks=True)
        response = browser.post(f'{reverse("login")}?next={_QUERY_MARKER}', {'password': _POST_MARKER},
                                HTTP_ACCEPT='text/html')
        self.assert_error_page(response, 403, 'index')
