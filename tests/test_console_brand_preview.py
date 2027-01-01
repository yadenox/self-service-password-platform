import json
from copy import deepcopy
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.control.config_models import ManagedConfigDraft
from apps.control.permissions import bootstrap_roles, grant_role
from utils.config import get_config
from utils.config.config_manager import ConfigManager


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
class ConsoleBrandPreviewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.data = deepcopy(get_config().to_dict())
        self.data['branding'] = {'name': '站点服务', 'title_mode': 'service', 'organization': '站点组织'}
        self.data['ldap']['domain'] = 'directory-hidden.example.test'
        self.data['ldap']['login_password'] = 'directory-credential-never-in-preview'
        self.baseline = ConfigManager()
        self.baseline._config = self.data
        self.enterContext(patch('utils.config.managed_runtime.get_yaml_baseline', return_value=self.baseline))
        self.enterContext(patch.object(get_config(), '_config', self.data))
        self.entry = reverse('console_branding')
        self.settings = reverse('console_settings')

    def sign_in(self, role='system'):
        bootstrap_roles()
        user = get_user_model().objects.create_user('private-console-user', password='local-test-console-password')
        grant_role(user, role, None if role == 'system' else 'default')
        login = reverse('console_login')
        self.client.get(login)
        result = self.client.post(login, {
            'username': user.username, 'password': 'local-test-console-password',
            'csrfmiddlewaretoken': self.client.cookies['csrftoken'].value,
        })
        self.assertRedirects(result, reverse('console_home'))

    def test_brand_entry_uses_system_permission_and_managed_config_switch(self):
        self.assertRedirects(self.client.get(self.entry), reverse('console_login'))
        self.sign_in('auditor')
        self.assertEqual(self.client.get(self.entry).status_code, 403)
        self.assertNotContains(self.client.get(reverse('console_home')), self.entry)

    def test_opening_brand_editor_exposes_only_presentation_fields(self):
        self.sign_in()
        home = self.client.get(reverse('console_home'))
        self.assertContains(home, self.entry)
        response = self.client.get(self.entry, follow=True)
        self.assertEqual(response.redirect_chain, [(f'{self.settings}?group=appearance&mode=form', 302)])
        for label in ('服务名称与组织', '标识与主题', '账号展示', '办公应用内设置', '帮助与页脚', '实时预览', '登录前', '登录后'):
            self.assertContains(response, label)
        self.assertContains(response, 'src="/static/js/brand-preview.js?v=1"')
        self.assertContains(response, 'id="brand-preview-data" type="application/json"')
        preview = response.context['brand_editor']['preview']
        legacy = self.client.get(self.settings, {'group': '站点与品牌', 'mode': 'form'})
        self.assertEqual(legacy.status_code, 200)
        self.assertEqual(legacy.context['group'], 'appearance')
        self.assertEqual(legacy.context['brand_editor']['preview'], preview)
        self.assertEqual(preview['current']['name'], '站点服务')
        self.assertTrue(preview['current']['account.display_name'])
        self.assertFalse(preview['current']['office_client.show_switch_account'])
        data = json.dumps(preview)
        for private in ('directory-hidden', 'directory-credential', 'private-console-user'):
            self.assertNotIn(private, data)
        self.assertFalse(ManagedConfigDraft.objects.exists())
        with override_settings(SSPP_MANAGED_CONFIG=False):
            self.assertEqual(self.client.get(self.entry).status_code, 404)
            self.assertNotContains(self.client.get(reverse('console_home')), self.entry)

    def test_directory_brand_preview_separates_site_and_directory_values(self):
        self.data['realms'] = {
            'east': {'label': '东区', 'ldap': deepcopy(self.data['ldap']),
                     'branding': {'name': '东区服务', 'title_mode': 'domain'}},
            'west': {'label': '西区', 'ldap': deepcopy(self.data['ldap'])},
        }
        self.sign_in()
        response = self.client.get(self.settings, {'group': '目录域 east · 品牌', 'mode': 'form'})
        self.assertEqual(response.status_code, 200)
        preview = response.context['brand_editor']['preview']
        self.assertEqual(preview['prefix'], 'realms.east.branding')
        self.assertTrue(preview['multipleRealms'])
        self.assertEqual(preview['site']['name'], '站点服务')
        self.assertEqual(preview['current']['name'], '东区服务')
        self.assertEqual(preview['current']['title_mode'], 'domain')
        self.assertFalse(preview['ownsOrganization'])
        self.assertEqual(preview['current']['organization'], '站点组织')
        self.assertNotIn('directory-hidden', json.dumps(preview))

    def test_preview_json_escapes_brand_values(self):
        label = '</script><script src="/unexpected.js">'
        self.data['branding']['name'] = label
        self.sign_in()
        response = self.client.get(self.settings, {'group': '站点与品牌', 'mode': 'form'})
        self.assertEqual(response.context['brand_editor']['preview']['current']['name'], label)
        self.assertNotContains(response, label)
        self.assertContains(response, r'\u003C/script\u003E')
        non_brand = self.client.get(self.settings, {'group': '密码策略'})
        self.assertNotContains(non_brand, 'brand-preview-data')
