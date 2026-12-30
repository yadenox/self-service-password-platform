from types import SimpleNamespace

from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse


class ConsoleAccountMenuTests(SimpleTestCase):
    def render_menu(self, *, directory, display_name=''):
        request = RequestFactory().get(reverse('console_home'))
        request.user = SimpleNamespace(is_authenticated=True, get_username=lambda: 'internal-account')
        request.console_is_directory = directory
        request.console_display_name = display_name
        request.console_mfa_required = True
        return render_to_string('control/base.html', {'request': request}, request=request)

    def test_directory_menu_uses_verified_username_and_has_no_local_password_link(self):
        html = self.render_menu(directory=True, display_name='directory-user')
        self.assertIn('directory-user', html)
        self.assertNotIn('internal-account', html)
        self.assertNotIn(reverse('console_password_change'), html)
        self.assertIn(reverse('console_logout'), html)
        self.assertIn('data-ui-dropdown', html)

    def test_directory_menu_never_falls_back_to_the_internal_account(self):
        html = self.render_menu(directory=True)
        self.assertIn('目录账号', html)
        self.assertNotIn('internal-account', html)

    def test_local_menu_keeps_username_and_local_password_link(self):
        html = self.render_menu(directory=False)
        self.assertIn('internal-account', html)
        self.assertIn(reverse('console_password_change'), html)
