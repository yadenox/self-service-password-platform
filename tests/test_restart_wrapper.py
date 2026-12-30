import contextlib
import io
import json
import subprocess
from configparser import ConfigParser
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock

import yaml

from deploy.restart import wrapper


COMPOSE = [
    'compose', '--project-directory', '/opt/sspp-dev', '--env-file', '/opt/sspp-dev/.env',
]
SYSTEMD = [
    'systemd', '--app-unit', 'sspp-app.service', '--scheduler-unit', 'sspp-expiry.service',
    '--working-directory', '/opt/sspp/app', '--env-file', '/etc/sspp/app.env',
    '--python', '/opt/sspp/venv/bin/python', '--user', 'sspp', '--group', 'sspp',
    '--health-host', 'pwd.example.test', '--health-port', '9000',
]
RESTART_ID = 'a' * 32


class ComposeRestartTests(TestCase):
    def setUp(self):
        patcher = mock.patch.object(wrapper, 'trusted_path', side_effect=lambda path, **kwargs: path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.prefix = wrapper.DOCKER + COMPOSE + ['--profile', 'expiry']

    def test_manage_uses_fixed_project_app_and_management_command(self):
        with mock.patch.object(wrapper, 'run') as run:
            self.assertEqual(wrapper.main(COMPOSE + ['preflight', '12']), 0)
            self.assertEqual(wrapper.main(COMPOSE + ['finish', '12', RESTART_ID, 'succeeded']), 0)
        command = self.prefix + ['exec', '-T', 'password-self-service', 'python', 'manage.py', 'console_restart']
        self.assertEqual(run.call_args_list, [
            mock.call(command + ['preflight', '12'], cwd='/opt/sspp-dev', timeout=25),
            mock.call(command + ['finish', '12', RESTART_ID, 'succeeded'], cwd='/opt/sspp-dev', timeout=12),
        ])

    def test_restart_targets_only_app_and_running_scheduler(self):
        for active, expected in (
            ('password-self-service\npassword-self-openresty\nredis\n', ['password-self-service']),
            ('password-self-service\nexpiry-scheduler\nredis\n', ['password-self-service', 'expiry-scheduler']),
        ):
            with self.subTest(expected=expected), mock.patch.object(wrapper, 'run', side_effect=[active, None]) as run:
                self.assertEqual(wrapper.main(COMPOSE + ['restart', '12']), 0)
                self.assertEqual(run.call_args_list, [
                    mock.call(self.prefix + ['ps', '--status', 'running', '--format', '{{.Service}}'],
                              cwd='/opt/sspp-dev', timeout=8, capture=True),
                    mock.call(self.prefix + ['restart', '--no-deps'] + expected, cwd='/opt/sspp-dev', timeout=75),
                ])

    def test_explicit_compose_paths_keep_operator_order(self):
        deploy = wrapper.ComposeDeployment(wrapper.parse_args(COMPOSE + [
            '--compose-file', '/opt/sspp-dev/release/docker-compose.yaml',
            '--compose-file', '/opt/sspp-dev/compose.dev.yaml', 'health', '12',
        ]))
        self.assertEqual(deploy.compose, self.prefix + [
            '--file', '/opt/sspp-dev/release/docker-compose.yaml', '--file', '/opt/sspp-dev/compose.dev.yaml',
        ])

    def test_health_requires_every_application_container_to_be_healthy(self):
        deploy = wrapper.ComposeDeployment(wrapper.parse_args(COMPOSE + ['health', '12']))
        containers = ['a' * 64, 'b' * 64]
        for state, expected in (
            ('running healthy\nrunning healthy\n', True),
            ('running healthy\nrunning starting\n', False),
            ('running healthy\nexited unhealthy\n', False),
            ('running healthy\n', False),
        ):
            outputs = ['\n'.join(containers), state, 'password-self-service running 0\n']
            with self.subTest(state=state), mock.patch.object(wrapper, 'run', side_effect=outputs) as run:
                self.assertIs(deploy.healthy(), expected)
                self.assertEqual(run.call_args_list[0].args[0], self.prefix + ['ps', '--all', '--quiet', 'password-self-service'])
                self.assertEqual(run.call_args_list[1].args[0][-2:], containers)
        with mock.patch.object(wrapper, 'run', return_value='') as run:
            self.assertFalse(deploy.healthy())
            run.assert_called_once()

    def test_web_health_cannot_confirm_an_unhealthy_or_stale_scheduler(self):
        deploy = wrapper.ComposeDeployment(wrapper.parse_args(COMPOSE + ['health', '12']))
        calls = ['a' * 64, 'running healthy\n']
        scheduler = 'b' * 64
        started = '2026-12-28T00:00:42.123456789Z'
        with mock.patch.object(wrapper, 'run', side_effect=calls + [f'expiry-scheduler exited 1 {scheduler}\n']):
            self.assertFalse(deploy.healthy())
        with mock.patch.object(wrapper, 'run', side_effect=calls + [f'expiry-scheduler exited 0 {scheduler}\n']) as run:
            self.assertTrue(deploy.healthy())
            self.assertEqual(run.call_count, 3)
        running = calls + [f'expiry-scheduler running 0 {scheduler}\n', started]
        with mock.patch.object(wrapper, 'run', side_effect=running + [None]) as run:
            self.assertTrue(deploy.healthy())
            self.assertEqual(run.call_args_list[-2].args[0][-2:], ['{{.State.StartedAt}}', scheduler])
            self.assertEqual(run.call_args.args[0][-5:], ['confirm_scheduler', '12', 'compose', '--started-after', started])
        with mock.patch.object(wrapper, 'run', side_effect=running + [subprocess.CalledProcessError(1, 'confirm_scheduler')]), \
                mock.patch.object(wrapper.time, 'monotonic', side_effect=[0, 1, wrapper.HEALTH_WINDOW]), \
                mock.patch.object(wrapper.time, 'sleep'):
            self.assertFalse(wrapper.wait_healthy(deploy))

    def test_compose_socket_mount_is_opt_in_and_only_on_the_application(self):
        root = Path(__file__).resolve().parents[1]
        base = yaml.safe_load((root / 'docker-compose.yaml').read_text(encoding='utf-8'))
        app = base['services']['password-self-service']
        self.assertEqual(app['environment']['SSPP_DEPLOYMENT_KIND'], 'compose')
        self.assertNotIn('SSPP_RESTART_SOCKET', app['environment'])
        override = yaml.safe_load((root / 'deploy/restart/compose.override.yaml').read_text(encoding='utf-8'))
        self.assertEqual(set(override['services']), {'password-self-service'})
        opt_in = override['services']['password-self-service']
        self.assertEqual(opt_in['volumes'], [{
            'type': 'bind', 'source': '/run/sspp-restart', 'target': '/run/sspp-restart',
            'read_only': True, 'bind': {'create_host_path': False},
        }])

    def test_enabled_agent_prepares_socket_directory_before_docker_starts(self):
        root = Path(__file__).resolve().parents[1]
        unit = ConfigParser(interpolation=None)
        unit.read(root / 'deploy/restart/sspp-restart-compose.service', encoding='utf-8')
        self.assertIn('docker.service', unit['Unit']['Before'].split())
        self.assertIn('docker.service', unit['Install']['WantedBy'].split())
        self.assertEqual(unit['Service']['Type'], 'exec')
        self.assertEqual(unit['Service']['RuntimeDirectory'], 'sspp-restart')


class SystemdRestartTests(TestCase):
    def setUp(self):
        patches = (
            mock.patch.object(wrapper, 'trusted_path', side_effect=lambda path, **kwargs: path),
            mock.patch('pwd.getpwnam', return_value=SimpleNamespace(pw_uid=10001, pw_gid=10001)),
            mock.patch('grp.getgrnam', return_value=SimpleNamespace(gr_gid=10001)),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_preflight_and_finish_run_on_unprivileged_systemd_units(self):
        for action, payload in (('preflight', ['12']), ('finish', ['12', RESTART_ID, 'failed'])):
            with self.subTest(action=action), mock.patch.object(wrapper, 'run') as run:
                self.assertEqual(wrapper.main(SYSTEMD + [action] + payload), 0)
                cmd = run.call_args.args[0]
                self.assertEqual(cmd[0], '/usr/bin/systemd-run')
                self.assertIn('--uid=10001', cmd)
                self.assertIn('--gid=10001', cmd)
                self.assertIn('--property=WorkingDirectory=/opt/sspp/app', cmd)
                self.assertIn('--property=EnvironmentFile=/etc/sspp/app.env', cmd)
                self.assertIn('--property=NoNewPrivileges=yes', cmd)
                self.assertEqual(cmd[cmd.index('--') + 1:],
                                 ['/opt/sspp/venv/bin/python', 'manage.py', 'console_restart', action] + payload)

    def test_root_account_cannot_run_management_commands(self):
        with (mock.patch('pwd.getpwnam', return_value=SimpleNamespace(pw_uid=0, pw_gid=0)),
              mock.patch.object(wrapper, 'run') as run, contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(wrapper.main(SYSTEMD + ['preflight', '12']), 1)
        run.assert_not_called()

    def test_restart_only_allowlisted_units(self):
        for state, expected in (('inactive\n', ['sspp-app.service']), ('active\n', ['sspp-app.service', 'sspp-expiry.service'])):
            with self.subTest(state=state), mock.patch.object(wrapper, 'run', side_effect=[state, None]) as run:
                self.assertEqual(wrapper.main(SYSTEMD + ['restart', '12']), 0)
                self.assertEqual(run.call_args_list, [
                    mock.call(['/usr/bin/systemctl', 'show', '--property=ActiveState', '--value', '--', 'sspp-expiry.service'],
                              timeout=8, capture=True),
                    mock.call(['/usr/bin/systemctl', 'restart', '--'] + expected, timeout=75),
                ])

    def test_health_verifies_running_unit_and_loopback_response(self):
        deploy = wrapper.SystemdDeployment(wrapper.parse_args(SYSTEMD + ['health', '12']))
        for http_status, payload, expected in ((200, {'status': 'ok'}, True), (200, {'status': 'error'}, False),
                                                (302, {'status': 'ok'}, False), (503, {'status': 'ok'}, False)):
            with self.subTest(http_status=http_status, payload=payload), mock.patch.object(wrapper, 'run') as run, \
                    mock.patch.object(wrapper.http.client, 'HTTPConnection') as connect:
                connection = connect.return_value
                invocation = 'b' * 32
                run.side_effect = [None, 'active\n', invocation + '\n', None]
                connection.getresponse.return_value.status = http_status
                connection.getresponse.return_value.read.return_value = json.dumps(payload).encode()
                self.assertIs(deploy.healthy(), expected)
                active = ['/usr/bin/systemctl', 'is-active', '--quiet', '--']
                self.assertEqual(run.call_args_list[0], mock.call(active + ['sspp-app.service'], timeout=5))
                if expected:
                    self.assertEqual(run.call_args_list[1], mock.call([
                        '/usr/bin/systemctl', 'show', '--property=ActiveState', '--value', '--', 'sspp-expiry.service',
                    ], timeout=5, capture=True))
                    self.assertEqual(run.call_args_list[2], mock.call([
                        '/usr/bin/systemctl', 'show', '--property=InvocationID', '--value', '--', 'sspp-expiry.service',
                    ], timeout=5, capture=True))
                    self.assertEqual(run.call_args_list[3].args[0][-5:], [
                        'confirm_scheduler', '12', 'systemd', '--invocation-id', invocation,
                    ])
                else:
                    self.assertEqual(run.call_count, 1)
                connect.assert_called_once_with('127.0.0.1', 9000, timeout=3)
                connection.request.assert_called_once_with('GET', '/healthz', headers={
                    'Host': 'pwd.example.test', 'X-Forwarded-Proto': 'https',
                })
                connection.close.assert_called_once()


class RestartWrapperInputTests(TestCase):
    def test_unsupported_actions_and_payloads_exit_before_any_command(self):
        invalid = (
            ['shell', '12'], ['preflight', '0'], ['restart', '9223372036854775808'],
            ['restart', '1;unit'], ['restart', '12', 'redis'], ['finish', '12', 'invalid', 'failed'],
            ['finish', '12', RESTART_ID, 'busy'],
        )
        with mock.patch.object(wrapper, 'run') as run, contextlib.redirect_stderr(io.StringIO()):
            for payload in invalid:
                with self.subTest(payload=payload), self.assertRaises(SystemExit):
                    wrapper.main(COMPOSE + payload)
            run.assert_not_called()

    def test_untrusted_path_modes_rejected(self):
        path = Path('/opt/sspp-dev/.env')
        for owner, flags in ((10001, 0o600), (0, 0o620), (0, 0o606)):
            with self.subTest(owner=owner, flags=flags), mock.patch.object(Path, 'resolve', return_value=path), \
                    mock.patch.object(Path, 'is_file', return_value=True), \
                    mock.patch.object(Path, 'stat', return_value=SimpleNamespace(st_uid=owner, st_mode=flags)):
                with self.assertRaises(ValueError):
                    wrapper.trusted_path(str(path))

    def test_health_retries_transient_error_and_exits_on_timeout(self):
        deployment = mock.Mock()
        deployment.healthy.side_effect = [subprocess.TimeoutExpired('probe', 1), False, True]
        with mock.patch.object(wrapper.time, 'sleep') as sleep:
            self.assertTrue(wrapper.wait_healthy(deployment))
            self.assertEqual(sleep.call_count, 2)
        with mock.patch.object(wrapper.time, 'monotonic', side_effect=[0, wrapper.HEALTH_WINDOW]):
            self.assertFalse(wrapper.wait_healthy(deployment))
