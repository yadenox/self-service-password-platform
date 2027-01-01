from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.control.file_config import FileError
from apps.control.permissions import bootstrap_roles, grant_role
from utils import plugins
from utils.config.config_manager import ConfigManager


@override_settings(CONTROL_ENABLED=True, CONSOLE_MFA_REQUIRED=False, SSPP_MANAGED_CONFIG=False,
                   SSPP_FILE_CONFIG=True, PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ConsolePluginTests(TestCase):
    password = 'synthetic-console-password'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        bootstrap_roles()
        self.url = reverse('console_plugins')

    def sign_in(self, role):
        user = get_user_model().objects.create_user(role, password=self.password)
        grant_role(user, role, 'default' if role != 'system' else None)
        response = self.client.post(reverse('console_login'), {'username': role, 'password': self.password})
        self.assertRedirects(response, reverse('console_home'))

    def test_inventory_is_system_only_and_does_not_accept_writes(self):
        with patch('apps.control.plugin_views._inventory') as inventory:
            response = self.client.get(self.url)
            self.assertRedirects(response, reverse('console_login'))
            self.sign_in('operator')
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertNotContains(self.client.get(reverse('console_integrations')), self.url)
            self.client = Client()
            self.sign_in('system')
            token = self.client.cookies['csrftoken'].value
            self.assertEqual(self.client.post(self.url, {
                'action': 'install',
                'csrfmiddlewaretoken': token,
            }).status_code, 405)
            inventory.assert_not_called()

    def test_inventory_only_renders_safe_metadata_and_links_to_existing_form(self):
        self.sign_in('system')
        twilio = SimpleNamespace(id='twilio', path='/private/plugin/path', manifest={
            'version': '1.4.3', 'private': 'manifest-canary', 'capabilities': ['verification'],
        })
        invalid_schema = SimpleNamespace(id='broken-schema', manifest={'version': '1.0.0'})
        providers = {'sms': (twilio, invalid_schema)}
        issues = {'directory': {'bad-directory': 'unrecognized-reason-canary'}}
        runtime = {'sms': ({'twilio', 'broken-schema'}, {'offline-provider': 'exception-canary-secret'})}
        config = ConfigManager()
        config._config = {'sms': {'provider': 'twilio'}}
        fields = {'sms.twilio.account_sid': ('sms.twilio', ()),
                  'sms.broken-schema.token': ('sms.broken-schema', ()),
                  'sms.provider': ('sms', [('twilio', 'Twilio'), ('broken-schema', 'Broken')])}
        with (patch.object(plugins, 'discover', side_effect=lambda kind: providers.get(kind, ())),
              patch.object(plugins, 'issues', side_effect=lambda kind: issues.get(kind, {})),
              patch('apps.control.plugin_views.get_config', return_value=config),
              patch('apps.control.plugin_views._configuration_modules', return_value=fields),
              patch('apps.control.plugin_views.rejected_plugin_schemas', return_value=('sms/broken-schema',)),
              patch('apps.control.plugin_views._runtime_status',
                    side_effect=lambda kind, _: runtime.get(kind, (set(), {})))):
            page = self.client.get(self.url, headers={'accept-language': 'en'})
        self.assertContains(page, 'Plugin management')
        self.assertContains(page, 'Before uninstalling')
        self.assertContains(page, 'twilio')
        self.assertContains(page, '1.4.3')
        self.assertContains(page, '<code>verification</code>', html=True)
        self.assertContains(page, 'offline-provider')
        self.assertContains(page, 'bad-directory')
        self.assertContains(page, f'href="{reverse("console_settings")}?mode=form"')
        self.assertContains(page, f'href="{reverse("console_settings")}?mode=form&amp;group=sms"')
        self.assertContains(page, f'href="{reverse("console_settings")}?mode=form&amp;group=sms.twilio"')
        self.assertContains(page, 'Plugin fields')
        self.assertContains(page, 'Selection settings')
        self.assertContains(page, f'href="{self.url}" aria-current="page"')
        self.assertNotContains(page, 'canary')
        self.assertNotContains(page, '/private/plugin/path')
        self.assertIn('no-store', page['Cache-Control'])
        rows = {row['id']: row for row in page.context['page']}
        self.assertEqual({name: row['state'] for name, row in rows.items()}, {
            'twilio': 'loaded', 'broken-schema': 'loaded', 'offline-provider': 'rejected', 'bad-directory': 'rejected',
        })
        self.assertTrue(rows['twilio']['referenced'])
        self.assertFalse(rows['broken-schema']['referenced'])
        self.assertTrue(rows['broken-schema']['schema_rejected'])
        self.assertEqual(rows['broken-schema']['settings_url'], '')
        self.assertTrue(rows['broken-schema']['selection_url'].endswith('group=sms'))
        self.assertEqual(self.client.get(rows['twilio']['settings_url']).status_code, 403)

    def test_missing_manifest_uses_localized_diagnosis_from_discovery(self):
        self.sign_in('system')
        with TemporaryDirectory() as temporary, patch.object(plugins, 'ROOT', Path(temporary)):
            (Path(temporary) / 'sms' / 'missing').mkdir(parents=True)
            page = self.client.get(self.url, headers={'accept-language': 'zh-hans'})
        self.assertContains(page, '插件管理')
        self.assertContains(page, '缺少 manifest.json。')
        self.assertContains(page, 'missing')
        self.assertNotContains(page, temporary)

    def test_running_realm_references_target_the_matching_configuration_group(self):
        self.sign_in('system')
        realm = 'z' * 63
        name = 'notification-example-plugin-1234'
        config = ConfigManager()
        config._config = {'realms': {
            'unused': {'providers': [], 'ldap': {'type': 'ad'}},
            realm: {'providers': ['oauth-example'], 'ldap': {'type': 'directory-example'},
                    'notifications': {'approvals': {'channels': [name]}}},
        }}
        ids = {'authentication': 'oauth-example', 'directory': 'directory-example', 'notifications': name}
        manifests = {kind: (SimpleNamespace(id=identifier, manifest={'version': '1.0.0'}),)
                     for kind, identifier in ids.items()}
        provider_group = 'module-' + '1' * 24
        fields = {
            f'realms.{realm}.providers': (f'{realm}.auth', ()),
            f'realms.{realm}.oauth_providers.oauth-example.issuer': ('actual-oauth-group', ()),
            f'realms.{realm}.ldap.type': (f'{realm}.ldap', ()),
            f'realms.{realm}.notifications.office.{name}.recipient_attribute': (provider_group, ()),
            f'realms.{realm}.notifications.approvals.channels': (f'{realm}.approval-notices', ()),
        }
        with (patch.object(plugins, 'discover', side_effect=lambda kind: manifests.get(kind, ())),
              patch.object(plugins, 'issues', return_value={}),
              patch('apps.control.plugin_views.get_config', return_value=config),
              patch('apps.control.plugin_views._configuration_modules', return_value=fields),
              patch('apps.control.plugin_views.rejected_plugin_schemas', return_value=()),
              patch('apps.control.plugin_views._runtime_status', side_effect=lambda _, names: (names, {}))):
            response = self.client.get(self.url)
        form = reverse('console_settings') + '?mode=form&group='
        rows = {row['id']: row for row in response.context['page']}
        self.assertTrue(all(row['referenced'] for row in rows.values()))
        self.assertEqual(rows['oauth-example']['settings_url'], f'{form}actual-oauth-group')
        self.assertEqual(rows['oauth-example']['selection_url'], f'{form}{realm}.auth')
        self.assertEqual(rows['directory-example']['settings_url'], '')
        self.assertEqual(rows['directory-example']['selection_url'], f'{form}{realm}.ldap')
        self.assertEqual(rows[name]['settings_url'], f'{form}{provider_group}')
        self.assertEqual(rows[name]['selection_url'], f'{form}{realm}.approval-notices')

    def test_missing_references_skip_implicit_defaults_and_special_channels(self):
        self.sign_in('system')
        config = ConfigManager()
        config._config = {
            'auth': {'providers': ['missing-auth', 'invalid / canary-secret']},
            'sms': {'provider': 'mock'},
            'mfa': {'radius': {'enabled': True}},
            'notifications': {'expiry': {'channel_priority': ['email', 'sms', 'missing-channel']}},
        }
        with (patch.object(plugins, 'discover', return_value=()),
              patch.object(plugins, 'issues', return_value={}),
              patch('apps.control.plugin_views.get_config', return_value=config),
              patch('apps.control.plugin_views.rejected_plugin_schemas', return_value=()),
              patch('apps.control.plugin_views._runtime_status', return_value=(set(), {})),
              patch('apps.control.schema_editor._view_snapshot') as snapshot):
            page = self.client.get(self.url, headers={'accept-language': 'en'})
        snapshot.assert_not_called()
        rows = {row['id']: row for row in page.context['page']}
        self.assertEqual(set(rows), {'missing-auth', 'missing-channel'})
        for row in rows.values():
            self.assertEqual(row['state'], 'missing')
            self.assertTrue(row['referenced'])
            self.assertFalse(row['settings_url'])
            self.assertFalse(row['selection_url'])
        self.assertContains(page, '<span class="tag caution">Not installed</span>', count=2, html=True)
        self.assertNotContains(page, 'canary-secret')

    def test_inventory_paginates_and_uses_schema_labels_with_safe_fallbacks(self):
        self.sign_in('system')
        manifests = tuple(SimpleNamespace(id=f'example-{number:02}', manifest={'version': '1.0.0'})
                          for number in range(11))
        manifests = (*manifests, SimpleNamespace(id='directory-test', manifest={
            'version': '1.0.0', 'label': 'Directory metadata name',
        }))
        with (patch.object(plugins, 'discover', side_effect=lambda kind: manifests if kind == 'directory' else ()),
              patch.object(plugins, 'issues', return_value={}),
              patch('apps.control.plugin_views._runtime_status', return_value=({'ad', 'wework', 'mock'}, {})),
              patch('apps.control.plugin_views.schema_manifest', return_value={
                  'modules': [{'id': 'ldap.directory-test', 'labelKey': 'module.directory-test'}],
              }),
              patch('apps.control.plugin_views.schema_text', return_value='Localized directory name') as translate):
            first = self.client.get(self.url, headers={'accept-language': 'en'})
            second = self.client.get(self.url + first.context['page'].next_url, headers={'accept-language': 'en'})
        self.assertEqual(len(first.context['page']), first.context['page'].paginator.per_page)
        first_rows = {row['id']: row['name'] for row in first.context['page']}
        second_rows = {row['id']: row['name'] for row in second.context['page']}
        self.assertEqual(first_rows['directory-test'], 'Localized directory name')
        self.assertEqual(first_rows['example-00'], 'example-00')
        self.assertFalse(first_rows.keys() & second_rows.keys())
        self.assertEqual(set(first_rows) | set(second_rows), {plugin.id for plugin in manifests})
        self.assertContains(first, 'rel="next"')
        self.assertContains(second, 'rel="prev"')
        translate.assert_any_call('ldap.directory-test', 'module.directory-test')

    def test_search_and_exact_filters_apply_before_pagination_and_clear_together(self):
        self.sign_in('system')
        ids = [f'relay-{number:02}' for number in range(11)]
        ids.extend(('relay-z', 'relay-selected', 'relay-offline'))
        providers = tuple(SimpleNamespace(id=plugin_id, manifest={
            'version': '2.1.4' if plugin_id == 'relay-z' else '1.0.0',
        }) for plugin_id in ids)
        directory = SimpleNamespace(id='regional-relay', manifest={'version': '1.0.0'})
        config = ConfigManager()
        config._config = {'sms': {'provider': 'relay-selected'}}
        config_query = {'q': 'ReLaY', 'kind': 'sms', 'status': 'loaded', 'usage': 'unselected'}

        discoveries = {'sms': providers, 'directory': (directory,)}
        available = {'sms': set(ids) - {'relay-offline'}, 'directory': {directory.id}}
        with (patch.object(plugins, 'discover', side_effect=lambda kind: discoveries.get(kind, ())),
              patch.object(plugins, 'issues', return_value={}),
              patch('apps.control.plugin_views.get_config', return_value=config),
              patch('apps.control.plugin_views.rejected_plugin_schemas', return_value=()),
              patch('apps.control.plugin_views._runtime_status', side_effect=lambda kind, _: (available.get(kind, set()), {})),
              patch('apps.control.plugin_views.schema_manifest', return_value={'modules': [
                  {'id': 'sms.relay-z', 'labelKey': 'module.sms.relay-z'},
              ]}),
              patch('apps.control.plugin_views.schema_text', return_value='Snow Relay')):
            first = self.client.get(self.url, config_query, headers={'accept-language': 'en'})
            page = first.context['page']
            second = self.client.get(self.url + page.next_url, headers={'accept-language': 'en'})
            localized = self.client.get(self.url, {'q': 'sNoW SMS 2.1.4'}, headers={'accept-language': 'en'})
            no_matches = self.client.get(self.url, {**config_query, 'usage': 'not-applicable'})
            cleared = self.client.get(page.table_clear_url)

        self.assertEqual(page.paginator.count, len(ids) - 2)
        self.assertEqual({key: values[0] for key, values in parse_qs(urlsplit(page.next_url).query).items()
                          if key in config_query}, config_query)
        self.assertContains(first, 'rel="next"', count=2)
        self.assertContains(second, 'rel="prev"', count=2)
        self.assertNotContains(first, 'data-plugin-id="relay-z"')
        self.assertContains(second, 'data-plugin-id="relay-z"')
        self.assertContains(localized, 'data-plugin-id="relay-z"')
        self.assertEqual(localized.context['page'].paginator.count, 1)
        self.assertContains(no_matches, '没有符合条件的插件。')
        self.assertEqual(cleared.context['page'].paginator.count, len(ids) + 1)

    def test_unavailable_file_snapshot_keeps_inventory_without_stale_module_links(self):
        self.sign_in('system')
        plugin = SimpleNamespace(id='plugin-example', manifest={'version': '1.0.0'})
        config = ConfigManager()
        config._config = {'sms': {'provider': plugin.id}}
        with (override_settings(CONSOLE_MFA_REQUIRED=True),
              patch('apps.control.mfa.console_mfa_session_valid', return_value=True),
              patch('apps.control.mfa.recent_console_mfa', return_value=True),
              patch.object(plugins, 'discover', side_effect=lambda kind: (plugin,) if kind == 'sms' else ()),
              patch.object(plugins, 'issues', return_value={}),
              patch('apps.control.plugin_views.get_config', return_value=config),
              patch('apps.control.plugin_views.rejected_plugin_schemas', return_value=()),
              patch('apps.control.plugin_views._runtime_status', return_value=({plugin.id}, {})),
              patch('apps.control.schema_editor._view_snapshot', side_effect=FileError('unavailable'))):
            page = self.client.get(self.url, headers={'accept-language': 'en'})
        self.assertContains(page, plugin.id)
        self.assertContains(page, f'href="{reverse("console_settings")}?mode=form"')
        self.assertNotContains(page, 'group=')
