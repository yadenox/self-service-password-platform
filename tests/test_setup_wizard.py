from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
import yaml

from apps.setup.wizard import STEP_FORMS, WizardError, build_config, deployment_environ, preflight
from utils.config import get_config


class SetupWizardTests(SimpleTestCase):
    def setUp(self):
        self.values = {
            'site': {'home_url': 'https://password.example.invalid'},
            'directory': {
                'ldap_type': 'openldap', 'host': 'directory.example.invalid',
                'base_dn': 'ou=people,dc=example,dc=invalid', 'groups_base_dn': 'ou=groups,dc=example,dc=invalid',
                'disable_policy': 'shadow_expire',
            },
            'authentication': {'directory_login': True},
            'administrator': {'username': 'local-admin'},
        }
        self.environ = {
            'APP_ENV': 'dev', 'DJANGO_SECRET_KEY': 'Synthetic-fixture-key-for-the-wizard-0123456789',
            'LDAP_LOGIN_USER': 'cn=password-operator,dc=example,dc=invalid',
            'LDAP_LOGIN_PASSWORD': 'synthetic bind password', 'HOME_URL': 'https://password.example.invalid:443/',
        }
        self.adapter = MagicMock()
        self.adapter.ldap_type = 'openldap'
        self.adapter.username_attr = 'uid'
        self.adapter.stable_id_attr = 'entryUUID'
        self.adapter.search_attributes = ('uid', 'mail', 'cn', 'displayName')
        self.adapter.state_attributes = ('pwdAccountLockedTime', 'shadowExpire')
        self.adapter.expiry_attributes = ('pwdPolicySubentry', 'pwdChangedTime', 'pwdReset')
        self.adapter.ppolicy_enabled = True
        self.adapter.use_member_of = False
        self.adapter.conn.server.schema.attribute_types = {
            *self.adapter.search_attributes, *self.adapter.state_attributes,
            *self.adapter.expiry_attributes, self.adapter.stable_id_attr,
        }
        self.adapter.login_user = self.environ['LDAP_LOGIN_USER']
        self.adapter.connection_info.return_value = {'role': 'primary'}
        self.adapter.connection_timeout = 12
        self.adapter.response_timeout = 30
        self.adapter.probe_base.return_value = True
        self.adapter.get_service_account_groups.return_value = (True, [])
        self.factory = self.enterContext(patch('apps.setup.wizard.LDAPFactory.create_adapter', return_value=self.adapter))

    def test_initial_web_configuration_exports_references_with_strict_ldap(self):
        payload = build_config(self.values, self.environ)
        config = yaml.safe_load(payload)
        self.assertEqual(config['app']['secret_key'], '${DJANGO_SECRET_KEY}')
        self.assertEqual(config['oauth']['home_url'], self.values['site']['home_url'])
        self.assertEqual(config['auth']['providers'], [])
        self.assertTrue(config['auth']['directory_login'])
        self.assertEqual(config['ldap']['login_user'], '${LDAP_LOGIN_USER}')
        self.assertEqual(config['ldap']['login_password'], '${LDAP_LOGIN_PASSWORD}')
        self.assertTrue(config['ldap']['use_ssl'])
        self.assertEqual(config['ldap']['port'], 636)
        self.assertEqual(config['ldap']['search_filter'], '')
        self.assertEqual(config['ldap']['openldap']['attributes']['username'], 'uid')
        self.assertEqual(config['ldap']['openldap']['tls']['validate'], 'required')
        self.assertTrue(config['ldap']['openldap']['tls']['validate_hostname'])
        self.assertEqual(config['ldap']['openldap']['tls']['ca_certs_file'], '${LDAP_CA_CERTS_FILE:}')
        self.assertFalse(config['ldap']['openldap']['memberof_overlay'])
        self.assertEqual(config['ldap']['openldap']['account_status']['disable_detection'], [
            {'attribute': 'shadowExpire', 'check': 'expire_date', 'mechanism': 'shadow'},
        ])
        self.assertIn('admin', config['ldap']['security']['dangerous_groups'])
        self.assertNotIn('dc=company', payload.lower())
        self.assertEqual(config['ldap']['security']['validation_mode'], 'strict')
        self.assertTrue(config['control']['enabled'])
        self.assertIs(config['control']['file_config'], True)
        self.assertIs(config['control']['managed_config'], False)
        self.assertEqual(config['control']['database'], {'engine': 'sqlite', 'name': '/var/lib/sspp/control.sqlite3'})
        self.assertNotIn(self.values['administrator']['username'], payload)
        for key in ('LDAP_LOGIN_USER', 'LDAP_LOGIN_PASSWORD', 'DJANGO_SECRET_KEY'):
            self.assertNotIn(self.environ[key], payload)

    def test_dynamic_sms_native_types_survive_wizard_export_and_preflight(self):
        from dataclasses import replace
        from tests.test_sms_extensions import FixtureSMSProvider
        from utils.config.managed import ManagedField
        from utils.sms.factory import SMSFactory

        base = FixtureSMSProvider.config_extension
        extension = replace(base, fields=base.fields + (
            ManagedField('timeout', 'Timeout', kind='integer'),
            ManagedField('retry', 'Retry', kind='boolean'),
        ))
        self.enterContext(patch.dict(SMSFactory._providers))
        self.enterContext(patch.object(FixtureSMSProvider, 'config_extension', extension))
        SMSFactory.register_provider('fixture_sms', FixtureSMSProvider)
        self.values['authentication'].update(recovery_reset=['sms'])
        self.environ.update(SSPP_SMS_PROVIDER='fixture_sms', SSPP_RECOVERY_SMS_ATTRIBUTE='mobile',
                            SSPP_SMS_FIXTURE_SMS_TIMEOUT='12', SSPP_SMS_FIXTURE_SMS_RETRY='0',
                            SSPP_SMS_FIXTURE_SMS_GATEWAY='https://example.invalid',
                            SSPP_SMS_FIXTURE_SMS_TOKEN='fixture-only-secret', SSPP_SMS_FIXTURE_SMS_OTP_TEMPLATE='otp')
        self.adapter.conn.server.schema.attribute_types.add('mobile')
        payload = build_config(self.values, self.environ)
        self.assertNotIn('fixture-only-secret', payload)
        checks = preflight(payload, self.environ)
        self.assertTrue(all(item['ok'] for item in checks), checks)
        cfg = self.factory.call_args.kwargs['config']
        self.assertEqual(cfg.get('sms.fixture_sms.timeout'), 12)
        self.assertIs(cfg.get('sms.fixture_sms.retry'), False)

    def test_authentication_plugin_setup_exports_declared_environment_fields(self):
        from tests.test_authentication_plugins import ID, PROVIDER, SECTION, _schema
        from utils import plugins
        from utils.oauth.factory import OAuthFactory, _register_builtin_providers

        base = Path(self.enterContext(TemporaryDirectory()))
        location = base / 'authentication' / ID
        location.mkdir(parents=True)
        schema = _schema()
        group = schema['dataSchema']['properties']['oauth_providers']['properties'][ID]
        group['properties']['retry'] = {'type': 'boolean'}
        group['required'].append('retry')
        schema['uiSchema']['fields'][f'{SECTION}.retry'] = {'label': 'Retry', 'kind': 'boolean'}
        (location / 'manifest.json').write_text(json.dumps({
            'apiVersion': 1, 'id': ID, 'kind': 'authentication', 'version': '1.0.0', 'capabilities': ['login'],
        }), encoding='utf-8')
        (location / 'schema.json').write_text(json.dumps(schema), encoding='utf-8')
        (location / 'provider.py').write_text(PROVIDER.replace(
            "OAuthField('client_id', 'Client ID', application_id=True)",
            "OAuthField('client_id', 'Client ID', 'FIXTURE_CLIENT_ID', application_id=True)",
        ), encoding='utf-8')
        self.enterContext(patch.dict(sys.modules))
        self.enterContext(patch.dict(OAuthFactory._providers))
        self.enterContext(patch.dict(OAuthFactory.rejected))
        with patch.object(plugins, 'ROOT', base):
            _register_builtin_providers()

        prefix = 'SSPP_AUTH_SCHEMA_FIXTURE_'
        self.environ.update({'FIXTURE_CLIENT_ID': 'wizard-client', prefix + 'REGION': 'north',
                             prefix + 'CLIENT_SECRET': 'wizard-only-secret', prefix + 'RETRY': 'false',
                             prefix + 'UNKNOWN': 'not-a-declared-field'})
        self.values['authentication']['providers'] = [ID]
        form = STEP_FORMS['authentication'](self.values['authentication'])
        self.assertTrue(form.is_valid(), form.errors)
        self.assertNotIn(prefix + 'UNKNOWN', deployment_environ(self.environ))

        payload = build_config(self.values, self.environ)
        self.assertEqual(yaml.safe_load(payload)['oauth_providers'][ID], {
            'client_id': '${FIXTURE_CLIENT_ID}', 'client_secret': '${SSPP_AUTH_SCHEMA_FIXTURE_CLIENT_SECRET}',
            'region': '${SSPP_AUTH_SCHEMA_FIXTURE_REGION}', 'retry': False,
        })
        self.assertNotIn(self.environ[prefix + 'CLIENT_SECRET'], payload)
        checks = preflight(payload, self.environ)
        self.assertTrue(all(item['ok'] for item in checks), checks)
        invalid = preflight(payload, {**self.environ, prefix + 'REGION': 'unknown'})
        self.assertFalse(invalid[0]['ok'])
        self.assertEqual(invalid[0]['message_params']['field'], f'{SECTION}.region')

    def test_ad_defaults_and_explicit_simple_form(self):
        self.values['directory'].update(ldap_type='ad', host='Ad.Example.Invalid', domain='EXAMPLE')
        config = yaml.safe_load(build_config(self.values, self.environ))
        self.assertEqual(config['ldap']['host'], 'ad.example.invalid')
        self.assertEqual(config['ldap']['domain'], 'example')
        self.assertEqual(config['ldap']['ad']['authentication'], 'ntlm')
        self.assertEqual(config['ldap']['ad']['attributes']['username'], 'sAMAccountName')
        form = STEP_FORMS['directory']({**self.values['directory'], 'authentication': 'simple'})
        self.assertTrue(form.is_valid(), form.errors)
        self.values['directory'] = form.cleaned_data
        config = yaml.safe_load(build_config(self.values, self.environ))
        self.assertEqual(config['ldap']['ad']['authentication'], 'simple')

    def test_postgres_redis_oidc_and_recovery_use_only_deployment_references(self):
        self.values['authentication'].update(providers=['oidc'], recovery_reset=['email'], recovery_unlock=['passkey'])
        self.environ.update(
            SSPP_DB_ENGINE='postgresql', SSPP_DB_NAME='sspp', SSPP_DB_USER='sspp', SSPP_DB_PASSWORD='pg-fixture-secret',
            SSPP_DB_HOST='db.example.invalid', SSPP_DB_PORT='6543', SSPP_DB_SSLMODE='verify-full',
            REDIS_URL='redis://:cache-fixture-secret@redis.example.invalid/0', APP_REPLICAS='2', GUNICORN_WORKERS='2',
            OIDC_ISSUER='https://identity.example.invalid', OIDC_CLIENT_ID='sspp-fixture-client',
            OIDC_CLIENT_SECRET='oidc-fixture-secret', OIDC_ALLOWED_EMAIL_DOMAINS='Example.Invalid, login.example.invalid',
            SMTP_HOST='smtp.example.invalid', SMTP_USE_SSL='true', SMTP_USER='smtp-user', SMTP_PASSWORD='smtp-fixture-secret',
            SMTP_FROM_EMAIL='noreply@example.invalid', SSPP_RECOVERY_EMAIL_ATTRIBUTE='mail',
        )
        payload = build_config(self.values, self.environ)
        config = yaml.safe_load(payload)
        self.assertEqual(config['control']['database']['port'], 6543)
        self.assertEqual(config['control']['database']['password'], '${SSPP_DB_PASSWORD}')
        self.assertEqual(config['control']['database']['sslmode'], '${SSPP_DB_SSLMODE:}')
        self.assertEqual(config['cache']['backend'], 'redis')
        self.assertEqual(config['oauth_providers']['oidc']['allowed_email_domains'], ['example.invalid', 'login.example.invalid'])
        self.assertEqual(config['oauth_providers']['oidc']['client_secret'], '${OIDC_CLIENT_SECRET}')
        self.assertEqual(config['oauth_providers']['oidc']['ca_certs_file'], '${OIDC_CA_CERTS_FILE:}')
        self.assertEqual(config['recovery']['reset'], ['email'])
        self.assertEqual(config['recovery']['unlock'], ['passkey'])
        self.assertEqual(config['recovery']['directory']['email_attribute'], '${SSPP_RECOVERY_EMAIL_ATTRIBUTE}')
        self.assertEqual(config['notifications']['email']['port'], 465)
        self.assertFalse(config['notifications']['email']['use_tls'])
        for key in ('SSPP_DB_PASSWORD', 'REDIS_URL', 'OIDC_CLIENT_SECRET', 'SMTP_PASSWORD'):
            self.assertNotIn(self.environ[key], payload)
        checks = preflight(payload, self.environ)
        self.assertTrue(all(item['ok'] for item in checks), checks)
        with self.assertRaises(WizardError):
            build_config(self.values, {**self.environ, 'OIDC_ALLOWED_EMAIL_DOMAINS': 'https://example.invalid'})

    def test_lark_setup_uses_legacy_explicit_trust(self):
        self.values['authentication']['providers'] = ['larksuite']
        self.environ.update(LARKSUITE_APP_ID='lark-fixture', LARKSUITE_TENANT_KEY='fixture-tenant',
                            LARKSUITE_APP_SECRET='lark-only-secret')
        payload = build_config(self.values, self.environ)
        self.assertIs(yaml.safe_load(payload)['oauth_providers']['larksuite']['trust_user_id_mapping'], False)
        self.assertFalse(preflight(payload, self.environ)[0]['ok'])
        self.environ['LARKSUITE_TRUST_USER_ID_MAPPING'] = 'true'
        payload = build_config(self.values, self.environ)
        self.assertIs(yaml.safe_load(payload)['oauth_providers']['larksuite']['trust_user_id_mapping'], True)
        self.assertNotIn(self.environ['LARKSUITE_APP_SECRET'], payload)
        self.assertTrue(all(item['ok'] for item in preflight(payload, self.environ)))

    def test_form_values_cannot_inject_references_or_disable_every_login_method(self):
        for step, field, value in (
            ('site', 'home_url', '${HOME_URL}'),
            ('site', 'home_url', 'http://password.example.invalid'),
            ('directory', 'base_dn', 'ou=${DJANGO_SECRET_KEY},dc=example,dc=invalid'),
            ('directory', 'host', 'ldap://directory.example.invalid'),
            ('directory', 'authentication', 'ntlm'),
            ('directory', 'disable_policy', ''),
            ('authentication', 'directory_login', False),
        ):
            with self.subTest(field=field, value=value):
                values = deepcopy(self.values)
                values[step][field] = value
                with self.assertRaises(WizardError):
                    build_config(values, self.environ)
        with self.assertRaisesRegex(WizardError, 'HOME_URL'):
            build_config(self.values, {**self.environ, 'HOME_URL': 'https://other.example.invalid'})
        with self.assertRaisesRegex(WizardError, 'SSPP_DB_NAME'):
            build_config(self.values, {**self.environ, 'SSPP_DB_ENGINE': 'sqlite', 'SSPP_DB_NAME': 'old-pg-database'})

    def test_preflight_rejects_modified_yaml_before_connecting(self):
        payload = build_config(self.values, self.environ)
        for changed in (
            payload.replace('${DJANGO_SECRET_KEY}', 'literal-secret'),
            payload.replace('${LDAP_LOGIN_PASSWORD}', '${UNAPPROVED_NAME}'),
            payload.replace('validate_hostname: true', 'validate_hostname: false'),
            payload + 'app: {secret_key: duplicate-secret}\n',
            payload + 'other: injected-value\n',
        ):
            with self.subTest(changed=changed[-75:]):
                checks = preflight(changed, self.environ)
                self.assertFalse(checks[0]['ok'])
                self.assertNotIn('secret', repr(checks))
        self.factory.assert_not_called()

    def test_preflight_uses_isolated_production_configuration(self):
        global_config = get_config().to_dict()
        process_env = os.environ.copy()
        payload = build_config(self.values, self.environ)
        checks = preflight(payload, self.environ)
        self.assertEqual(len(checks), 4, checks)
        self.assertTrue(all(item['ok'] for item in checks), checks)
        self.factory.assert_called_once()
        self.assertTrue(self.factory.call_args.kwargs['read_only'])
        self.assertIsNot(self.factory.call_args.kwargs['config'], get_config())
        self.assertEqual(self.factory.call_args.kwargs['config'].get('ldap.login_password'), self.environ['LDAP_LOGIN_PASSWORD'])
        self.adapter.__enter__.assert_called_once()
        self.adapter.probe_base.assert_called_once()
        self.adapter.get_service_account_groups.assert_called_once()
        self.adapter.__exit__.assert_called_once()
        self.assertTrue(self.adapter.read_server_info)
        self.assertEqual(self.adapter.connection_timeout, 10)
        self.assertEqual(self.adapter.response_timeout, 10)
        self.assertEqual(get_config().to_dict(), global_config)
        self.assertEqual(os.environ.copy(), process_env)
        env = deployment_environ({**self.environ, 'PATH': '/path/for/test', 'UNRELATED_SECRET': 'discarded'})
        self.assertEqual(env['APP_ENV'], 'production')
        self.assertNotIn('PATH', env)
        self.assertNotIn('UNRELATED_SECRET', env)

    def test_preflight_checks_strict_service_group_rejection(self):
        self.adapter.get_service_account_groups.return_value = (True, ['cn=admin,ou=groups,dc=example,dc=invalid'])
        self.adapter.extract_group_name.return_value = 'admin'
        checks = preflight(build_config(self.values, self.environ), self.environ)
        self.assertEqual([item['ok'] for item in checks], [True, True, True, False])
        self.assertNotIn('cn=admin', repr(checks))

    def test_primary_read_and_service_group_visibility_are_required(self):
        payload = build_config(self.values, self.environ)
        self.adapter.connection_info.return_value = {'role': 'replica'}
        self.assertEqual([item['ok'] for item in preflight(payload, self.environ)], [True, False])
        self.adapter.probe_base.assert_not_called()
        self.adapter.connection_info.return_value = {'role': 'primary'}
        self.adapter.probe_base.return_value = False
        self.assertEqual([item['ok'] for item in preflight(payload, self.environ)], [True, False])
        self.adapter.get_service_account_groups.assert_not_called()
        self.adapter.probe_base.return_value = True
        self.adapter.get_service_account_groups.return_value = (False, [])
        self.assertEqual([item['ok'] for item in preflight(payload, self.environ)], [True, True, True, False])

    def test_openldap_custom_rule_must_match_a_readable_schema(self):
        self.values['directory'].update(disable_policy='custom', disable_attribute='employeeType', disable_values='inactive, disabled')
        payload = build_config(self.values, self.environ)
        state = yaml.safe_load(payload)['ldap']['openldap']['account_status']
        self.assertEqual(state['disable_detection'], [
            {'attribute': 'employeeType', 'check': 'value', 'mechanism': 'custom', 'disabled_values': ['inactive', 'disabled']},
        ])
        self.adapter.state_attributes = ('pwdAccountLockedTime', 'employeeType')
        checks = preflight(payload, self.environ)
        self.assertEqual([item['ok'] for item in checks], [True, True, False])
        self.assertIn('employeeType', checks[-1]['message'])
        self.adapter.get_service_account_groups.assert_not_called()
        self.adapter.conn.server.schema.attribute_types.add('employeeType')
        self.assertTrue(all(item['ok'] for item in preflight(payload, self.environ)))

    def test_missing_deployment_values_and_unreadable_ca_fail_without_ldap(self):
        payload = build_config(self.values, self.environ)
        checks = preflight(payload, {**self.environ, 'LDAP_LOGIN_PASSWORD': ''})
        self.assertFalse(checks[0]['ok'])
        self.assertIn('LDAP_LOGIN_PASSWORD', checks[0]['message'])
        checks = preflight(payload, {**self.environ, 'LDAP_CA_CERTS_FILE': '/nonexistent/synthetic-ca-name.pem'})
        self.assertFalse(checks[0]['ok'])
        self.assertIn('ca_certs_file', checks[0]['message'])
        self.assertNotIn('synthetic-ca-name', checks[0]['message'])
        self.factory.assert_not_called()
