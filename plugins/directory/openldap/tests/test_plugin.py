from pathlib import Path
from unittest import TestCase

import yaml

from plugins.directory.openldap.provider import OpenLDAPAdapter
from utils.config.config_manager import ConfigManager
from utils.config.django_runtime import _ldap_settings
from utils.ldap.factory import LDAPFactory


class OpenLDAPPluginTests(TestCase):
    def test_example_keeps_lockout_support_independent_of_ad(self):
        example = Path(__file__).resolve().parents[1] / 'config.yaml.example'
        config = ConfigManager()
        config._config = yaml.safe_load(example.read_text(encoding='utf-8'))
        self.assertIs(LDAPFactory.adapter_type('openldap'), OpenLDAPAdapter)
        self.assertEqual(_ldap_settings(config, production=True), 'strict')
        self.assertTrue(LDAPFactory.supports('unlock', config))
        config._config['ldap']['openldap']['account_status']['lock_detection'].clear()
        self.assertFalse(LDAPFactory.supports('unlock', config))
