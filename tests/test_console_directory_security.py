import os
from copy import deepcopy
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.control.directory_security import ad_channel_binding_status
from apps.control.permissions import bootstrap_roles, grant_role
from utils.config import get_config
from utils.config.config_manager import ConfigManager


_PASSWORD = 'console-directory-security-test-password'


def _config(data):
    config = ConfigManager()
    config._config = data
    return config


class DirectorySecurityStatusTests(SimpleTestCase):
    def test_summary_follows_mode_authentication_and_verified_ldaps(self):
        cases = (
            ({}, True, 'auto', '将请求通道绑定'),
            ({}, False, 'auto', '客户端能力不足'),
            ({'ldap': {'host': 'ldap://test.invalid'}}, True, 'auto', '连接条件未满足'),
            ({'ldap': {'ad': {'tls': {'validate_hostname': False}}}}, True, 'auto', '连接条件未满足'),
            ({'ldap': {'ad': {'channel_binding': 'disabled'}}}, True, 'disabled', '已禁用'),
            ({'ldap': {'ad': {'channel_binding': 'required'}}}, True, 'required', '将请求通道绑定'),
            ({'ldap': {'ad': {'channel_binding': 'required'}}}, False, 'required', '配置待核对'),
            ({'ldap': {'ad': {'authentication': 'simple'}}}, True, 'auto', '不适用'),
            ({'ldap': {'ad': {'authentication': 'simple', 'channel_binding': 'required'}}}, True, 'required', '配置待核对'),
        )
        for data, supported, mode, expected in cases:
            with self.subTest(data=data, supported=supported), patch(
                'utils.ldap.channel_binding.channel_binding_supported', return_value=supported,
            ):
                summary = ad_channel_binding_status(_config(data))
                self.assertEqual(summary['mode'], mode)
                self.assertIs(summary['supported'], supported)
                self.assertEqual(summary['status'], expected)

    def test_rejects_invalid_mode_without_returning_its_value_and_skips_openldap(self):
        with patch('utils.ldap.channel_binding.channel_binding_supported', return_value=True) as supported:
            self.assertIsNone(ad_channel_binding_status(_config({'ldap': {'type': 'openldap'}})))
            supported.assert_not_called()
            summary = ad_channel_binding_status(_config({'ldap': {'ad': {'channel_binding': 'never-render'}}}))
        self.assertIsNone(summary['mode'])
        self.assertEqual(summary['status'], '配置待核对')
        self.assertNotIn('never-render', str(summary))


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
class DirectorySecurityConsoleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.enterContext(patch.dict(os.environ, {'APP_ENV': 'dev'}))
        runtime = deepcopy(get_config().to_dict())
        self.east_config = deepcopy(runtime['ldap'])
        self.east_config.update(host='hidden-directory.example.test', login_password='hidden-directory-secret')
        self.east_config['ad'].update(authentication='ntlm', channel_binding='required')
        self.east_config['ad']['tls'].update(validate='required', validate_hostname=True)
        runtime['realms'] = {
            'east': {'label': '东区目录', 'providers': [], 'ldap': self.east_config},
            'west': {'label': '西区目录', 'providers': [], 'ldap': {'type': 'openldap'}},
        }
        baseline_data = deepcopy(runtime)
        baseline_data['realms']['east']['ldap']['ad']['channel_binding'] = 'disabled'
        self.baseline = _config(baseline_data)
        self.enterContext(patch.object(get_config(), '_config', runtime))
        self.enterContext(patch('utils.config.managed_runtime.get_yaml_baseline', return_value=self.baseline))
        self.enterContext(patch('utils.ldap.channel_binding.channel_binding_supported', return_value=True))
        bootstrap_roles()
        self.probe = self.enterContext(patch('utils.ldap.factory.LDAPFactory.create_adapter'))
        self.diagnostics = reverse('console_diagnostics')
        self.settings = reverse('console_settings')

    def sign_in(self, *roles):
        user = get_user_model().objects.create_user('console-directory-user', password=_PASSWORD)
        for role, realm in roles:
            grant_role(user, role, realm)
        url = reverse('console_login')
        self.client.get(url)
        signed_in = self.client.post(url, {
            'username': user.username, 'password': _PASSWORD,
            'csrfmiddlewaretoken': self.client.cookies['csrftoken'].value,
        })
        self.assertRedirects(signed_in, reverse('console_home'))

    def test_operator_diagnostics_uses_permission_and_active_realm(self):
        self.assertRedirects(self.client.get(self.diagnostics), reverse('console_login'))
        self.sign_in(('operator', 'east'), ('auditor', 'west'))
        page = self.client.get(self.diagnostics, {'realm': 'west'})
        self.assertEqual(page.context['directory_channel_binding']['mode'], 'required')
        self.assertContains(page, '东区目录')
        self.assertContains(page, '域控制器是否强制通道绑定，须在域控核对')
        self.assertNotContains(page, 'hidden-directory')
        self.assertEqual(self.client.get(self.settings, {'group': '目录域 east · 连接设置'}).status_code, 403)
        self.client.post(reverse('console_realm'), {'realm': 'west'})
        self.assertEqual(self.client.get(self.diagnostics).status_code, 403)
        self.probe.assert_not_called()

    def test_settings_edit_channel_binding_in_yaml_and_show_separate_running_mode(self):
        self.sign_in(('system', None))
        group = '目录域 east · 连接设置'
        page = self.client.get(self.settings, {'group': group})
        self.assertEqual(page.context['directory_channel_binding']['mode'], 'required')
        self.assertIn('channel_binding: disabled', page.context['yaml_text'])
        self.assertNotIn('# channel_binding:', page.context['yaml_text'])
        self.assertNotContains(page, 'name="config-realms.east.ldap.ad.channel_binding"')
        forged_edit = self.client.post(self.settings, {
            'action': 'save', 'group': group, 'expected_version': 0, 'draft_revision': '',
            'config-realms.east.ldap.ad.channel_binding': 'invalid',
        })
        self.assertEqual(forged_edit.status_code, 400)
        self.assertEqual(forged_edit.context['directory_channel_binding']['mode'], 'required')

        other = self.client.get(self.settings, {'group': '目录域 west · 连接设置'})
        self.assertIsNone(other.context['directory_channel_binding'])
        self.assertNotContains(other, 'directory-channel-binding-heading')
        self.probe.assert_not_called()
