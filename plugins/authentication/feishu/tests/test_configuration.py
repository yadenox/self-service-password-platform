from django.test import SimpleTestCase

from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.oauth import OAuthFactory


class FeishuConfigurationTests(SimpleTestCase):
    def test_tenant_validation_applies_before_office_linking_is_enabled(self):
        manager = ConfigManager()
        settings = {'tenant_key': 'trusted-tenant'}
        manager._config = {'oauth_providers': {'feishu': settings}}
        login = OAuthFactory.login_for('feishu')
        self.assertNotIn('feishu', manager.enabled_providers())
        login.validate_realm_config(manager)

        settings['tenant_key'] = 'invalid tenant'
        with self.assertRaises(ConfigurationError) as caught:
            login.validate_realm_config(manager)
        self.assertEqual(caught.exception.field, 'oauth_providers.feishu.tenant_key')
