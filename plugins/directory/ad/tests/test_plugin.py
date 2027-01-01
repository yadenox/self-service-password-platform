from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import yaml

from plugins.directory.ad.provider import ADAdapter
from utils.config.config_manager import ConfigManager
from utils.config.django_runtime import _ldap_settings
from utils.ldap.factory import LDAPFactory
from utils.ldap.password_diagnostics import PasswordDiagnostics


class ActiveDirectoryPluginTests(TestCase):
    def test_example_and_default_channel_binding_pass_local_validation(self):
        example = Path(__file__).resolve().parents[1] / 'config.yaml.example'
        config = ConfigManager()
        config._config = yaml.safe_load(example.read_text(encoding='utf-8'))
        self.assertIs(LDAPFactory.adapter_type('ad'), ADAdapter)
        with patch('utils.ldap.channel_binding.channel_binding_supported', return_value=False):
            self.assertEqual(_ldap_settings(config, production=True), 'strict')
            config._config['ldap']['ad'] = None
            self.assertEqual(_ldap_settings(config, production=True), 'strict')

    def test_password_diagnostics_can_call_the_shared_implementation(self):
        adapter = ADAdapter.__new__(ADAdapter)
        policy = {'minPwdLength': 15}
        attributes = {'pwdLastSet': 0}
        with (
            patch.object(adapter, 'get_domain_password_policy', return_value=policy),
            patch.object(adapter, 'get_user_password_attrs', return_value=attributes),
            patch.object(PasswordDiagnostics, 'diagnose_52d_error', return_value=('Policy', 'Details')) as diagnose,
            patch.object(PasswordDiagnostics, 'format_diagnosis_result', return_value='Policy explanation'),
        ):
            self.assertEqual(adapter.diagnose_password_error('employee', 'example'), 'Policy explanation')
        diagnose.assert_called_once_with(attributes, policy, 'example')
