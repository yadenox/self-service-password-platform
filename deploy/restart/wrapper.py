"""Run the four restart steps for a host-managed SSPP deployment."""

import argparse
import http.client
import json
import re
import subprocess
import sys
import time
from pathlib import Path


APP_SERVICE = 'password-self-service'
SCHEDULER_SERVICE = 'expiry-scheduler'
DOCKER = ['/usr/bin/docker', '--host', 'unix:///var/run/docker.sock']
SYSTEMCTL = '/usr/bin/systemctl'
SYSTEMD_RUN = '/usr/bin/systemd-run'
SUBPROCESS_ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'HOME': '/root', 'LC_ALL': 'C'}
MANAGE_TIMEOUTS = {'preflight': 25, 'confirm_scheduler': 8, 'finish': 12}
HEALTH_WINDOW = 100


def run(args, *, timeout, capture=False, cwd=None):
    return subprocess.run(
        args, cwd=cwd, env=SUBPROCESS_ENV, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, check=True, text=True, timeout=timeout,
    ).stdout


def trusted_path(value, *, directory=False):
    path = Path(value)
    if not path.is_absolute():
        raise ValueError('Deployment paths must be absolute.')
    resolved = path.resolve(strict=True)
    if not (resolved.is_dir() if directory else resolved.is_file()):
        raise ValueError('Invalid deployment path.')
    for component in (resolved, *resolved.parents):
        metadata = component.stat()
        if metadata.st_uid != 0 or metadata.st_mode & 0o022:
            raise ValueError('Deployment paths must be controlled by root.')
    return str(resolved)


class ComposeDeployment:
    def __init__(self, args):
        self.project = trusted_path(args.project_directory, directory=True)
        self.compose = DOCKER + [
            'compose', '--project-directory', self.project,
            '--env-file', trusted_path(args.env_file), '--profile', 'expiry',
        ]
        for path in args.compose_file:
            self.compose.extend(['--file', trusted_path(path)])
        self.version = args.version

    def manage(self, action, payload):
        run(
            self.compose + ['exec', '-T', APP_SERVICE, 'python', 'manage.py', 'console_restart', action] + payload,
            cwd=self.project, timeout=MANAGE_TIMEOUTS[action],
        )

    def restart(self):
        active = run(
            self.compose + ['ps', '--status', 'running', '--format', '{{.Service}}'],
            cwd=self.project, timeout=8, capture=True,
        ).splitlines()
        services = [APP_SERVICE]
        if SCHEDULER_SERVICE in active:
            services.append(SCHEDULER_SERVICE)
        run(self.compose + ['restart', '--no-deps'] + services, cwd=self.project, timeout=75)

    def healthy(self):
        containers = run(
            self.compose + ['ps', '--all', '--quiet', APP_SERVICE],
            cwd=self.project, timeout=6, capture=True,
        ).splitlines()
        if not containers or any(not re.fullmatch(r'[0-9a-f]{64}', item) for item in containers):
            return False
        status = run(DOCKER + [
            'inspect', '--type', 'container', '--format',
            '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}',
        ] + containers, timeout=6, capture=True).splitlines()
        if status != ['running healthy'] * len(containers):
            return False
        services = run(
            self.compose + ['ps', '--all', '--no-trunc', '--format', '{{.Service}} {{.State}} {{.ExitCode}} {{.ID}}'],
            cwd=self.project, timeout=6, capture=True,
        ).splitlines()
        running = []
        for service, _, detail in (line.partition(' ') for line in services):
            if service != SCHEDULER_SERVICE:
                continue
            fields = detail.split()
            if len(fields) != 3 or not re.fullmatch(r'[0-9a-f]{64}', fields[2]):
                return False
            state, exit_code, container = fields
            if exit_code != '0' or state not in ('running', 'created', 'exited'):
                return False
            if state == 'running':
                running.append(container)
        if running:
            starts = run(DOCKER + [
                'inspect', '--type', 'container', '--format', '{{.State.StartedAt}}', *running,
            ], timeout=6, capture=True).splitlines()
            if len(starts) != len(running):
                return False
            evidence = [argument for stamp in starts for argument in ('--started-after', stamp)]
            self.manage('confirm_scheduler', [self.version, 'compose', *evidence])
        return True


class SystemdDeployment:
    def __init__(self, args):
        import grp
        import pwd

        for unit in (args.app_unit, args.scheduler_unit):
            if unit is not None and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@-]*\.service', unit):
                raise ValueError('Invalid systemd service name.')
        if args.app_unit == args.scheduler_unit:
            raise ValueError('Application and scheduler units must differ.')
        self.user = pwd.getpwnam(args.user)
        self.group = grp.getgrnam(args.group)
        if not self.user.pw_uid or not self.user.pw_gid or not self.group.gr_gid:
            raise ValueError('An unprivileged application account is required.')
        self.project = trusted_path(args.working_directory, directory=True)
        self.env_file = trusted_path(args.env_file)
        # Preserve the virtual environment's executable path, which may be a symlink.
        trusted_path(args.python)
        trusted_path(str(Path(args.python).parent), directory=True)
        self.args = args

    def manage(self, action, payload):
        timeout = MANAGE_TIMEOUTS[action]
        run([
            SYSTEMD_RUN, '--wait', '--pipe', '--collect', '--quiet', '--no-ask-password',
            '--uid={}'.format(self.user.pw_uid), '--gid={}'.format(self.group.gr_gid),
            '--property=WorkingDirectory=' + self.project,
            '--property=EnvironmentFile=' + self.env_file,
            '--property=NoNewPrivileges=yes', '--property=CapabilityBoundingSet=',
            '--property=PrivateTmp=yes',
            '--property=RuntimeMaxSec={}s'.format(timeout - 2),
            '--setenv=SSPP_DEPLOYMENT_KIND=systemd', '--setenv=DJANGO_SETTINGS_MODULE=config.settings',
            '--', self.args.python, 'manage.py', 'console_restart', action,
        ] + payload, timeout=timeout)

    def restart(self):
        units = [self.args.app_unit]
        if self.args.scheduler_unit:
            state = run([
                SYSTEMCTL, 'show', '--property=ActiveState', '--value', '--', self.args.scheduler_unit,
            ], timeout=8, capture=True).strip()
            if state == 'active':
                units.append(self.args.scheduler_unit)
        run([SYSTEMCTL, 'restart', '--'] + units, timeout=75)

    def healthy(self):
        run([SYSTEMCTL, 'is-active', '--quiet', '--', self.args.app_unit], timeout=5)
        connection = http.client.HTTPConnection('127.0.0.1', self.args.health_port, timeout=3)
        try:
            connection.request('GET', '/healthz', headers={
                'Host': self.args.health_host, 'X-Forwarded-Proto': self.args.health_scheme,
            })
            response = connection.getresponse()
            if response.status != 200 or json.loads(response.read(1024)) != {'status': 'ok'}:
                return False
        except (OSError, http.client.HTTPException, ValueError):
            return False
        finally:
            connection.close()
        if self.args.scheduler_unit:
            state = run([
                SYSTEMCTL, 'show', '--property=ActiveState', '--value', '--', self.args.scheduler_unit,
            ], timeout=5, capture=True).strip()
            if state == 'active':
                invocation_id = run([
                    SYSTEMCTL, 'show', '--property=InvocationID', '--value', '--', self.args.scheduler_unit,
                ], timeout=5, capture=True).strip()
                if not re.fullmatch(r'[0-9a-f]{32}', invocation_id):
                    return False
                self.manage('confirm_scheduler', [self.args.version, 'systemd', '--invocation-id', invocation_id])
            elif state != 'inactive':
                return False
        return True


def wait_healthy(deployment):
    deadline = time.monotonic() + HEALTH_WINDOW
    while time.monotonic() < deadline:
        try:
            if deployment.healthy():
                return True
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            pass
        time.sleep(2)
    return False


def parse_args(argv):
    parser = argparse.ArgumentParser()
    modes = parser.add_subparsers(dest='mode', required=True)
    compose = modes.add_parser('compose')
    compose.add_argument('--project-directory', required=True)
    compose.add_argument('--compose-file', action='append', default=[])
    systemd = modes.add_parser('systemd')
    systemd.add_argument('--app-unit', required=True)
    systemd.add_argument('--scheduler-unit')
    systemd.add_argument('--working-directory', required=True)
    systemd.add_argument('--python', required=True)
    systemd.add_argument('--user', required=True)
    systemd.add_argument('--group', required=True)
    systemd.add_argument('--health-host', required=True)
    systemd.add_argument('--health-port', type=int, default=9000)
    systemd.add_argument('--health-scheme', choices=('http', 'https'), default='https')
    for mode in (compose, systemd):
        mode.add_argument('--env-file', required=True)
        mode.add_argument('action', choices=('preflight', 'restart', 'health', 'finish'))
        mode.add_argument('version')
        mode.add_argument('completion', nargs='*')
    args = parser.parse_args(argv)
    if args.mode == 'systemd' and not 1 <= args.health_port <= 65535:
        parser.error('Invalid health port.')
    if args.action in ('restart', 'health') and args.version == '0' and not args.completion:
        return args
    if not re.fullmatch(r'[1-9][0-9]{0,18}', args.version) or int(args.version) > 2**63 - 1:
        parser.error('Invalid configuration version.')
    if args.action == 'finish':
        if (len(args.completion) != 2 or not re.fullmatch(r'[0-9a-f]{32}', args.completion[0])
                or args.completion[1] not in ('succeeded', 'failed')):
            parser.error('A valid restart ID and final state are required.')
    elif args.completion:
        parser.error('This action takes only a version.')
    return args


def main(argv=None):
    args = parse_args(argv)
    try:
        deployment = ComposeDeployment(args) if args.mode == 'compose' else SystemdDeployment(args)
        if args.action == 'restart':
            deployment.restart()
        elif args.action == 'health':
            return 0 if wait_healthy(deployment) else 1
        else:
            deployment.manage(args.action, [args.version] + args.completion)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError):
        print('SSPP restart step failed: {}'.format(args.action), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
