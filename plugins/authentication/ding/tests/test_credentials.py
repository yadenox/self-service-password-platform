from django.test import SimpleTestCase

from utils.config.config_manager import ConfigManager
from utils.config.managed_identity import identity_fields
from utils.config.schema_catalog import validate_field


class DingTalkCredentialsTests(SimpleTestCase):
    def test_deployed_numeric_agent_id_remains_editable_and_bound_to_its_credential(self):
        manager = ConfigManager()
        section = 'oauth_providers.ding'
        manager._config = {'oauth_providers': {'ding': {'app_id': 1001}}}
        fields = {field.path: field for field in identity_fields(manager)}
        agent_id = fields[f'{section}.app_id']
        self.assertTrue(validate_field(agent_id, 2001))
        self.assertFalse(validate_field(agent_id, '2001'))
        self.assertEqual(fields[f'{section}.app_secret'].credential_targets, tuple(
            f'{section}.{key}' for key in ('corp_id', 'app_key', 'app_id')
        ))
