import re
from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve, reverse


@override_settings(CONTROL_ENABLED=True)
class ConsoleNavigationTests(SimpleTestCase):
    def page(self, view, *, roles=(), realms=(), authenticated=True, **settings):
        path = reverse(view)
        request = RequestFactory().get(path)
        request.resolver_match = resolve(path)
        request.user = SimpleNamespace(is_authenticated=True, get_username=lambda: 'console-user') if authenticated else AnonymousUser()
        request.console_roles = roles
        request.console_realms = realms
        request.console_realm = realms[0][0] if realms else None
        for key, value in settings.items():
            setattr(request, f'console_{key}', value)
        return render_to_string('control/base.html', request=request)

    def test_navigation_is_in_the_topbar_and_scoped_to_the_current_role(self):
        page = self.page('console_audit', roles=('auditor',), realms=(('default', 'Default'),))
        topbar = re.search(r'<header class="topbar">.*?</header>', page, re.S)[0]
        self.assertIn('id="console-navigation"', topbar)
        self.assertIn('aria-controls="console-navigation" aria-expanded="false"', topbar)
        self.assertIn('data-ui-dropdown data-active', topbar)
        self.assertIn(f'href="{reverse("console_audit")}" aria-current="page"', topbar)
        for view in ('console_approvals', 'console_lockouts', 'console_roles', 'console_diagnostics'):
            self.assertNotIn(f'href="{reverse(view)}"', topbar)
        self.assertNotIn('console-nav-platform', topbar)
        self.assertNotIn('console-sidebar', page)
        self.assertNotIn('console-realm-options', topbar)

    def test_multiple_realms_offer_only_authorized_post_options(self):
        page = self.page('console_settings', roles=('operator',), realms=(('hq', 'HQ'), ('east', 'East')),
                         is_system=True, can_view_integrations=True, file_config=True, managed_config=True)
        self.assertIn(f'href="{reverse("console_settings")}?mode=form" aria-current="page"', page)
        self.assertIn('aria-controls="console-nav-platform"', page)
        form = re.search(r'<form[^>]*class="realm-form".*?</form>', page, re.S)[0]
        self.assertIn(f'method="post" action="{reverse("console_realm")}"', form)
        self.assertIn('name="csrfmiddlewaretoken"', form)
        self.assertIn('aria-current="true">HQ', form)
        self.assertIn('type="submit" name="realm" value="east"', form)
        self.assertNotIn('name="realm" value="hq"', form)

    def test_single_named_realm_identifies_scope_without_adding_a_switch(self):
        page = self.page('console_home', roles=('approver',), realms=(('hq', 'HQ'),))
        self.assertIn('class="console-realm-static" title="HQ"', page)
        self.assertNotIn(f'action="{reverse("console_realm")}"', page)

    def test_anonymous_navigation_never_renders_console_actions(self):
        page = self.page('console_login', authenticated=False)
        self.assertNotIn('id="console-navigation"', page)
        self.assertNotIn('data-console-menu-toggle', page)
        self.assertNotIn('id="console-profile-actions"', page)
