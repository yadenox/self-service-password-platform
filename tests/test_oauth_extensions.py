import os
import sys
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, call, patch
from urllib.parse import parse_qs, urlsplit

import yaml
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.control import config_store
from apps.control.integrations import _platforms
from apps.control.permissions import bootstrap_roles, grant_role
from apps.password_manager.response_handler import SessionManager
from apps.setup.wizard import AuthenticationForm, deployment_environ
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.managed import validate_overrides
from utils.config.realms import current_realm
from utils.oauth import OAuthFactory
from utils.oauth import factory, providers


PROVIDER = '''
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.extensions import ConfigExtension
from utils.config.managed import ManagedField
from utils.oauth.base_provider import BaseOAuthProvider
from utils.oauth.login import OAuthField, OAuthLogin, authorization_url


def validate(config):
    path = 'oauth_providers.fifth.tenant'
    if not config.get(path).startswith('tenant-'):
        raise ConfigurationError(path, 'Invalid fixture tenant')


def authorize(adapter, home_url, redirect_uri, state, exchange):
    return {
        'authorization_url': authorization_url(
            'https://identity.invalid/authorize', client_id=adapter.app_id, tenant=adapter.corp_id,
            response_type='code', redirect_uri=redirect_uri, state=state,
        ),
        'client_secret': adapter._secret,
    }


class FifthOAuth(BaseOAuthProvider):
    provider_name = '合成认证平台'
    provider_type = 'fifth'
    login = OAuthLogin(
        label=provider_name,
        required=(
            OAuthField('app_id', '应用 ID', 'FIFTH_APP_ID', application_id=True),
            OAuthField('tenant', '租户 ID', 'FIFTH_TENANT', application_id=True),
            OAuthField('secret', '应用密钥', 'FIFTH_SECRET'),
        ),
        authorize=authorize,
        active=lambda user: user.get('state') == 'active',
        validate=validate,
    )
    config_extension = ConfigExtension(
        provider_name,
        realm_fields=(
            ManagedField('app_id', '应用 ID', read_only=True),
            ManagedField('tenant', '租户 ID', read_only=True),
            ManagedField('secret', '替换应用密钥', secret=True),
        ),
        credential_targets=('app_id', 'tenant'),
    )

    def __init__(self):
        settings = get_config().get_dict('oauth_providers.fifth')
        self.app_id = settings.get('app_id')
        self.corp_id = settings.get('tenant')
        self._secret = settings.get('secret')

    app_id = None
    corp_id = None

    def get_user_detail(self, code, redirect_uri):
        parts = code.split(':')
        if len(parts) != 3 or parts[:2] != [self.app_id, self.corp_id]:
            return False, None, None
        return True, 'employee', {'email': f'employee@{self.corp_id}.invalid', 'state': parts[2]}

    def get_user_id_by_code(self, code):
        return False, None

    def get_user_detail_by_user_id(self, user_id):
        return False, None
'''


@override_settings(CONTROL_ENABLED=False, PUBLIC_ORIGIN='http://testserver')
class OAuthExtensionTests(TestCase):
    def setUp(self):
        self.addCleanup(cache.clear)
        cache.clear()
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected network request')))
        self.enterContext(patch.object(OAuthFactory, '_providers', OAuthFactory._providers.copy()))
        self.enterContext(patch.dict(sys.modules))
        fixture = Path(self.enterContext(TemporaryDirectory()))
        (fixture / 'fifth_provider.py').write_text(PROVIDER, encoding='utf-8')
        self.enterContext(patch.object(providers, '__path__', [*providers.__path__, str(fixture)]))
        factory._register_builtin_providers()

        global_config = get_config()
        config = deepcopy(global_config.to_dict())
        config['auth'].update(provider='', providers=[], directory_login=True)
        config['oauth'].update(home_url='http://testserver', redirect_url_prefix='/resetPassword')
        config['control'].update(enabled=True, database={'engine': 'sqlite', 'name': 'fixture.sqlite3'})
        self.single_realm = deepcopy(config)
        config['realms'] = {
            realm: {
                'label': realm.title(), 'providers': ['fifth'], 'ldap': deepcopy(config['ldap']),
                'oauth_providers': {'fifth': self._app(realm)},
            }
            for realm in ('east', 'west')
        }
        yaml_file = fixture / 'settings.yaml'
        yaml_file.write_text(yaml.safe_dump(config), encoding='utf-8')
        self.manager = ConfigManager()
        self.manager.load_config(yaml_file, {})
        self.manager.validate()
        build_runtime_settings(self.manager, {'APP_ENV': 'dev'})
        self.enterContext(patch.object(global_config, '_config', self.manager._config))
        self.directory = MagicMock()
        self.directory.__enter__.return_value = self.directory
        self.directory.resolve_identity.side_effect = lambda username, **_: {
            'username': username, 'stable_id': f'{current_realm()}-employee-stable-id',
        }
        self.enterContext(patch('apps.password_manager.views.LDAPFactory.create_adapter', return_value=self.directory))

    @staticmethod
    def _app(realm):
        return {'app_id': f'app-{realm}', 'tenant': f'tenant-{realm}', 'secret': f'offline-{realm}-secret'}

    def _start(self, realm):
        response = self.client.get(reverse('auth'), {'realm': realm, 'provider': 'fifth', 'next': 'serviceCenter'})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, f'offline-{realm}-secret')
        browser = response.context['oauth_config']
        upstream = parse_qs(urlsplit(browser['authorization_url']).query)
        self.assertEqual(upstream, {
            'client_id': [f'app-{realm}'], 'tenant': [f'tenant-{realm}'], 'response_type': ['code'],
            'redirect_uri': [f'http://testserver/resetPassword?entry={realm}.fifth'], 'state': [browser['state']],
        })
        return browser

    def _callback(self, browser, code, **overrides):
        url = urlsplit(browser['redirect_url'])
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        return self.client.get(url.path, {**query, 'state': browser['state'], 'code': code, **overrides})

    def test_dormant_partner_cannot_hide_active_office_login(self):
        from dataclasses import replace
        from django.test import RequestFactory
        from apps.password_manager.oauth_entry import visible_login_providers
        from utils.config.config_manager import ConfigManager, ConfigurationError

        class Partner(OAuthFactory._providers['fifth']):
            login = replace(OAuthFactory.login_for('fifth'), client_markers=('WxWork',))

        OAuthFactory.register_provider('partner', Partner)
        request = RequestFactory().get('/login', HTTP_USER_AGENT='wxwork/5.0')
        self.assertEqual(visible_login_providers(request, ['wework']), ['wework'])
        with self.assertRaises(ConfigurationError):
            ConfigManager._validate_providers(['partner', 'wework'], 'providers')
        Partner.login = replace(Partner.login, client_markers=('ExampleApp',))
        self.assertEqual(visible_login_providers(request, ['partner']), [])
        request = RequestFactory().get('/login', HTTP_USER_AGENT='ExampleApp/1.0')
        self.assertEqual(visible_login_providers(request, ['partner']), ['partner'])

    def test_callback_signatures_checked_before_login(self):
        from dataclasses import replace

        valid = OAuthFactory._providers['fifth']
        async def asynchronous(user):
            return True

        with patch.dict(OAuthFactory.rejected, {}, clear=True):
            for name in ('authorize', 'exchange', 'active', 'identifier', 'prepare',
                         'accepts_exchange', 'map_username', 'validate', 'validate_managed'):
                callback = (lambda a, b, c, d: None) if name == 'authorize' else (lambda *, required: None)
                bad = type('Bad', (valid,), {'login': replace(valid.login, **{name: callback})})
                with patch.object(factory, 'discover_provider_classes', return_value=[('bad', bad)]):
                    factory._register_builtin_providers()
                self.assertIn(name, OAuthFactory.rejected['bad'])
                self.assertNotIn('bad', OAuthFactory.login_providers())
            with self.assertRaises(ValueError):
                replace(valid.login, active=asynchronous).validate_declaration()
            for validator in (asynchronous, lambda: True, lambda *, value: True):
                field = replace(valid.login.required[0], validator=validator)
                with self.assertRaises(ValueError):
                    replace(valid.login, required=(field,)).validate_declaration()
            OAuthFactory.register_provider('bad', valid)
            self.assertNotIn('bad', OAuthFactory.rejected)
            self._start('east')

    def test_invalid_login_metadata_is_isolated_during_discovery(self):
        from dataclasses import replace

        valid = OAuthFactory._providers['fifth']
        for key in ('auto', 'local', 'directory', 'recovery', 'unavailable'):
            with self.assertRaises(ValueError):
                OAuthFactory.register_provider(key, valid)
        with patch.dict(OAuthFactory.rejected, {}, clear=True):
            malformed = type('Malformed', (valid,), {'config_extension': object()})
            with patch.object(factory, 'discover_provider_classes', return_value=[('malformed', malformed)]):
                factory._register_builtin_providers()
            self.assertNotIn('malformed', OAuthFactory.login_providers())
            self.assertIn('malformed', OAuthFactory.rejected)
            for invalid in ({'priority': '100'}, {'priority': True}, {'client_markers': 'bad'},
                            {'client_markers': ('Test', 'test')}, {'icon': 'oops'}, {'required': (None,)}):
                bad = type('Bad', (valid,), {'login': replace(valid.login, **invalid)})
                with patch.object(factory, 'discover_provider_classes', return_value=[('broken', bad)]):
                    factory._register_builtin_providers()
                self.assertIn('broken', OAuthFactory.rejected)
                self.assertNotIn('broken', OAuthFactory.login_providers())
                self.assertEqual(self.client.get('/login').status_code, 200)

    def test_discovered_adapter_selects_each_realm_and_binds_only_the_matched_account(self):
        chooser = self.client.get(reverse('auth'))
        self.assertContains(chooser, '合成认证平台', count=2)
        for realm in ('east', 'west'):
            with self.subTest(realm=realm):
                browser = self._start(realm)
                code = f'app-{realm}:tenant-{realm}:active'
                self.assertRedirects(
                    self._callback(browser, code), reverse('serviceCenter'), fetch_redirect_response=False,
                )
                center = self.client.get(reverse('serviceCenter'))
                self.assertTrue(center.context['authenticated'])
                self.assertEqual(center.context['employee_provider'], '合成认证平台')
                grant = self.client.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
                self.assertEqual((grant['realm'], grant['stable_id']), (realm, f'{realm}-employee-stable-id'))
                replay = self._callback(browser, code)
                self.assertRedirects(replay, '/messages?result=INVALID_STATE', fetch_redirect_response=False)
        self.assertEqual(self.directory.resolve_identity.call_args_list, [
            call('employee', mail='employee@tenant-east.invalid'),
            call('employee', mail='employee@tenant-west.invalid'),
        ])
        with patch.dict(self.manager._config['realms']['west'], providers=[]):
            self.assertFalse(self.client.get(reverse('serviceCenter')).context['authenticated'])

    def test_wrong_application_tenant_state_and_disabled_provider_fail_before_directory_lookup(self):
        for code, error in (
            ('app-west:tenant-east:active', 'OAUTH_FAILED'),
            ('app-east:tenant-west:active', 'OAUTH_FAILED'),
            ('app-east:tenant-east:disabled', 'EMPLOYEE_INACTIVE'),
        ):
            with self.subTest(error=error, code=code):
                response = self._callback(self._start('east'), code)
                self.assertRedirects(response, f'/messages?result={error}', fetch_redirect_response=False)
        browser = self._start('east')
        code = 'app-east:tenant-east:active'
        for overrides in ({'entry': 'west.fifth'}, {'state': 'invalid'}):
            response = self._callback(browser, code, **overrides)
            self.assertRedirects(response, '/messages?result=INVALID_STATE', fetch_redirect_response=False)
        tenant = self.manager._config['realms']['east']['oauth_providers']['fifth']
        with patch.dict(tenant, tenant='tenant-replaced'):
            response = self._callback(browser, code)
            self.assertRedirects(response, '/messages?result=INVALID_STATE', fetch_redirect_response=False)

        browser = self._start('east')
        with patch.dict(self.manager._config['realms']['east'], providers=[]):
            response = self._callback(browser, code)
            self.assertRedirects(response, '/messages?result=INVALID_STATE', fetch_redirect_response=False)
            response = self.client.get(reverse('auth'), {'realm': 'east', 'provider': 'fifth'})
            self.assertRedirects(response, '/messages?result=INVALID_STATE', fetch_redirect_response=False)
        self.directory.resolve_identity.assert_not_called()

    def test_runtime_configuration_requires_registered_provider_and_valid_realm_settings(self):
        west = self.manager._config['realms']['west']
        with patch.dict(west, providers=['unknown']), self.assertRaises(ConfigurationError) as error:
            self.manager.validate()
        self.assertEqual(error.exception.field, 'realms.west.providers')
        with patch.dict(west['oauth_providers']['fifth'], tenant='wrong'), self.assertRaises(ConfigurationError) as error:
            build_runtime_settings(self.manager, {'APP_ENV': 'dev'})
        self.assertEqual(error.exception.field, 'realms.west.oauth_providers.fifth.tenant')
        with patch.dict(west['oauth_providers']['fifth'], secret=''), self.assertRaises(ConfigurationError) as error:
            build_runtime_settings(self.manager, {'APP_ENV': 'dev'})
        self.assertEqual(error.exception.field, 'realms.west.oauth_providers.fifth.secret')
        self.assertIn(('fifth', '合成认证平台'), list(AuthenticationForm().fields['providers'].choices))
        self.assertEqual(deployment_environ({'FIFTH_TENANT': 'tenant-east'})['FIFTH_TENANT'], 'tenant-east')

    @override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
    def test_managed_activation_preview_includes_changes_to_existing_callbacks(self):
        baseline = ConfigManager()
        self.single_realm['auth']['providers'] = ['wework']
        self.single_realm['oauth_providers']['fifth'] = self._app('east')
        baseline._config = self.single_realm
        self.enterContext(patch('utils.config.managed_runtime.get_yaml_baseline', return_value=baseline))
        self.enterContext(patch.dict(os.environ, {'APP_ENV': 'dev'}, clear=True))
        bootstrap_roles()
        operator = get_user_model().objects.create_user('oauth-settings-operator')
        grant_role(operator, 'system')
        changes = {'auth.providers': ['wework', 'fifth']}
        preview = config_store.preview_draft(operator, changes, expected_version=0)
        self.assertEqual(preview['oauth_callback_changes'], [
            {
                'realm': 'default', 'provider': '企业微信', 'before': 'http://testserver/resetPassword',
                'after': 'http://testserver/resetPassword?entry=default.wework',
            },
            {
                'realm': 'default', 'provider': '合成认证平台', 'before': '',
                'after': 'http://testserver/resetPassword?entry=default.fifth',
            },
        ])
        self.assertEqual(baseline.enabled_providers(), ['wework'])
        effective, _ = validate_overrides(baseline, changes, {'APP_ENV': 'dev'})
        self.assertEqual(effective.enabled_providers(), ['wework', 'fifth'])
        platforms = _platforms(baseline, baseline, 'http://testserver', 'testserver', '/resetPassword', 'default')
        platform = next(item for item in platforms if item['id'] == 'fifth')
        self.assertEqual(dict(platform['links'])['应用主页'], 'http://testserver/auth?provider=fifth&next=serviceCenter')
        self.assertEqual(platform['application_fields'], [('应用 ID', True), ('租户 ID', True)])
        self.assertTrue(platform['pinned'])
        self.assertNotIn('offline-east-secret', repr(platform))
