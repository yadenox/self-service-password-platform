import json
import os
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

import yaml
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from apps.control import config_store, restart
from apps.control.audit_models import AuditEvent
from apps.control.permissions import bootstrap_roles, grant_role
from tests.test_managed_runtime import yaml_config
from utils.audit_logger import AuditPersistenceError
from utils.config import get_config, managed_runtime
from utils.config.django_defaults import BASE_DIR
from utils.config.django_runtime import build_runtime_settings


REQUEST_ID = 'ab12' * 8


def agent_response(state, *, version=0, request_id='', reason=''):
    return {'state': state, 'version': version, 'id': request_id, 'reason': reason, 'mode': 'compose'}


class RestartSocketTests(SimpleTestCase):
    @skipUnless(hasattr(socket, 'AF_UNIX') and os.name == 'posix', 'requires a local Unix socket')
    def test_status_uses_one_line_on_the_explicit_unix_socket(self):
        with TemporaryDirectory(prefix='sspp-socket-') as directory, socket.socket(socket.AF_UNIX) as listener:
            path = str(Path(directory) / 'restart.sock')
            listener.bind(path)
            listener.listen(1)
            listener.settimeout(3)

            def respond():
                client, _ = listener.accept()
                with client, client.makefile('rb') as reader:
                    client.settimeout(3)
                    request = reader.readline(1024)
                    client.sendall(json.dumps(agent_response('idle')).encode() + b'\n')
                    return request

            with ThreadPoolExecutor(max_workers=1) as pool, patch.dict(os.environ, SSPP_RESTART_SOCKET=path):
                received = pool.submit(respond)
                self.assertEqual(restart.status(), agent_response('idle'))
                self.assertEqual(received.result(timeout=3), b'{"action":"status"}\n')

    def test_missing_or_non_absolute_socket_is_unavailable(self):
        with TemporaryDirectory(prefix='sspp-socket-') as directory:
            for path in ('relative.sock', str(Path(directory) / 'absent.sock')):
                with self.subTest(path=path), patch.dict(os.environ, SSPP_RESTART_SOCKET=path):
                    self.assertEqual(restart.status()['reason'], 'socket_unavailable')

    def test_socket_response_rejects_oversize_invalid_untyped_or_multiple_frames(self):
        valid = json.dumps(agent_response('idle')).encode() + b'\n'
        invalid = (
            b'x' * 1025, b'\xff\n', b'', valid + valid, b'{"state":"idle","state":"accepted"}\n',
            json.dumps({**agent_response('idle'), 'reason': 'unsafe value'}).encode() + b'\n',
            json.dumps({**agent_response('idle'), 'version': False}).encode() + b'\n',
            json.dumps({**agent_response('idle'), 'unexpected': 'unsafe value'}).encode() + b'\n',
            json.dumps(agent_response('accepted', version=7, request_id='ABC')).encode() + b'\n',
        )
        with patch.object(restart.socket, 'socket') as constructor:
            client = constructor.return_value.__enter__.return_value
            for frame in invalid:
                with self.subTest(frame=frame[:80]):
                    client.recv.return_value = frame
                    self.assertEqual(restart.status(), restart._result('unavailable', 'invalid_response'))

    def test_restart_timeout_does_not_resubmit_and_busy_preserves_previous_task(self):
        message = {'action': 'restart', 'version': 4, 'id': REQUEST_ID}
        with patch.object(restart.socket, 'socket') as constructor:
            client = constructor.return_value.__enter__.return_value
            client.recv.side_effect = TimeoutError
            self.assertEqual(restart._exchange(message), restart._result(
                'unavailable', 'timeout', request_id=REQUEST_ID, version=4,
            ))
            client.sendall.assert_called_once()
            constructor.assert_called_once()
            client.recv.side_effect = None
            prior = agent_response('busy', reason='in_progress', version=3, request_id='12ab' * 8)
            client.recv.return_value = json.dumps(prior).encode() + b'\n'
            self.assertEqual(restart._exchange(message), prior)
            client.recv.return_value = json.dumps({**prior, 'state': 'accepted'}).encode() + b'\n'
            self.assertEqual(restart._exchange(message)['reason'], 'invalid_response')


class RestartCommandProcessTests(SimpleTestCase):
    def test_agent_can_record_its_failed_preflight_when_publication_cannot_activate(self):
        with TemporaryDirectory(prefix='sspp-restart-command-') as directory:
            root = Path(directory)
            config_file = root / 'app.yaml'
            configuration = yaml_config(root / 'control.sqlite3')
            configuration['control']['managed_config'] = True
            config_file.write_text(yaml.safe_dump(configuration), encoding='utf-8')
            environ = {
                **{key: os.environ[key] for key in ('PATH', 'PYTHONPATH', 'SYSTEMROOT') if key in os.environ},
                'APP_ENV': 'dev', 'APP_CONFIG_FILE': str(config_file), 'DJANGO_SETTINGS_MODULE': 'config.settings',
                'LOG_PATH': str(root), 'PYTHONIOENCODING': 'utf-8',
            }

            def run(*arguments):
                return subprocess.run(
                    [sys.executable, '-B', *arguments], cwd=BASE_DIR, env=environ,
                    capture_output=True, text=True, encoding='utf-8', timeout=20, check=False,
                )

            migrated = run('manage.py', 'migrate', '--noinput', '--verbosity=0')
            self.assertEqual(migrated.returncode, 0, migrated.stderr)
            corrupt_payload = 'synthetic-invalid-publication-ciphertext'
            seed = run('-c', (
                'import django; django.setup(); '
                'from uuid import uuid4; from apps.control.config_models import ManagedConfigVersion; '
                'from apps.control.audit_models import AuditEvent; '
                f'ManagedConfigVersion.objects.create(version=1, previous_version=0, encrypted_overrides={corrupt_payload!r}); '
                'AuditEvent.objects.create(event_id=uuid4(), realm="", kind="admin", actor_id="a" * 64, '
                'data={"operation":"managed_config_restart_request", "version":1, "status":"requested", '
                f'"request_id":{REQUEST_ID!r}}})'
            ))
            self.assertEqual(seed.returncode, 0, seed.stderr)
            preflight = run('manage.py', 'console_restart', 'preflight', '1')
            self.assertEqual(preflight.returncode, 1)
            self.assertIn('目标版本未通过启动校验', preflight.stderr)
            self.assertNotIn(corrupt_payload, preflight.stdout + preflight.stderr)
            finish = run('manage.py', 'console_restart', 'finish', '1', REQUEST_ID, 'failed')
            self.assertEqual(finish.returncode, 0, finish.stderr)
            self.assertIn('已记录重启结果', finish.stdout)


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
class ManagedRestartTests(TestCase):
    def setUp(self):
        config = get_config()
        data = deepcopy(config.to_dict())
        data['control'] = {'enabled': True, 'managed_config': True,
                           'database': {'engine': 'sqlite', 'name': 'unused-restart-test.sqlite3'}}
        self.enterContext(patch.object(config, '_config', data))
        self.enterContext(patch.dict(os.environ, {'APP_ENV': 'dev', 'SSPP_MANAGED_CONFIG': '1'}))
        self.enterContext(patch.multiple(managed_runtime, _yaml_config=None, _yaml_settings=None, _running_version=None))
        managed_runtime.capture_yaml_baseline(config, build_runtime_settings(config, os.environ))
        bootstrap_roles()
        self.user = get_user_model().objects.create_user('restart-system')
        grant_role(self.user, 'system')
        self.request = RequestFactory().post('/console/settings/restart/')
        self.request.user = self.user
        self.version = self.publish(0)

    def publish(self, current_version):
        state = config_store.save_draft(
            self.user, {'app.title': f'Version {current_version + 1}'}, expected_version=current_version,
        )
        return config_store.publish(self.user, expected_version=current_version, draft_token=state['draft']['token'])

    def accept(self, message):
        self.assertTrue(AuditEvent.objects.filter(
            kind='admin', realm='', data__request_id=message['id'], data__version=self.version,
            data__operation='managed_config_restart_request', data__status='requested',
        ).exists())
        return agent_response('accepted', version=message['version'], request_id=message['id'])

    def test_auth_stale_target_already_running_and_invalid_configuration_are_denied(self):
        user = get_user_model().objects.create_user('restart-unprivileged', is_superuser=True)
        with patch.object(restart, '_exchange') as exchange:
            self.request.user = user
            self.assertEqual(restart.request_restart(self.request, self.version)['reason'], 'forbidden')
            self.request.user = self.user
            self.assertEqual(restart.request_restart(self.request, self.version + 1)['reason'], 'version_conflict')
            self.assertEqual(restart.request_restart(self.request, True)['reason'], 'version_conflict')
            with patch.object(managed_runtime, '_running_version', self.version):
                self.assertEqual(restart.request_restart(self.request, self.version)['reason'], 'nothing_pending')
            with patch.object(config_store, 'get_published_configuration', return_value=config_store.PublishedConfig(
                self.version, {'password_policy.min_length': 255, 'password_policy.max_length': 8},
            )):
                self.assertEqual(restart.request_restart(self.request, self.version)['reason'], 'invalid_config')
            self.request.console_is_directory = True
            with patch.object(restart, 'directory_console_roles', return_value=None):
                self.assertEqual(restart.request_restart(self.request, self.version)['reason'], 'forbidden')
            exchange.assert_not_called()

    def test_audit_failure_blocks_socket_and_acceptance_keeps_the_actor_digest(self):
        with patch.object(config_store, '_audit', side_effect=AuditPersistenceError), patch.object(restart, '_exchange') as send:
            self.assertEqual(restart.request_restart(self.request, self.version)['reason'], 'audit_failed')
            send.assert_not_called()
        with patch.object(restart, '_exchange', side_effect=self.accept) as send:
            result = restart.request_restart(self.request, self.version)
        self.assertEqual(result['state'], 'accepted')
        send.assert_called_once_with({'action': 'restart', 'id': result['id'], 'version': self.version})
        audit = AuditEvent.objects.get(data__request_id=result['id'])
        self.assertEqual(audit.actor_id, config_store._actor_id(self.user))
        self.assertNotIn(self.user.username, repr(audit.data))

    def test_publication_changed_after_audit_is_rechecked_under_write_lock(self):
        audit = restart._audit_request

        def republish(actor, version, request_id):
            audit(actor, version, request_id)
            self.publish(version)

        with patch.object(restart, '_audit_request', side_effect=republish), patch.object(restart, '_exchange') as send:
            result = restart.request_restart(self.request, self.version)
        self.assertEqual(result['reason'], 'version_conflict')
        send.assert_not_called()

    def test_preflight_and_finish_commands_only_write_a_matching_final_result(self):
        output = StringIO()
        with patch.object(restart, '_exchange') as send:
            start_count = AuditEvent.objects.count()
            call_command('console_restart', 'preflight', str(self.version), stdout=output)
            self.assertIn('已通过启动校验', output.getvalue())
            self.assertEqual(AuditEvent.objects.count(), start_count)
            with self.assertRaisesMessage(CommandError, '找不到对应的重启请求审计'):
                call_command('console_restart', 'finish', str(self.version), REQUEST_ID, 'succeeded')
            send.assert_not_called()
        with patch.object(restart, '_exchange', side_effect=self.accept):
            result = restart.request_restart(self.request, self.version)
        request_id = result['id']
        for _ in range(2):
            call_command('console_restart', 'finish', str(self.version), request_id, 'failed', stdout=output)
        events = AuditEvent.objects.filter(data__request_id=request_id, data__operation='managed_config_restart_finish')
        self.assertEqual(events.count(), 1)
        self.assertEqual(events.get().data['status'], 'failure')
        with self.assertRaisesMessage(CommandError, '已记录不同的重启结果'):
            call_command('console_restart', 'finish', str(self.version), request_id, 'succeeded')
        self.publish(self.version)
        with self.assertRaisesMessage(CommandError, '目标版本已变化'):
            call_command('console_restart', 'finish', str(self.version), request_id, 'failed')
