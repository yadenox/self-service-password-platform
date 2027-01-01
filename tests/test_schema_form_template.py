from django.template.loader import render_to_string
from django.templatetags.static import static
from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse
from django.utils.translation import override


class SchemaFormTemplateTests(SimpleTestCase):
    def setUp(self):
        self.settings_url = reverse('console_settings')
        self.request = RequestFactory().get(self.settings_url, {'mode': 'form'})

    def form_page(self, **context):
        return render_to_string('control/schema_form.html', context, request=self.request)

    def test_form_bootstraps_only_the_authorized_document_endpoint(self):
        html = self.form_page(text='raw-yaml-canary', document={'secret': 'document-value-canary'}, revision='revision-id')
        self.assertIn(f'data-document-url="{self.settings_url}?mode=form&amp;document=1"', html)
        self.assertIn(f'data-action-url="{self.settings_url}?mode=form"', html)
        self.assertIn('data-revision="revision-id"', html)
        self.assertRegex(html, r'data-csrf="[A-Za-z0-9]{64}"')
        self.assertIn(f'defer src="{static("vendor/schema-editor/schema-editor.js")}?v=5"', html)
        self.assertIn(f'href="{static("css/schema-form.css")}?v=3"', html)
        self.assertIn(f'href="{static("css/schema-widgets.css")}?v=2"', html)
        self.assertIn('class="console console-config-view"', html)
        self.assertIn('data-form-preview disabled', html)
        self.assertNotIn('raw-yaml-canary', html)
        self.assertNotIn('document-value-canary', html)
        self.assertNotIn('name="yaml_text"', html)

    def test_read_only_form_omits_the_yaml_link_and_hides_the_write_toolbar(self):
        html = self.form_page(read_only=True)
        self.assertIn('data-read-only="true"', html)
        self.assertIn('class="schema-form-actions" hidden', html)
        self.assertNotIn('mode=yaml', html)

    def test_english_form_and_yaml_editor_links_have_explicit_modes(self):
        with override('en'):
            form = self.form_page()
            yaml = render_to_string('control/file_config.html', {}, request=self.request)
        self.assertIn('placeholder="Search names or keys"', form)
        self.assertIn('data-locale="en"', form)
        self.assertIn('Sensitive plaintext is masked.', form)
        self.assertIn('Single references show only the variable name.', form)
        self.assertIn('Leave credentials blank to keep them for the same target.', form)
        self.assertIn(f'href="{self.settings_url}?mode=yaml">YAML</a>', form)
        self.assertIn(f'href="{self.settings_url}?mode=form">Form</a>', yaml)
        self.assertIn(f'href="{self.settings_url}?mode=yaml" aria-current="page"', yaml)
        self.assertIn(f'href="{static("css/schema-form.css")}?v=2"', yaml)

    def test_module_sidebar_controls_and_workspace_are_available(self):
        html = self.form_page()
        self.assertIn('data-form-menu-toggle', html)
        self.assertIn('aria-controls="schema-form-sidebar"', html)
        self.assertIn('data-form-scope', html)
        self.assertIn('data-form-changed-only', html)
        self.assertIn('class="schema-form-scroll" data-form-scroll', html)
        self.assertIn('class="schema-form-drawer" data-form-drawer', html)
        self.assertIn('data-form-discard-module', html)
        self.assertIn('data-form-discard hidden', html)
