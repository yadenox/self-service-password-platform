import json
import sys
from copy import deepcopy
from importlib import import_module
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.control.schema_fields import describe_schema_fields
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_defaults import BASE_DIR
from utils.config.django_runtime import build_runtime_settings
from utils.config.managed import validate_overrides
from utils.config.realms import current_realm
from utils.oauth import OAuthFactory
from utils.oauth.factory import _register_builtin_providers


ID = 'schema_fixture'
SECTION = f'oauth_providers.{ID}'

# Never load this implementation from the application's installed plugin tree.
PROVIDER = '''
from utils.config import get_config
from utils.oauth.base_provider import BaseOAuthProvider
from utils.oauth.login import OAuthField, OAuthLogin, authorization_url


def authorize(adapter, _home, redirect_uri, state, _exchange):
    return {'authorization_url': authorization_url(
        'https://identity.invalid/authorize', client_id=adapter.app_id,
        region=adapter.region, redirect_uri=redirect_uri, state=state,
        response_type='code', scope='openid',
    )}


class FixtureProvider(BaseOAuthProvider):
    provider_name = 'Fixture Identity'
    provider_type = 'schema_fixture'
    app_id = None
    corp_id = None
    login = OAuthLogin(
        label=provider_name,
        required=(OAuthField('client_id', 'Client ID', application_id=True),
                  OAuthField('client_secret', 'Client secret')),
        authorize=authorize,
        active=lambda claims: claims.get('active') is True,
        identifier=lambda _subject, claims, _exchange: (True, claims['directory_user']),
        mapping_label='Fixture directory account',
        map_username=lambda identifier, _exchange: (True, identifier),
    )

    def __init__(self):
        config = get_config()
        self.login.validate_config(config, self.provider_type)
        values = config.get('oauth_providers.schema_fixture')
        self.app_id, self.region = values['client_id'], values['region']

    def get_user_detail(self, code, redirect_uri):
        if code != f'{self.app_id}:{self.region}':
            return False, None, None
        return True, 'fixture-subject', {'active': True, 'directory_user': 'employee'}

    def get_user_id_by_code(self, code):
        return False, None

    def get_user_detail_by_user_id(self, user_id):
        return False, None
'''


def _schema():
    properties = {
        'client_id': {'type': 'string', 'minLength': 1},
        'region': {'type': 'string', 'enum': ['north', 'south']},
        'client_secret': {'type': 'string', 'minLength': 1, 'writeOnly': True},
    }
    fields = {
        f'{SECTION}.client_id': {'label': 'Client ID', 'kind': 'text'},
        f'{SECTION}.region': {'label': 'Region', 'kind': 'choice',
                              'choices': [['north', 'North'], ['south', 'South']]},
        f'{SECTION}.client_secret': {'label': 'Client secret', 'kind': 'text', 'secret': True},
    }
    group = {'type': 'object', 'properties': properties, 'required': list(properties), 'title': 'Fixture Identity'}
    return {
        'id': SECTION,
        'dataSchema': {'$schema': 'http://json-schema.org/draft-07/schema#', 'type': 'object',
                       'properties': {'oauth_providers': {'type': 'object', 'properties': {ID: group}}}},
        'uiSchema': {'fields': fields},
        'provider': {'credential_targets': ['client_id', 'region']},
    }


class BundledAuthenticationPluginsTests(SimpleTestCase):
    def test_legacy_and_installed_module_paths_reference_the_same_providers(self):
        from utils.oauth.providers import DingTalkProvider, WeWorkProvider

        self.assertIs(DingTalkProvider, OAuthFactory.provider_class('ding'))
        self.assertIs(WeWorkProvider, OAuthFactory.provider_class('wework'))
        for identifier in ('ding', 'entra', 'feishu', 'larksuite', 'lineworks', 'oidc', 'saml', 'slack', 'wework'):
            with self.subTest(provider=identifier):
                adapter = OAuthFactory.provider_class(identifier)
                self.assertEqual(adapter.__plugin__.id, identifier)
                installed = import_module(f'plugins.authentication.{identifier}.provider')
                self.assertIs(import_module(f'utils.oauth.providers.{identifier}_provider'), installed)
                self.assertIs(getattr(installed, adapter.__name__), adapter)

    def test_related_plugins_load_independently_of_oidc_and_feishu_packages(self):
        from utils import plugins

        root = Path(self.enterContext(TemporaryDirectory()))
        for identifier in ('entra', 'larksuite', 'lineworks', 'slack'):
            copytree(Path(BASE_DIR) / 'plugins' / 'authentication' / identifier,
                     root / 'authentication' / identifier)
        unavailable = {
            f'{package}.{name}': None
            for package, names in (
                ('plugins.authentication', ('oidc.provider', 'oidc.validation', 'feishu.provider')),
                ('utils.oauth.providers', ('oidc_provider', 'feishu_provider')),
            ) for name in names
        }
        with (patch.object(plugins, 'ROOT', root), patch.dict(sys.modules, unavailable),
              patch.object(OAuthFactory, '_providers', {}), patch.dict(OAuthFactory.rejected)):
            _register_builtin_providers()
            self.assertEqual(set(OAuthFactory.login_providers()), {'entra', 'larksuite', 'lineworks', 'slack'})

    @override_settings(PUBLIC_ORIGIN='https://testserver')
    def test_directory_only_can_start_and_load_saml_routes_without_authentication_plugins(self):
        from utils import plugins

        root = Path(self.enterContext(TemporaryDirectory()))
        manager = ConfigManager()
        config = get_config()
        manager._config = deepcopy(config.to_dict())
        manager._config.pop('realms', None)
        manager._config['auth'].update(providers=[])
        manager._config['auth'].pop('provider', None)
        manager._config['auth'].pop('directory_login', None)
        missing = {'utils.oauth.providers.saml_provider': None, 'plugins.authentication.saml.provider': None}
        with (patch.object(plugins, 'ROOT', root), patch.dict(sys.modules, missing),
              patch.object(OAuthFactory, '_providers', {}), patch.object(config, '_config', manager._config)):
            _register_builtin_providers()
            self.assertFalse(OAuthFactory.login_providers())
            manager.validate()
            build_runtime_settings(manager, {'APP_ENV': 'dev'})
            self.assertTrue(manager.directory_login_enabled())
            source = Path(BASE_DIR) / 'apps' / 'password_manager' / 'saml.py'
            spec = spec_from_file_location('apps.password_manager._saml_without_plugin', source)
            spec.loader.exec_module(module_from_spec(spec))
            self.assertEqual(self.client.get('/sso/saml/default/metadata', secure=True).status_code, 404)


@override_settings(CONTROL_ENABLED=False, PUBLIC_ORIGIN='http://testserver')
class AuthenticationPluginTests(TestCase):
    def setUp(self):
        from utils import plugins

        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected network request')))
        self.enterContext(patch.dict(sys.modules))
        self.enterContext(patch.dict(OAuthFactory._providers))
        self.enterContext(patch.dict(OAuthFactory.rejected))
        self.plugins = Path(self.enterContext(TemporaryDirectory()))
        directory = self._write_plugin(ID, _schema())
        self.enterContext(patch.object(plugins, 'ROOT', self.plugins))
        _register_builtin_providers()
        self.assertIsNotNone(OAuthFactory.login_for(ID))
        self.assertEqual(OAuthFactory.provider_class(ID).__plugin__.path, directory)

        self.manager = ConfigManager()
        global_config = get_config()
        self.data = deepcopy(global_config.to_dict())
        self.data.pop('realms', None)
        self.data['auth'].update(provider='', providers=[ID], directory_login=True)
        self.data['oauth'].update(home_url='http://testserver', redirect_url_prefix='/resetPassword')
        self.data['oauth_providers'][ID] = self._app('north')
        self.manager._config = self.data
        self.enterContext(patch.object(global_config, '_config', self.data))
        cache.clear()
        self.addCleanup(cache.clear)
        self.directory = MagicMock()
        self.directory.__enter__.return_value = self.directory
        self.directory.resolve_identity.side_effect = lambda username, **_: {
            'username': username, 'stable_id': f'{current_realm()}-employee',
        }
        self.enterContext(patch('apps.password_manager.views.LDAPFactory.create_adapter', return_value=self.directory))

    def _write_plugin(self, identifier, schema, *, code=PROVIDER):
        directory = self.plugins / 'authentication' / identifier
        directory.mkdir(parents=True)
        (directory / '__init__.py').touch()
        (directory / 'manifest.json').write_text(json.dumps({
            'apiVersion': 1, 'id': identifier, 'kind': 'authentication', 'version': '1.0.0', 'capabilities': ['login'],
        }), encoding='utf-8')
        (directory / 'provider.py').write_text(code.replace(ID, identifier), encoding='utf-8')
        (directory / 'schema.json').write_text(json.dumps(schema).replace(ID, identifier), encoding='utf-8')
        return directory

    @staticmethod
    def _app(region):
        return {'client_id': f'example-{region}', 'client_secret': f'example-secret-{region}', 'region': region}

    def _multiple_realms(self):
        self.data['realms'] = {
            name: {'providers': [ID], 'ldap': deepcopy(self.data['ldap']),
                   'oauth_providers': {ID: self._app(region)}}
            for name, region in [('east', 'north'), ('west', 'south')]
        }

    def _runtime(self):
        self.manager.validate()
        return build_runtime_settings(self.manager, {'APP_ENV': 'dev'})

    def _start(self, realm, region):
        response = self.client.get(reverse('auth'), {'realm': realm, 'provider': ID, 'next': 'serviceCenter'})
        self.assertContains(response, 'identity.invalid')
        self.assertNotContains(response, self._app(region)['client_secret'])
        browser = response.context['oauth_config']
        upstream = parse_qs(urlsplit(browser['authorization_url']).query)
        self.assertEqual(upstream['region'], [region])
        self.assertEqual(upstream['scope'], ['openid'])
        self.assertEqual(browser['redirect_url'], f'http://testserver/resetPassword?entry={realm}.{ID}')
        return browser

    def _callback(self, browser, region):
        url = urlsplit(browser['redirect_url'])
        params = {'entry': parse_qs(url.query)['entry'][0], 'state': browser['state'], 'code': f'example-{region}:{region}'}
        return self.client.get(url.path, params)

    def test_schema_required_field_is_enforced_in_single_and_multiple_realms(self):
        self._runtime()
        company = self.data['oauth_providers'][ID]
        value = company.pop('region')
        with self.assertRaises(ConfigurationError) as caught:
            self._runtime()
        self.assertEqual(caught.exception.field, f'{SECTION}.region')
        company['region'] = value

        self._multiple_realms()
        self._runtime()
        west = self.data['realms']['west']['oauth_providers'][ID]
        del west['region']
        with self.assertRaises(ConfigurationError) as caught:
            self._runtime()
        self.assertEqual(caught.exception.field, f'realms.west.{SECTION}.region')
        self.data['realms']['west']['providers'] = []
        self._runtime()

    def test_registration_rejects_a_required_setting_missing_from_the_form(self):
        from utils import plugins

        self.plugins = Path(self.enterContext(TemporaryDirectory()))
        broken = _schema()
        del broken['uiSchema']['fields'][f'{SECTION}.region']
        self._write_plugin('schema_missing_ui', broken)
        with patch.object(plugins, 'ROOT', self.plugins):
            _register_builtin_providers()
        self.assertIsNone(OAuthFactory.provider_class('schema_missing_ui'))
        self.assertIn('schema_missing_ui', OAuthFactory.rejected)
        self.assertIsNotNone(OAuthFactory.provider_class(ID))

    def test_invalid_write_contracts_and_provider_failures_are_isolated(self):
        from utils import plugins

        self.plugins = Path(self.enterContext(TemporaryDirectory()))
        invalid = _schema()
        invalid['provider']['credential_targets'] = ['client_id', 'client_secret']
        self._write_plugin('schema_private_target', invalid)
        invalid = _schema()
        invalid['uiSchema']['fields'][f'{SECTION}.client_secret']['credential_targets'] = [f'{SECTION}.client_id']
        self._write_plugin('schema_conflicting_targets', invalid)
        invalid = _schema()
        fields = invalid['dataSchema']['properties']['oauth_providers']['properties'][ID]['properties']
        fields['region']['anyOf'] = [{'writeOnly': True}]
        self._write_plugin('schema_indirect_secret', invalid)
        invalid = _schema()
        invalid['uiSchema']['fields'][f'{SECTION}.region']['kind'] = 'boolean'
        self._write_plugin('schema_conflicting_ui', invalid)
        self._write_plugin('schema_halts', _schema(), code=PROVIDER + "\nraise SystemExit('private marker')\n")
        self._write_plugin('schema_valid_sibling', _schema())
        with patch.object(plugins, 'ROOT', self.plugins):
            _register_builtin_providers()
        for identifier in ('schema_private_target', 'schema_conflicting_targets', 'schema_indirect_secret',
                           'schema_conflicting_ui', 'schema_halts'):
            with self.subTest(plugin=identifier):
                self.assertIsNone(OAuthFactory.provider_class(identifier))
                self.assertNotIn('private marker', OAuthFactory.rejected[identifier])
        self.assertIsNotNone(OAuthFactory.provider_class('schema_valid_sibling'))
        self._runtime()

    def test_compatibility_provider_reads_required_fields_and_labels_from_its_schema(self):
        from django.utils.translation import override
        from utils import plugins
        from utils.config.authentication_schema import authentication_setup_fields

        identifier = 'schema_legacy_fixture'
        section = f'oauth_providers.{identifier}'
        self.plugins = Path(self.enterContext(TemporaryDirectory()))
        document = _schema()
        document['uiSchema']['fields'][f'{SECTION}.client_secret']['credential_targets'] = [
            f'{SECTION}.client_id', f'{SECTION}.region',
        ]
        source = PROVIDER.replace(
            '    def __init__(self):',
            "    config_extension = compatibility_credentials('schema_fixture', login, source=__file__)\n\n"
            '    def __init__(self):',
        ).replace('        authorize=authorize,', '        authorize=authorize,\n        validate_in_development=False,')
        source = source.replace("'Client ID', application_id", "'Client ID', 'FIXTURE_CLIENT_ID', application_id")
        source = source.replace("'client_secret', 'Client secret')", "'client_secret', 'Client secret', 'FIXTURE_SECRET')")
        code = 'from utils.config.authentication_schema import compatibility_credentials\n' + source
        directory = self._write_plugin(identifier, document, code=code)
        (directory / 'locales').mkdir()
        (directory / 'locales' / 'zh-hans.json').write_text(json.dumps({
            f'field.{section}.region.label': '部署地区',
        }), encoding='utf-8')
        with patch.object(plugins, 'ROOT', self.plugins):
            _register_builtin_providers()
        login = OAuthFactory.login_for(identifier)
        self.assertIsNotNone(login)
        self.assertNotIn('region', [field.name for field in login.required])
        bindings = {field.path: field for field in authentication_setup_fields(OAuthFactory.provider_class(identifier), login)}
        self.assertTrue(bindings['region'].required)
        self.assertEqual(bindings['region'].environment, 'SSPP_AUTH_SCHEMA_LEGACY_FIXTURE_REGION')
        self.data['auth']['providers'] = [identifier]
        self.data['oauth_providers'][identifier] = self._app('north')
        with override('zh-hans'):
            description = describe_schema_fields(self.data, self.manager)
        self.assertEqual(description['uiSchema']['fields'][f'{section}.region']['label'], '部署地区')
        self.assertNotIn(f'{section}.client_secret', description['data'])
        self._runtime()
        with self.assertRaises(ConfigurationError) as caught:
            validate_overrides(self.manager, {f'{section}.region': 'south'}, {'APP_ENV': 'dev'})
        self.assertEqual(caught.exception.field, f'{section}.client_secret')
        del self.data['oauth_providers'][identifier]['region']
        with self.assertRaises(ConfigurationError) as caught:
            self._runtime()
        self.assertEqual(caught.exception.field, f'{section}.region')

    def test_native_form_registers_region_and_redacts_credential_values(self):
        for realm in ('default', 'west'):
            if realm != 'default':
                self._multiple_realms()
            prefix = '' if realm == 'default' else f'realms.{realm}.'
            document = describe_schema_fields(self.data, self.manager)
            properties = document['dataSchema']['properties']
            self.assertEqual(properties[f'{prefix}{SECTION}.region']['enum'], ['north', 'south'])
            self.assertTrue(properties[f'{prefix}{SECTION}.client_secret']['writeOnly'])
            self.assertNotIn(f'{prefix}{SECTION}.client_secret', document['data'])
            self.assertNotIn('example-secret', json.dumps(document))
            self.assertTrue(any(group['id'] == f'{realm}.{SECTION}' for group in document['uiSchema']['groups']))
        with self.assertRaises(ConfigurationError) as caught:
            validate_overrides(self.manager, {f'realms.west.{SECTION}.region': 'north'}, {'APP_ENV': 'dev'})
        self.assertEqual(caught.exception.field, f'realms.west.{SECTION}.client_secret')
        candidate, _ = validate_overrides(self.manager, {
            f'realms.west.{SECTION}.region': 'north',
            f'realms.west.{SECTION}.client_secret': 'replacement-example-secret',
        }, {'APP_ENV': 'dev'})
        self.assertEqual(candidate.get(f'realms.west.{SECTION}.region'), 'north')

    def test_single_realm_redirect_and_callback_use_installed_provider(self):
        browser = self._start('default', 'north')
        self.assertRedirects(self._callback(browser, 'north'), reverse('serviceCenter'), fetch_redirect_response=False)
        grant = self.client.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        self.assertEqual((grant['realm'], grant['stable_id']), ('default', 'default-employee'))
        self.assertRedirects(self._callback(browser, 'north'), '/messages?result=INVALID_STATE',
                             fetch_redirect_response=False)

    def test_multiple_realms_bind_region_to_callback(self):
        self._multiple_realms()
        browser = self._start('west', 'south')
        west = self.data['realms']['west']['oauth_providers'][ID]
        with patch.dict(west, region='north'):
            self.assertRedirects(self._callback(browser, 'south'), '/messages?result=INVALID_STATE',
                                 fetch_redirect_response=False)
        self.assertRedirects(self._callback(browser, 'south'), '/messages?result=INVALID_STATE',
                             fetch_redirect_response=False)
        self.directory.resolve_identity.assert_not_called()
        browser = self._start('west', 'south')
        self.assertRedirects(self._callback(browser, 'south'), reverse('serviceCenter'), fetch_redirect_response=False)
        grant = self.client.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
        self.assertEqual((grant['realm'], grant['stable_id']), ('west', 'west-employee'))

    @override_settings(CONTROL_ENABLED=True, CONSOLE_MFA_REQUIRED=False)
    def test_installed_console_declaration_drives_setup_permissions_and_probe(self):
        from django.contrib.auth import get_user_model
        from requests import Response

        from apps.control.permissions import bootstrap_roles, grant_role

        directory = OAuthFactory.provider_class(ID).__plugin__.path
        bootstrap_roles()
        user = get_user_model().objects.create_user('integration-test', password='fixture-integration-password')
        grant_role(user, 'system')
        self.assertRedirects(self.client.post(reverse('console_login'), {
            'username': user.username, 'password': 'fixture-integration-password',
        }), reverse('console_home'))

        integration_page = reverse('console_integrations')
        check_url = reverse('console_integration_check', args=[ID])
        self.assertContains(self.client.get(integration_page), f'id="integration-{ID}"')
        self.assertEqual(self.client.post(check_url, {'realm': 'default'}).status_code, 404)

        (directory / 'console.py').write_text('''
from apps.control.integration_plugins import ConsoleIntegration, Permission, TokenProbe

integration = ConsoleIntegration(
    show_credentials=True,
    setup_groups=(('Install fixture', (('callback', 'Fixture callback'),), ''),),
    permissions=(Permission('read', 'Read members', 'fixture:read'),),
    instructions=('Verify <code>fixture:read</code> and <strong>member state</strong>.',),
    admin_links=(('Fixture administrator', 'https://fixture.invalid/admin'),),
    token_probe=TokenProbe(
        method='POST', endpoint='https://fixture.invalid/token',
        fields=(('app', 'client_id'), ('secret', 'client_secret')),
        code_field='code', token_field='token',
    ),
)
''', encoding='utf-8')
        page = self.client.get(integration_page)
        for marker in ('Fixture callback', '<code>fixture:read</code>', '&lt;strong&gt;member state&lt;/strong&gt;',
                       'https://fixture.invalid/admin', check_url):
            self.assertContains(page, marker)
        self.assertNotContains(page, self._app('north')['client_secret'])

        response = Response()
        response.status_code = 200
        response._content = b'{"code":0,"token":"private-test-token"}'
        response._content_consumed = True
        with patch('apps.control.integration_probe.HTTPAdapter.send', return_value=response) as send:
            result = self.client.post(check_url, {'realm': 'default'})
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json()['success'])
        self.assertNotContains(result, 'private-test-token')
        send.assert_called_once()
        request, = send.call_args.args
        self.assertEqual(request.url, 'https://fixture.invalid/token')
        self.assertEqual(json.loads(request.body), {'app': 'example-north', 'secret': 'example-secret-north'})

    @override_settings(CONTROL_ENABLED=True)
    def test_office_link_is_opt_in_and_checks_the_plugin_scope(self):
        from types import SimpleNamespace

        from cryptography.fernet import Fernet

        from apps.control.office_links import has_trusted_office_recipient, record_oauth_office_link

        directory = OAuthFactory.provider_class(ID).__plugin__.path
        (directory / 'console.py').write_text('''
from apps.control.integration_plugins import ConsoleIntegration, OfficeLink

integration = ConsoleIntegration(office_link=OfficeLink(
    scope_fields=('region', 'client_id'), client_scope_fields=('region', 'client_id'),
    member_field='member_id', secondary_id_field='stable_member_id',
))
''', encoding='utf-8')
        self.data['office_links'] = {'enabled': True, 'fernet_key': Fernet.generate_key().decode()}
        client = SimpleNamespace(provider_type=ID, region='south', client_id='example-north')
        profile = {'member_id': 'fixture-member', 'stable_member_id': 'fixture-person', 'active': True}
        proof = ('default', 'fixture-directory-account', ID, client, 'fixture-member', profile, 'fixture-member')
        self.assertFalse(record_oauth_office_link(*proof))
        client.region = 'north'
        self.assertTrue(record_oauth_office_link(*proof))

        credentials = self._app('south')
        channel = SimpleNamespace(provider=ID, credentials=credentials)
        self.assertFalse(has_trusted_office_recipient('default', 'fixture-directory-account', channel))
        channel.credentials = self._app('north')
        self.assertTrue(has_trusted_office_recipient('default', 'fixture-directory-account', channel))
