"""Exercise Linux release archives against local Docker and an isolated LDAPS fixture.

Run as an operator of a local Linux Docker daemon. Supply a release archive and the
unpacked OpenLDAP tools used by the other lab tests. Supply a second archive to
exercise upgrade and restore the earlier version with its cutover backup.

    python -B -m tests.lab.linux_package FIRST.tar.gz SECOND.tar.gz --slapd-prefix /path/to/slapd-tools
"""

import argparse
import json
import os
import re
import secrets
import select
import socket
import socketserver
import sqlite3
import ssl
import subprocess
import tarfile
import threading
import time
from base64 import b64decode
from contextlib import ExitStack, closing
from html import unescape
from ipaddress import IPv4Address
from pathlib import Path
from tempfile import TemporaryDirectory

import pyotp
import requests
from ldap3 import NONE, Connection, Server, Tls

from tests.lab.openldap import ADMIN, GROUPS, OPERATOR, PEOPLE, OpenLDAPLab


LDAP_USER = 'package-employee'
DISABLED_USER = 'package-disabled'
ADMIN_USER = 'package-console-admin'
CONSOLE_SYSTEM_ROLE = 'sspp:console:system'
SETUP_URL = 'http://127.0.0.1:8765/'


def run(*argv, env=None, input_text=None, check=True, redact=()):
    result = subprocess.run(
        argv, env=env, input=input_text, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, timeout=150, check=False,
    )
    if check and result.returncode:
        details = result.stderr.strip() or result.stdout.strip()
        for value in redact:
            if value:
                details = details.replace(value, '[redacted]')
        raise RuntimeError(f'{argv[0]} failed ({result.returncode}): {details}')
    return result


def assert_local_docker():
    if os.geteuid() != 0:
        raise RuntimeError('The Linux release installer requires root in the local lab.')
    context = run('docker', 'context', 'show').stdout.strip()
    endpoint = run('docker', 'context', 'inspect', context, '--format', '{{.Endpoints.docker.Host}}').stdout.strip()
    if os.environ.get('DOCKER_HOST') or not endpoint.startswith('unix://'):
        raise RuntimeError('Use a verified local Linux Docker daemon with DOCKER_HOST unset.')


def create_network(stack, project):
    name = f'{project}_default'
    masquerade = 'com.docker.network.bridge.enable_ip_masquerade'
    network = run(
        'docker', 'network', 'create', '--opt', f'{masquerade}=false',
        '--label', f'com.docker.compose.project={project}',
        '--label', 'com.docker.compose.network=default', name,
    ).stdout.strip()
    stack.callback(run, 'docker', 'network', 'rm', network, check=False)
    [details] = json.loads(run('docker', 'network', 'inspect', network).stdout)
    if details['Options'].get(masquerade) != 'false':
        raise RuntimeError('The lab Docker bridge must have masquerading disabled.')
    gateways = [item['Gateway'] for item in details['IPAM']['Config'] if '.' in item.get('Gateway', '')]
    return name, str(IPv4Address(gateways[0]))


def owned_containers(project, *, service=None):
    command = ['docker', 'ps', '-a', '-q', '--filter', f'label=com.docker.compose.project={project}']
    if service:
        command.extend(('--filter', f'label=com.docker.compose.service={service}'))
    return run(*command).stdout.split()


def cleanup_project(project):
    ids = owned_containers(project)
    if ids:
        run('docker', 'rm', '-f', *ids, check=False)


class FixtureDirectory(OpenLDAPLab):
    def __init__(self, stack, prefix, gateway):
        self.gateway = gateway
        super().__init__(stack, prefix, host='127.0.0.1')

    def _make_certificates(self):
        super()._make_certificates()
        extensions = self.path / 'server.ext'
        extensions.write_text(f'subjectAltName=IP:127.0.0.1,IP:{self.gateway}\nextendedKeyUsage=serverAuth\n')
        # ldap3 2.9.1 checks the common name when validating an IP endpoint.
        run(
            'openssl', 'req', '-new', '-key', str(self.path / 'server.key'), '-out', str(self.path / 'server.csr'),
            '-subj', f'/CN={self.gateway}',
        )
        run(
            'openssl', 'x509', '-req', '-in', str(self.path / 'server.csr'), '-CA', str(self.ca),
            '-CAkey', str(self.path / 'ca.key'), '-CAcreateserial', '-out', str(self.path / 'server.pem'),
            '-days', '1', '-extfile', str(extensions),
        )

    def connection(self, dn, password=None, *, auto_bind=True):
        tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=str(self.ca), valid_names=[self.gateway])
        server = Server(self.host, self.port, use_ssl=True, get_info=NONE, connect_timeout=2, tls=tls)
        return Connection(server, user=dn, password=password or self.secrets[dn], auto_bind=auto_bind, receive_timeout=2)


class LoopbackRelay(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, stack, gateway, directory_port):
        self.directory_port = directory_port
        super().__init__((gateway, 0), RelayConnection)
        thread = threading.Thread(target=self.serve_forever, daemon=True)
        thread.start()
        stack.callback(self.close)

    def close(self):
        self.shutdown()
        self.server_close()


class RelayConnection(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.create_connection(('127.0.0.1', self.server.directory_port), timeout=5) as destination:
            peers = {self.request: destination, destination: self.request}
            while ready := select.select(list(peers), [], [], 10)[0]:
                for connection in ready:
                    data = connection.recv(65536)
                    if not data:
                        return
                    peers[connection].sendall(data)


def free_ports(count):
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(count)]
        for listener in sockets:
            listener.bind(('127.0.0.1', 0))
        return [listener.getsockname()[1] for listener in sockets]


def extract_package(archive, destination):
    with tarfile.open(archive, 'r:*') as package:
        package.extractall(destination, filter='data')
    for script in destination.glob('*/install.sh'):
        return script.parent
    if (destination / 'install.sh').is_file():
        return destination
    raise RuntimeError('No install.sh found in the release package.')


def image_id(reference, *, check=True):
    return run('docker', 'image', 'inspect', '--format', '{{.Id}}', '--', reference, check=check).stdout.strip()


def remove_test_tag(reference, expected):
    if image_id(reference, check=False) in expected:
        run('docker', 'image', 'rm', '--', reference, check=False)


def package_release(stack, directory):
    version = (directory / 'VERSION').read_text().strip()
    images = dict(row.split('=', 1) for row in (directory / 'release.env').read_text().splitlines() if row)
    bundled_images = (directory / 'images/sspp-images.tar').is_file()
    identities = {}
    if bundled_images:
        rows = (directory / 'images/identities.env').read_text().splitlines()
        identities = dict(row.split('=', 1) for row in rows)
        identity_fields = {'APP_CONFIG_ID', 'APP_MANIFEST_ID', 'PROXY_CONFIG_ID', 'PROXY_MANIFEST_ID'}
        if len(rows) != len(identity_fields) or set(identities) != identity_fields or any(
            not re.fullmatch(r'sha256:[a-f0-9]{64}', value) for value in identities.values()
        ):
            raise RuntimeError('The offline image identity file is invalid.')
    expected_ids = {}
    for component in ('app', 'proxy'):
        key = f'{component.upper()}_IMAGE'
        reference = images[key]
        if not bundled_images:
            expected_ids[key] = {image_id(reference)}
            continue
        expected_ids[key] = {
            identities[f'{component.upper()}_CONFIG_ID'], identities[f'{component.upper()}_MANIFEST_ID'],
        }
        offline = re.fullmatch(rf'sspp-offline/{component}:[A-Za-z0-9_.-]+-(?:amd64|arm64)-([a-f0-9]{{64}})', reference)
        if offline is None or f'sha256:{offline[1]}' not in expected_ids[key]:
            raise RuntimeError(f'The offline {component} reference does not match its release identities.')
        existing = image_id(reference, check=False)
        if existing and existing not in expected_ids[key]:
            raise RuntimeError(f'The offline {component} tag already identifies a different local image.')
        if not existing:
            stack.callback(remove_test_tag, reference, expected_ids[key])
    return version, images, expected_ids


def csrf(response):
    match = re.search(r'name="csrfmiddlewaretoken"\s+value="([A-Za-z0-9]+)"', response.text)
    if match is None:
        raise RuntimeError(f'Missing CSRF field at {response.url} (HTTP {response.status_code}).')
    return match[1]


def request_post(browser, page, **fields):
    response = browser.post(
        page.url, data={'csrfmiddlewaretoken': csrf(page), **fields},
        headers={'Referer': page.url}, timeout=40,
    )
    return response


def health(browser, origin):
    response = browser.get(f'{origin}/healthz', timeout=8)
    assert response.status_code == 200 and response.json()['status'] == 'ok', response.status_code


def login(browser, origin, path, username, password, destination, **fields):
    page = browser.get(f'{origin}{path}', timeout=8)
    assert page.status_code == 200, page.status_code
    result = request_post(browser, page, username=username, password=password, **fields)
    assert result.status_code == 200 and result.url == f'{origin}{destination}', (result.status_code, result.url)
    return result


def activate_console(browser, origin, password, activation_code):
    activation = login(browser, origin, '/console/login/', ADMIN_USER, password, '/console/mfa/activate/')
    enrollment = request_post(browser, activation, action='start', activation_code=activation_code)
    assert enrollment.status_code == 200, enrollment.status_code
    seed = re.search(r'id="console-mfa-secret"[^>]*>\s*([A-Z2-7]{32})\s*<', enrollment.text)
    assert seed is not None, 'Console enrollment did not show the manual key.'
    confirmed = request_post(browser, enrollment, action='confirm', code=pyotp.TOTP(seed[1]).now())
    assert confirmed.status_code == 200, confirmed.status_code
    listing = re.search(r'id="console-recovery-codes"[^>]*>(.*?)</(?:ul|ol)>', confirmed.text, re.DOTALL)
    assert listing is not None, 'Console enrollment did not show recovery codes.'
    recovery_codes = re.findall(r'<code>\s*([A-F0-9]{4}(?:-[A-F0-9]{4}){4})\s*</code>', listing[1])
    assert recovery_codes, 'Console enrollment did not issue a usable recovery code.'
    home = browser.get(f'{origin}/console/', timeout=8)
    assert home.status_code == 200 and home.url == f'{origin}/console/', (home.status_code, home.url)
    return recovery_codes


def login_console_with_recovery_code(browser, origin, password, recovery_code):
    challenge = login(browser, origin, '/console/login/', ADMIN_USER, password, '/console/mfa/challenge/')
    result = request_post(browser, challenge, code=recovery_code)
    assert result.status_code == 200 and result.url == f'{origin}/console/', (result.status_code, result.url)


def database_rows(path, query):
    with closing(sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True)) as connection:
        return connection.execute(query).fetchall()


def fixture_credentials(workspace, ldap, origin, http_port, https_port):
    credentials = workspace / 'input.env'
    values = {
        'HOME_URL': origin, 'HOST_IP': '127.0.0.1', 'HOST_HTTP_PORT': str(http_port),
        'HOST_HTTPS_PORT': str(https_port), 'ENABLE_HTTPS': 'true', 'DJANGO_SECRET_KEY': secrets.token_urlsafe(48),
        'LDAP_LOGIN_USER': OPERATOR, 'LDAP_LOGIN_PASSWORD': ldap.secrets[OPERATOR],
        'LDAP_CA_CERTS_FILE': '/run/sspp/ldap-ca/ca.pem', 'SSPP_DB_ENGINE': 'sqlite',
    }
    credentials.write_text(''.join(f'{field}={value}\n' for field, value in values.items()))
    credentials.chmod(0o600)
    return credentials, values['DJANGO_SECRET_KEY']


def setup_configuration(browser, token, origin, gateway, port, administrator_password):
    page = browser.get(SETUP_URL, timeout=8)
    page = request_post(browser, page, action='authorize', token=token)
    stages = (
        ('site', {'home_url': origin}),
        ('directory', {
            'ldap_type': 'openldap', 'host': gateway, 'port': port, 'base_dn': PEOPLE,
            'authentication': 'simple', 'groups_base_dn': GROUPS, 'disable_policy': 'custom',
            'disable_attribute': 'description', 'disable_values': 'disabled',
        }),
        ('authentication', {'directory_login': 'on'}),
        ('administrator', {'username': ADMIN_USER}),
    )
    for stage, values in stages:
        assert page.status_code == 200, (stage, page.status_code)
        page = request_post(browser, page, action='continue', step=stage, **values)
    checked = request_post(browser, page, action='preflight', step='preflight')
    if checked.status_code != 200 or 'id="setup-finish"' not in checked.text:
        results = re.findall(r'<strong>([^<]*)</strong><p>([^<]*)</p>', checked.text)
        errors = re.findall(r'<p[^>]*role="alert"[^>]*>([^<]*)</p>', checked.text)
        messages = [f'{unescape(name)}: {unescape(message)}' for name, message in results]
        messages.extend(map(unescape, errors))
        raise RuntimeError(f'Setup preflight failed (HTTP {checked.status_code}): {messages}')
    completed = request_post(
        browser, checked, action='finish', step='preflight', password=administrator_password,
        password_confirm=administrator_password,
    )
    assert completed.status_code == 200, completed.status_code
    activation = re.search(r'id="setup-activation-code">([A-Za-z0-9_-]{43})</code>', completed.text)
    config = re.search(r'href="data:application/yaml;base64,([A-Za-z0-9+/=]+)"', completed.text)
    assert activation is not None and config is not None, 'Setup completion is missing the activation code or config.'
    return b64decode(config[1], validate=True), activation[1]


def assert_images(project, expected_ids):
    for service in ('app', 'proxy'):
        [container] = owned_containers(project, service=service)
        image = run('docker', 'inspect', container, '--format', '{{.Image}}').stdout.strip()
        assert image in expected_ids[f'{service.upper()}_IMAGE'], image


def assert_admin_database(database):
    assert database_rows(database, 'SELECT username FROM auth_user') == [(ADMIN_USER,)]
    assert database_rows(
        database,
        'SELECT auth_group.name FROM auth_group JOIN auth_user_groups ON auth_group.id=auth_user_groups.group_id',
    ) == [(CONSOLE_SYSTEM_ROLE,)]


def audit_count(database):
    [(count,)] = database_rows(database, 'SELECT COUNT(*) FROM control_auditevent')
    return count


def check_backup(backup):
    assert backup.stat().st_mode & 0o077 == 0, 'Backup must be private.'
    with tarfile.open(backup, 'r:*') as archive:
        names = set(archive.getnames())
        assert {'manifest.json', 'config/.env', 'config/config.yaml', 'data/control.sqlite3'} <= names, names
        assert any(name.startswith('certs/https/') for name in names)
        assert any(name.startswith('certs/ldap/') for name in names)


def exercise(first_archive, second_archive, slapd_prefix):
    assert_local_docker()
    with ExitStack() as stack:
        workspace = Path(stack.enter_context(TemporaryDirectory(prefix='sspp-linux-package-lab-')))
        first = extract_package(first_archive, workspace / 'release-one')
        version_one, release_one, first_ids = package_release(stack, first)
        if second_archive is not None:
            second = extract_package(second_archive, workspace / 'release-two')
            version_two, release_two, second_ids = package_release(stack, second)
            assert version_one != version_two and release_one['APP_IMAGE'] != release_two['APP_IMAGE']

        project = f'sspp-package-lab-{secrets.token_hex(5)}'
        application_network, gateway = create_network(stack, project)
        create_network(stack, f'{project}-setup')
        stack.callback(cleanup_project, project)
        stack.callback(cleanup_project, f'{project}-setup')
        directory = FixtureDirectory(stack, slapd_prefix, gateway)
        relay = LoopbackRelay(stack, gateway, directory.port)
        ldap_password = secrets.token_urlsafe(24) + 'aA9!'
        administrator_password = secrets.token_urlsafe(24) + 'aA9!'
        with directory.connection(ADMIN) as connection:
            directory.add_person(connection, LDAP_USER, ldap_password, description='enabled')
            directory.add_person(connection, DISABLED_USER, ldap_password, description='disabled')
        http_port, https_port = free_ports(2)
        origin = f'https://127.0.0.1:{https_port}'
        env_file, signing_key = fixture_credentials(workspace, directory, origin, http_port, https_port)
        lab_secrets = (*directory.secrets.values(), ldap_password, administrator_password, signing_key)
        prefix = workspace / 'install-root'
        env = {key: value for key, value in os.environ.items() if not key.startswith(('SSPP_', 'COMPOSE_'))}
        env.update(SSPP_PREFIX=str(prefix), SSPP_PROJECT_NAME=project)
        cli = first / 'deploy/linux/sspp'

        def sspp(*args):
            return run('bash', str(cli), *args, env=env, redact=lab_secrets)

        # Check that the real installer can publish its loopback-only wizard port.
        with socket.socket() as available:
            available.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            available.bind(('127.0.0.1', 8765))
        run(
            'bash', str(first / 'install.sh'), '--setup', '--home-url', origin, '--env', str(env_file),
            '--tls-cert', str(directory.path / 'server.pem'), '--tls-key', str(directory.path / 'server.key'),
            '--ldap-ca', str(directory.ca), env=env, redact=lab_secrets,
        )
        [setup_id] = owned_containers(f'{project}-setup', service='setup')
        run('docker', 'network', 'connect', application_network, setup_id)
        deadline = time.monotonic() + 10
        token = ''
        while time.monotonic() < deadline:
            result = run('bash', str(cli), 'setup-token', env=env, check=False)
            if result.returncode == 0:
                token = result.stdout.strip()
                break
            time.sleep(0.2)
        assert re.fullmatch(r'[A-Za-z0-9_-]+', token), 'No setup token available.'
        lab_secrets += (token,)

        setup_browser = stack.enter_context(requests.Session())
        setup_browser.trust_env = False
        configuration = workspace / 'downloaded-config.yaml'
        config_yaml, activation_code = setup_configuration(
            setup_browser, token, origin, gateway, relay.server_address[1], administrator_password,
        )
        lab_secrets += (activation_code,)
        configuration.write_bytes(config_yaml)
        configuration.chmod(0o600)
        sspp('install', '--config', str(configuration))
        assert not owned_containers(f'{project}-setup'), 'Setup container was not removed.'
        cli = prefix / 'bin/sspp'
        assert cli.is_symlink(), 'The installed CLI entry point is missing.'

        browser = stack.enter_context(requests.Session())
        browser.verify = str(directory.ca)
        browser.trust_env = False
        health(browser, origin)
        redirect = browser.get(f'http://127.0.0.1:{http_port}/healthz', allow_redirects=False, timeout=8)
        assert redirect.status_code == 308 and redirect.headers['Location'] == f'{origin}/healthz'
        assert browser.get(f'{origin}/static/css/style.css', timeout=8).status_code == 200
        assert_images(project, first_ids)
        recovery_codes = activate_console(browser, origin, administrator_password, activation_code)
        lab_secrets += tuple(recovery_codes)
        login(browser, origin, '/login', LDAP_USER, ldap_password, '/serviceCenter', realm='default')
        assert browser.get(f'{origin}/api/account/status', timeout=8).json()['success'] is True
        denied = stack.enter_context(requests.Session())
        denied.verify = browser.verify
        denied.trust_env = False
        result = request_post(denied, denied.get(f'{origin}/login', timeout=8), username=DISABLED_USER,
                              password=ldap_password, realm='default')
        assert result.status_code == 401, result.status_code
        print('PASS release install, HTTPS redirect, health, static assets, administrator and real LDAPS', flush=True)

        database = prefix / 'data/control.sqlite3'
        assert_admin_database(database)
        backup = workspace / 'fixture-backup.tar.gz'
        before_backup = audit_count(database)
        sspp('backup', '--output', str(backup))
        check_backup(backup)
        extra_login = stack.enter_context(requests.Session())
        extra_login.verify = browser.verify
        extra_login.trust_env = False
        login_console_with_recovery_code(extra_login, origin, administrator_password, recovery_codes[0])
        assert audit_count(database) > before_backup, 'Expected a new management audit event.'
        sspp('restore', str(backup))
        health(browser, origin)
        assert_admin_database(database)
        assert audit_count(database) == before_backup, 'Restore did not reinstate the SQLite backup.'
        print('PASS private backup and SQLite restore with an observable data change', flush=True)

        if second_archive is not None:
            backups = prefix / 'backups'
            previous_backups = set(backups.glob('*.tar.gz'))
            before_upgrade = audit_count(database)
            cli = second / 'deploy/linux/sspp'
            sspp('upgrade', str(second))
            cli = prefix / 'bin/sspp'
            health(browser, origin)
            assert_images(project, second_ids)
            assert_admin_database(database)
            [cutover_backup] = set(backups.glob('*.tar.gz')) - previous_backups
            check_backup(cutover_backup)
            sspp('restore', str(cutover_backup))
            health(browser, origin)
            assert_images(project, first_ids)
            assert_admin_database(database)
            assert audit_count(database) == before_upgrade, 'Rollback did not restore the pre-upgrade SQLite data.'
            print('PASS upgrade and rollback restored the earlier package images and pre-upgrade SQLite data', flush=True)

        retained = {path: path.read_bytes() for path in (
            prefix / 'config/.env', prefix / 'config/config.yaml', prefix / 'certs/https/server.key',
            prefix / 'certs/ldap/ca.pem',
        )}
        count_before_uninstall = audit_count(database)
        sspp('uninstall')
        assert not owned_containers(project), 'Uninstall left product containers in this lab project.'
        assert all(path.read_bytes() == original for path, original in retained.items())
        assert_admin_database(database)
        assert audit_count(database) == count_before_uninstall
        print('PASS uninstall stopped scoped containers and retained configuration, keys and SQLite data', flush=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('first', type=Path)
    parser.add_argument('second', nargs='?', type=Path)
    parser.add_argument('--slapd-prefix', type=Path, required=True)
    arguments = parser.parse_args()
    second = arguments.second.resolve() if arguments.second is not None else None
    exercise(arguments.first.resolve(), second, arguments.slapd_prefix.resolve())


if __name__ == '__main__':
    main()
