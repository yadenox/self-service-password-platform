import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from apps.setup import bootstrap


YAML = 'app:\n  secret_key: "${DJANGO_SECRET_KEY}"\n'
ADMINISTRATOR = 'setup.manager'
PASSWORD = 'Fixture_Corner-4-curry!'
ACTIVATION = 'fixture-activation-' + 'A' * 24
DEPLOYMENT_ENV = {
    'DJANGO_SECRET_KEY': 'synthetic-application-key',
    'LDAP_LOGIN_PASSWORD': 'synthetic-directory-credential',
    'SSPP_DB_PASSWORD': 'synthetic-database-credential',
}


class BootstrapTransportTests(SimpleTestCase):
    def test_credentials_are_only_in_private_standard_input(self):
        with (
            patch.dict(os.environ, {'PYTHONPATH': 'untrusted', 'LDAP_LOGIN_PASSWORD': 'do-not-inherit'}),
            patch('apps.setup.wizard.deployment_environ', return_value=DEPLOYMENT_ENV),
            patch('apps.setup.bootstrap.subprocess.run', return_value=SimpleNamespace(
                returncode=0, stdout=ACTIVATION.encode(),
            )) as execute,
        ):
            activation = bootstrap.run_bootstrap(YAML, ADMINISTRATOR, PASSWORD, DEPLOYMENT_ENV)
        self.assertEqual(activation, ACTIVATION)
        execute.assert_called_once()
        command = execute.call_args.args[0]
        options = execute.call_args.kwargs
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(command[-3:], ['-m', 'apps.setup.bootstrap', '--worker'])
        self.assertEqual(options['cwd'], bootstrap._PROJECT_DIR)
        self.assertNotIn('PYTHONPATH', options['env'])
        self.assertNotIn('LDAP_LOGIN_PASSWORD', options['env'])
        for private in [ADMINISTRATOR, PASSWORD, *DEPLOYMENT_ENV.values()]:
            self.assertNotIn(private, str(command))
            self.assertNotIn(private, str(options['env']))
        self.assertEqual(json.loads(options['input']), {
            'config_yaml': YAML, 'administrator': ADMINISTRATOR, 'password': PASSWORD,
            'environ': DEPLOYMENT_ENV,
        })
        self.assertEqual(options['stdout'], subprocess.PIPE)
        self.assertEqual(options['stderr'], subprocess.DEVNULL)

    def test_invalid_password_does_not_launch_worker(self):
        with patch('apps.setup.bootstrap.subprocess.run') as execute:
            with self.assertRaises(bootstrap.BootstrapError) as error:
                bootstrap.run_bootstrap(YAML, ADMINISTRATOR, 'short', {})
        execute.assert_not_called()
        self.assertEqual(error.exception.code, 'INVALID_PASSWORD')

    def test_real_worker_rejects_non_configuration_yaml_before_contacting_services(self):
        with self.assertRaises(bootstrap.BootstrapError) as error:
            bootstrap.run_bootstrap('[]', ADMINISTRATOR, PASSWORD, {})
        self.assertEqual(error.exception.code, 'PREFLIGHT_FAILED')

    def test_timeout_or_unexpected_exit_cannot_escape_fixed_error_messages(self):
        with patch('apps.setup.wizard.deployment_environ', return_value={}):
            for options in (
                {'side_effect': subprocess.TimeoutExpired([PASSWORD], 10, output=PASSWORD)},
                {'return_value': SimpleNamespace(returncode=198)},
                {'return_value': SimpleNamespace(returncode=0, stdout=PASSWORD.encode())},
                {'return_value': SimpleNamespace(returncode=23)},
            ):
                with self.subTest(mode=tuple(options)), patch('apps.setup.bootstrap.subprocess.run', **options) as execute:
                    with self.assertRaises(bootstrap.BootstrapError) as error:
                        bootstrap.run_bootstrap(YAML, ADMINISTRATOR, PASSWORD, {})
                    self.assertNotIn(PASSWORD, str(error.exception))
                    self.assertEqual(
                        error.exception.code,
                        'ALREADY_INITIALIZED' if getattr(options.get('return_value'), 'returncode', None) == 23
                        else 'UNKNOWN_RESULT',
                    )
                    execute.assert_called_once()

    def test_worker_suppresses_diagnostics_and_uses_only_exit_status(self):
        def emit_then_fail(_):
            print(PASSWORD)
            print(PASSWORD, file=sys.stderr)
            raise RuntimeError(PASSWORD)

        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            redirect_stdout(stdout), redirect_stderr(stderr),
            patch('sys.stdin', SimpleNamespace(buffer=io.BytesIO(b'{}'))),
            patch('apps.setup.bootstrap.os.umask'),
            patch('apps.setup.bootstrap._private_result_pipe', return_value=True),
            patch('apps.setup.bootstrap._apply_setup', side_effect=emit_then_fail),
        ):
            result = bootstrap._worker()
        self.assertEqual(result, 26)
        self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(stderr.getvalue(), '')

    def test_worker_emits_only_the_activation_code_on_a_private_pipe(self):
        def initialize(_):
            print(PASSWORD)
            return ACTIVATION

        stdout = io.StringIO()
        with (
            redirect_stdout(stdout),
            patch('sys.stdin', SimpleNamespace(buffer=io.BytesIO(b'{}'))),
            patch('apps.setup.bootstrap.os.umask'),
            patch('apps.setup.bootstrap._private_result_pipe', return_value=True),
            patch('apps.setup.bootstrap._apply_setup', side_effect=initialize),
        ):
            self.assertEqual(bootstrap._worker(), 0)
        self.assertEqual(stdout.getvalue(), ACTIVATION)

    def test_failing_preflight_does_not_configure_app_or_access_database(self):
        with (
            patch('apps.setup.wizard.deployment_environ', return_value=DEPLOYMENT_ENV),
            patch('apps.setup.wizard.preflight', return_value=[{'ok': True}, {'ok': False}]) as preflight,
            patch.object(bootstrap, '_configure_application') as configure,
            patch.object(bootstrap, '_initialize_database') as initialize,
        ):
            with self.assertRaises(bootstrap.BootstrapError) as error:
                bootstrap._apply_setup({
                    'config_yaml': YAML, 'administrator': ADMINISTRATOR, 'password': PASSWORD, 'environ': DEPLOYMENT_ENV,
                })
        self.assertEqual(error.exception.code, 'PREFLIGHT_FAILED')
        preflight.assert_called_once_with(YAML, DEPLOYMENT_ENV)
        configure.assert_not_called()
        initialize.assert_not_called()

    def test_app_settings_receive_production_runtime_and_private_yaml(self):
        written_paths = []

        def load(path, environ):
            written_paths.append(path)
            self.assertEqual(path.read_text(encoding='utf-8'), YAML)
            self.assertEqual(environ, {**DEPLOYMENT_ENV, 'APP_ENV': 'dev'})
            if os.name == 'posix':
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            return 'synthetic-config'

        with (
            patch('utils.config.init_config', side_effect=load),
            patch('utils.config.django_runtime.build_runtime_settings', return_value={
                'CONTROL_ENABLED': True, 'DEBUG': False,
            }) as runtime,
            patch('django.conf.LazySettings.configure') as configure,
            patch('django.setup') as django_setup,
        ):
            bootstrap._configure_application(YAML, {**DEPLOYMENT_ENV, 'APP_ENV': 'dev'})
        runtime.assert_called_once_with('synthetic-config', {
            **DEPLOYMENT_ENV, 'APP_ENV': 'prod', 'SSPP_MANAGED_CONFIG': '0',
        })
        configure.assert_called_once()
        django_setup.assert_called_once()
        self.assertTrue(written_paths)
        self.assertFalse(written_paths[0].exists())


_DATABASE_DRIVER = """
import json
import sys
from unittest.mock import patch

import django
from django.conf import settings
from tests import settings as offline

payload = json.load(sys.stdin)
defaults = {key: value for key, value in vars(offline).items() if key.isupper()}
settings.configure(**(defaults | {
    'CONTROL_ENABLED': True,
    'DATABASES': {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': payload['database']}},
}))
django.setup()

from django.contrib.auth import get_user_model
from django.db import connections
from apps.control.config_models import BootstrapState
from apps.control.mfa_models import ConsoleMFA
from apps.control.permissions import roles_for
from apps.setup import bootstrap

def install(username):
    try:
        user = bootstrap._checked_user(username, payload['password'])
        if payload['mode'] == 'rollback':
            with patch('apps.control.permissions.grant_role', side_effect=RuntimeError(payload['password'])):
                bootstrap._initialize_database(user)
        elif payload['mode'] == 'activation-rollback':
            with patch('apps.control.mfa.issue_console_activation', side_effect=RuntimeError):
                bootstrap._initialize_database(user)
        else:
            bootstrap._initialize_database(user)
    except bootstrap.BootstrapError as error:
        return error.code
    return 'success'

first = install(payload['administrator'])
if first in ('success', 'DATABASE_FAILED') and payload['mode'] != 'locked':
    tables = connections['default'].introspection.table_names()
    users = list(get_user_model().objects.all())
    result = {
        'first': first,
        'second': install('secondary.manager'),
        'marker': list(BootstrapState.objects.values_list('pk', flat=True)),
        'activation_digests': list(ConsoleMFA.objects.exclude(activation_digest='').values_list('user__username', flat=True)),
        'users': [{
            'username': user.get_username(),
            'system': roles_for(user)[0],
            'superuser': user.is_superuser,
            'staff': user.is_staff,
            'password_matches': user.check_password(payload['password']),
            'password_stored_plaintext': user.password == payload['password'],
        } for user in users],
    }
else:
    result = {'first': first}
print(json.dumps(result))
"""

_PREFLIGHT_DRIVER = """
import json
import sys
from unittest.mock import MagicMock, patch

from apps.setup import bootstrap, wizard

payload = json.load(sys.stdin)
environ = {
    'DJANGO_SECRET_KEY': 'fixture-only-3C83F48AB45ABE21E31B5FC9D050433536E075011B6D',
    'LDAP_LOGIN_USER': 'cn=service,dc=example,dc=invalid',
    'LDAP_LOGIN_PASSWORD': 'local-fixture-directory-credential',
    'SSPP_DB_NAME': payload['database'],
}
config_yaml = wizard.build_config({
    'site': {'home_url': 'https://password.example.invalid'},
    'directory': {
        'ldap_type': 'ad', 'host': 'directory.example.invalid', 'domain': 'example.invalid',
        'base_dn': 'ou=staff,dc=example,dc=invalid', 'disable_policy': 'shadow_expire',
    },
    'authentication': {'directory_login': True},
}, environ)
adapter = MagicMock(connection_timeout=4, response_timeout=4)
adapter.__enter__.return_value = adapter
adapter.connection_info.return_value = {'role': 'primary'}
adapter.probe_base.return_value = True
adapter.username_attr = 'uid'
adapter.stable_id_attr = 'entryUUID'
adapter.state_attributes = ('shadowExpire', 'pwdAccountLockedTime')
adapter.search_attributes = ('uid', 'mail', 'cn', 'displayName')
adapter.expiry_attributes = ('pwdChangedTime', 'pwdPolicySubentry', 'pwdReset')
adapter.member_of_attr = 'memberOf'
adapter.conn.server.schema.attribute_types = {
    adapter.stable_id_attr, adapter.member_of_attr, *adapter.state_attributes,
    *adapter.search_attributes, *adapter.expiry_attributes,
}
with (
    patch('apps.setup.wizard.LDAPFactory.create_adapter', return_value=adapter) as factory,
    patch('apps.setup.wizard.LDAPSecurityValidator') as validator,
):
    validator.return_value.validate_service_account.return_value = (True, '')
    activation = bootstrap._apply_setup({
        'config_yaml': config_yaml, 'administrator': payload['administrator'],
        'password': payload['password'], 'environ': environ,
    })

from django.conf import settings
from django.contrib.auth import get_user_model
from apps.control.config_models import BootstrapState
from apps.control.mfa_models import ConsoleMFA
from apps.control.permissions import roles_for

user = get_user_model().objects.get()
print(json.dumps({
    'strict_bind': factory.call_count == 1 and factory.call_args.kwargs.get('read_only') is True
        and validator.return_value.validate_service_account.call_count == 1 and adapter.probe_base.call_count == 1,
    'production': settings.SESSION_COOKIE_SECURE and not settings.DEBUG,
    'system': roles_for(user)[0],
    'marker': BootstrapState.objects.filter(pk=1).exists(),
    'activation': len(activation) == 43 and activation != ConsoleMFA.objects.get(user=user).activation_digest,
    'managed_disabled_during_bootstrap': not settings.SSPP_MANAGED_CONFIG,
}))
"""


class BootstrapDatabaseTests(SimpleTestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory(prefix='sspp-bootstrap-test-'))
        self.database = Path(self.directory) / 'console.sqlite3'

    def initialize(self, mode='normal'):
        process = subprocess.run(
            [sys.executable, '-B', '-c', _DATABASE_DRIVER],
            cwd=bootstrap._PROJECT_DIR, input=json.dumps({
                'database': str(self.database), 'administrator': ADMINISTRATOR,
                'password': PASSWORD, 'mode': mode,
            }),
            text=True, capture_output=True, timeout=30, check=True,
        )
        return json.loads(process.stdout.strip())

    def test_empty_database_creates_only_local_system_admin_and_persistent_marker(self):
        result = self.initialize()
        self.assertEqual(result['first'], 'success')
        self.assertEqual(result['second'], 'ALREADY_INITIALIZED')
        self.assertEqual(result['marker'], [1])
        self.assertEqual(result['activation_digests'], [ADMINISTRATOR])
        self.assertEqual(result['users'], [{
            'username': ADMINISTRATOR, 'system': True, 'superuser': False, 'staff': False,
            'password_matches': True, 'password_stored_plaintext': False,
        }])

    def test_existing_database_is_never_migrated_or_modified(self):
        with sqlite3.connect(self.database) as connection:
            connection.execute('CREATE TABLE existing_deployment (id INTEGER PRIMARY KEY)')
            connection.execute('INSERT INTO existing_deployment VALUES (1)')
        self.assertEqual(self.initialize(), {'first': 'ALREADY_INITIALIZED'})
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(), [
                ('existing_deployment',),
            ])
            self.assertEqual(connection.execute('SELECT id FROM existing_deployment').fetchall(), [(1,)])

    def test_failure_to_grant_role_rolls_back_user_and_marker(self):
        result = self.initialize(mode='rollback')
        self.assertEqual(result['first'], 'DATABASE_FAILED')
        self.assertEqual(result['second'], 'ALREADY_INITIALIZED')
        self.assertEqual(result['marker'], [])
        self.assertEqual(result['users'], [])

    def test_failure_to_issue_activation_rolls_back_user_and_marker(self):
        result = self.initialize(mode='activation-rollback')
        self.assertEqual(result['first'], 'DATABASE_FAILED')
        self.assertEqual(result['second'], 'ALREADY_INITIALIZED')
        self.assertEqual(result['marker'], [])
        self.assertEqual(result['activation_digests'], [])
        self.assertEqual(result['users'], [])

    def test_sqlite_lock_excludes_second_process_before_database_access(self):
        with bootstrap._sqlite_lock(self.database):
            self.assertEqual(self.initialize(mode='locked'), {'first': 'SETUP_IN_PROGRESS'})
            self.assertFalse(self.database.exists())
        self.assertFalse(self.database.with_name(self.database.name + bootstrap._SQLITE_LOCK_SUFFIX).exists())

    def test_postgres_bootstrap_requires_exclusive_advisory_lock(self):
        connection = MagicMock(vendor='postgresql')
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (False,)
        with self.assertRaises(bootstrap.BootstrapError) as error, bootstrap._database_lock(connection):
            self.fail('初始化期间不能获得第二把数据库锁')
        self.assertEqual(error.exception.code, 'SETUP_IN_PROGRESS')
        cursor.execute.assert_called_once_with('SELECT pg_try_advisory_lock(%s)', [bootstrap._POSTGRES_LOCK_ID])
        cursor.fetchone.return_value = (True,)
        with bootstrap._database_lock(connection):
            connection.close.assert_not_called()
        connection.close.assert_called_once()

    def test_generated_config_runs_production_bootstrap_with_read_only_directory_stub(self):
        process = subprocess.run(
            [sys.executable, '-B', '-c', _PREFLIGHT_DRIVER],
            cwd=bootstrap._PROJECT_DIR, input=json.dumps({
                'database': str(self.database), 'administrator': ADMINISTRATOR, 'password': PASSWORD,
            }),
            text=True, capture_output=True, timeout=30, check=True,
        )
        self.assertEqual(json.loads(process.stdout.strip()), {
            'strict_bind': True, 'production': True, 'system': True, 'marker': True,
            'activation': True, 'managed_disabled_during_bootstrap': True,
        })
