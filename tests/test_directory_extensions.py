from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
import yaml

from apps.password_manager.apps import validate_ldap_startup
from apps.setup.wizard import DirectoryForm
from tests.settings import data as offline_config
from tests.test_directory import Entry
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.realms import use_realm
from utils.ldap import adapters, directory_admin
from utils.ldap.adapter import LDAPAdapter
from utils.ldap.errors import LDAPErrorCode
from utils.ldap.factory import LDAPFactory


class FixtureDirectory(LDAPAdapter):
    label = 'Fixture Directory'
    capabilities = frozenset({'query', 'change', 'directory_roles'})
    stable_id_attr = 'entryUUID'
    group_object_classes = ('groupOfDepartments',)
    group_member_attributes = ('departmentMember',)
    group_name_attributes = ('departmentName',)
    groups_base_dn = 'ou=departments,dc=example,dc=invalid'
    group_id = '12838d57-12d6-4a4b-9399-dc08b25d8cae'
    validations = []
    changes = []
    group_searches = []

    def __init__(self, *, read_only=False, config=None):
        super().__init__(read_only=read_only)
        self.ldap_type = 'fixture'
        config = get_config() if config is None else config
        self.ldap_host = config.get('ldap.host')
        self.login_user = config.get('ldap.login_user')

    def connect(self):
        return True, ''

    def authenticate(self, username, password):
        return password == 'FixtureOldPassword#123', ''

    def resolve_identity(self, username, *, mail=None):
        return {'username': username, 'dn': 'uid=fixture,dc=example,dc=invalid',
                'stable_id': '34382706-cb82-4800-a909-35a05dbe1d75'}

    def resolve_active_identity(self, username):
        return self.resolve_identity(username)

    def _search_entries(self, base_dn, search_filter, attributes, **options):
        self.group_searches.append((base_dn, search_filter, attributes))
        return [Entry(f'cn=Sales,{self.groups_base_dn}', objectClass=['groupOfDepartments'],
                      entryUUID=[self.group_id], departmentName=['Sales'])]

    def get_service_account_groups(self):
        self.validations.append(self.ldap_host)
        return True, []

    def extract_group_name(self, group_dn):
        return group_dn

    def change_password(self, username, old_password, new_password):
        self.changes.append((self.ldap_host, username))
        return self.authenticate(username, old_password)

    def reset_password(self, username, new_password, old_password=None):
        raise self._error(LDAPErrorCode.OPERATION_NOT_SUPPORTED)

    def unlock_account(self, username):
        raise self._error(LDAPErrorCode.OPERATION_NOT_SUPPORTED)


class DirectoryExtensionTests(SimpleTestCase):
    def test_discovered_adapter_validates_starts_and_serves_selected_realm(self):
        temporary = Path(self.enterContext(TemporaryDirectory()))
        package_name = 'utils.ldap.adapters.fixture_adapter'
        self.addCleanup(sys.modules.pop, package_name, None)
        self.enterContext(patch.object(adapters, '__path__', [str(temporary)]))
        self.enterContext(patch.dict(LDAPFactory._adapters))
        (temporary / 'fixture_adapter.py').write_text(
            'from tests.test_directory_extensions import FixtureDirectory\n'
            'class Adapter(FixtureDirectory):\n'
            '    pass\n', encoding='utf-8',
        )
        LDAPFactory.discover_adapters()
        self.assertIn(('fixture', 'Fixture Directory'), DirectoryForm().fields['ldap_type'].choices)

        directory = deepcopy(offline_config['ldap'])
        directory.update(type='fixture', host='synthetic.directory.invalid')
        directory['security'].update(validate_permissions_on_startup=True, validation_mode='strict')
        data = deepcopy(offline_config)
        data['realms'] = {
            'staff': {'ldap': data.pop('ldap'), 'providers': []},
            'lab': {'ldap': directory, 'providers': []},
        }
        path = temporary / 'config.yaml'
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding='utf-8')
        config = ConfigManager()
        config.load_config(path, {})
        config.validate()
        self.assertEqual(build_runtime_settings(config, {'APP_ENV': 'dev'})['LDAP_STARTUP_CHECK_MODES']['lab'], 'strict')
        self.enterContext(patch.object(get_config(), '_config', config.to_dict()))
        self.enterContext(patch.object(FixtureDirectory, 'validations', []))
        self.enterContext(patch.object(FixtureDirectory, 'changes', []))
        self.enterContext(patch.object(FixtureDirectory, 'group_searches', []))
        self.enterContext(patch('apps.password_manager.api.notify_operation'))
        cache.clear()
        self.addCleanup(cache.clear)
        with override_settings(LDAP_STARTUP_CHECK_MODES={'lab': 'strict'}):
            validate_ldap_startup()
        self.assertEqual(FixtureDirectory.validations, ['synthetic.directory.invalid'])
        with use_realm('lab'):
            self.assertFalse(LDAPFactory.supports('unlock'))
            self.assertTrue(LDAPFactory.supports('change'))
        self.assertTrue(LDAPFactory.supports('unlock'))

        group = directory_admin.resolve_group('lab', 'Sales')
        self.assertEqual(group['stable_id'], FixtureDirectory.group_id)
        members = directory_admin.check_membership(
            'lab', 'fixture', '34382706-cb82-4800-a909-35a05dbe1d75', [group],
        )
        self.assertEqual(members, {FixtureDirectory.group_id})
        group_search, membership_search = FixtureDirectory.group_searches
        self.assertEqual(group_search[0], FixtureDirectory.groups_base_dn)
        self.assertIn('(objectClass=groupOfDepartments)(departmentName=Sales)', group_search[1])
        self.assertIn('departmentName', group_search[2])
        self.assertIn(f'(entryUUID={FixtureDirectory.group_id})', membership_search[1])
        self.assertIn('(departmentMember=uid=fixture,dc=example,dc=invalid)', membership_search[1])

        response = self.client.post(reverse('api_change_password'), {
            'realm': 'lab', 'username': 'fixture', 'old_password': 'FixtureOldPassword#123',
            'new_password': 'Violet#Ridge582', 'confirm_password': 'Violet#Ridge582',
        })
        self.assertTrue(response.json()['success'], response.json())
        self.assertEqual(FixtureDirectory.changes, [('synthetic.directory.invalid', 'fixture')])
        self.assertEqual(self.client.get(reverse('recover'), {'realm': 'lab', 'operation': 'unlock'}).status_code, 400)

        installed = LDAPFactory.adapter_type('fixture')
        with patch.object(installed, 'capabilities', frozenset({'query'})):
            unavailable = self.client.get(reverse('changePassword'), {'realm': 'lab'})
            self.assertNotContains(unavailable, 'id="changePasswordForm"')
            self.assertContains(unavailable, '/changePassword?realm=staff')
            available = self.client.get(reverse('changePassword'), {'realm': 'staff'})
            self.assertContains(available, 'id="changePasswordForm"')
            self.assertContains(available, '<input type="hidden" name="realm" value="staff">', html=True)

        LDAPFactory._adapters.pop('fixture')
        with self.assertRaises(ConfigurationError) as error:
            config.validate()
        self.assertEqual(error.exception.field, 'realms.lab.ldap.type')
        config.to_dict()['realms']['lab']['ldap']['type'] = 'ad'
        self.assertTrue(config.validate())
        with use_realm('lab', config=config):
            self.assertTrue(LDAPFactory.supports('unlock', config))

    def test_malformed_legacy_lock_rules_are_rejected_and_do_not_break_navigation(self):
        data = deepcopy(get_config().to_dict())
        data['ldap'].update(type='openldap', openldap={'account_status': {'locked': 7}})
        config = ConfigManager()
        config._config = data
        for validate in (config.validate, lambda: build_runtime_settings(config, {'APP_ENV': 'dev'})):
            with self.assertRaises(ConfigurationError) as error:
                validate()
            self.assertEqual(error.exception.field, 'ldap.openldap.account_status.locked')
        with patch.object(get_config(), '_config', data):
            self.assertFalse(LDAPFactory.supports('unlock'))
            self.assertEqual(self.client.get(reverse('serviceCenter')).status_code, 200)
