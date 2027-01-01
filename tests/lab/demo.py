"""Run the Django portal and console with synthetic data on IPv4 loopback."""

import argparse
import json
import os
import re
import signal
import sys
from contextlib import ExitStack
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs
from uuid import NAMESPACE_URL, uuid5
from wsgiref.simple_server import make_server

import pyotp
import yaml
from cryptography.fernet import Fernet

from tests.lab.employee_preview import DirectoryFixture, QuietHandler
from tests.offline import ExternalNetworkBlocked, install_network_guard


EMPLOYEE_REALM, APPROVAL_REALM = 'headquarters', 'research'
REALMS = {EMPLOYEE_REALM: ('Headquarters', 'hq'), APPROVAL_REALM: ('Research', 'rd')}
EMPLOYEE_PASSWORD = 'Demo!Employee48'
ADMIN = {'username': 'demo-admin', 'password': 'Demo!Admin2026'}
TEST_MOBILE = '+12025550123'
TEST_RESET_MOBILE = '+12025550124'
TEST_SMS = {
    'account_sid': 'AC' + 'a' * 32,
    'api_key_sid': 'SK' + 'b' * 32,
    'api_key_secret': 'synthetic-demo-only',
    'messaging_service_sid': 'MG' + 'c' * 32,
}
EMPLOYEES = (
    (EMPLOYEE_REALM, 'alex.morgan', 'Alex Morgan', False),
    (EMPLOYEE_REALM, 'jamie.lee', 'Jamie Lee', True),
    (APPROVAL_REALM, 'taylor.park', 'Taylor Park', True),
)


def _stable_id(realm, username):
    return str(uuid5(NAMESPACE_URL, f'https://{realm}.example.invalid/{username}'))


def _email(realm, username):
    return f'{username}@{_domain(realm)}'


def _domain(realm):
    return f'{REALMS[realm][1]}.example.invalid'


def _base_dn(realm):
    return f'OU=People,DC={REALMS[realm][1]},DC=example,DC=invalid'


class DemoDirectory(DirectoryFixture):
    def __init__(self, realm, *, test_sms=False):
        self.realm = realm
        self.test_sms = test_sms
        self.employees = {
            username: {
                'password': EMPLOYEE_PASSWORD,
                'display_name': name,
                'user_principal_name': _email(realm, username),
                'stable_id': _stable_id(realm, username),
                'locked': locked,
            }
            for directory, username, name, locked in EMPLOYEES if directory == realm
        }

    def resolve_identity(self, username, *, mail=None):
        identity = super().resolve_identity(username, mail=mail)
        return {**identity, 'dn': f'CN={username},{_base_dn(self.realm)}'}

    def _require_primary(self):
        # Each synthetic realm has one adapter and no read replica.
        pass

    def resolve_active_identity(self, username):
        return self.resolve_identity(username)

    def authenticate(self, username, password):
        record = self.employees.get(username)
        if record and record['locked']:
            return False, ''
        return super().authenticate(username, password)

    def get_account_status(self, username, *, include_display_name=False, include_upn=False):
        found, info = super().get_account_status(
            username, include_display_name=include_display_name, include_upn=include_upn,
        )
        return found, {**info, 'locked': self.employees[username]['locked']}

    def get_unique_recovery_contact(self, username, attribute, canonicalize, *, phone=False):
        self.resolve_identity(username)
        if phone and attribute == 'mobile' and self.realm == EMPLOYEE_REALM:
            if username == 'jamie.lee':
                return canonicalize('+1 202-555-0123')[0]
            if self.test_sms and username == 'alex.morgan':
                return canonicalize(TEST_RESET_MOBILE)[0]
        if attribute == 'mail':
            return canonicalize(self.employees[username]['user_principal_name'])[0]
        return None

    def is_account_locked(self, username):
        self.resolve_identity(username)
        return True, self.employees[username]['locked']

    def unlock_account(self, username):
        from utils.ldap.adapter import ACCOUNT_NOT_LOCKED_MESSAGE

        self.resolve_identity(username)
        if not self.employees[username]['locked']:
            return True, ACCOUNT_NOT_LOCKED_MESSAGE
        self.employees[username]['locked'] = False
        return True, ''


def _local_environment(state_dir):
    keep = {'PATH', 'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'LANG'}
    environment = {key: value for key, value in os.environ.items() if key.upper() in keep or key.startswith('LC_')}
    return dict(environment, APP_ENV='dev', DJANGO_SETTINGS_MODULE='tests.settings',
                SSPP_RESTART_SOCKET=str(state_dir / 'disabled-restart.sock'))


def _block_outbound(event, _args):
    if event in ('socket.connect', 'socket.sendto', 'socket.sendmsg'):
        raise ExternalNetworkBlocked('Outbound connections are disabled in the local demo')


def _stop_demo(_signal, _frame):
    raise SystemExit(0)


def _configure(origin, state_dir, *, test_sms):
    from django.conf import settings

    from utils.config import get_config, init_config
    from utils.config.django_runtime import build_runtime_settings
    from utils.config.managed_runtime import capture_yaml_baseline

    # Loading tests.settings reads the checked-in example and no deployment configuration.
    _ = settings.DATABASES
    data = deepcopy(get_config().to_dict())
    data['app'].update(secret_key=token_urlsafe(48), allowed_hosts=['127.0.0.1'], trust_proxy_headers=False)
    data['auth'].update(provider='', providers=[], directory_login=True, session_timeout=1800)
    data['security']['session']['max_lifetime'] = 1800
    data['oauth']['home_url'] = origin
    data['realms'] = {}
    for realm, (label, _) in REALMS.items():
        ldap = deepcopy(data['ldap'])
        ldap.update(host=f'dc.{_domain(realm)}', domain=_domain(realm), base_dn=_base_dn(realm))
        data['realms'][realm] = {'label': label, 'providers': [], 'directory_login': True, 'ldap': ldap}

    data['control'].update(enabled=True, managed_config=True, file_config=False)
    # The baseline validator expects a named SQLite database. The running database is in memory.
    data['control']['database']['name'] = str(state_dir / 'unused.sqlite3')
    data['approvals'].update(enabled=True, operations=['unlock'], realms=[APPROVAL_REALM], ttl_seconds=3600)
    alternatives = [['email'], ['recovery_code'], ['totp']]
    data['recovery'].update(reset=deepcopy(alternatives), unlock=alternatives, directory={'email_attribute': 'mail'})
    if test_sms:
        data['recovery']['reset'].append(['sms'])
        data['recovery']['unlock'].append(['sms'])
        data['recovery']['directory']['sms_attribute'] = 'mobile'
        data['sms'].update(provider='twilio', twilio=TEST_SMS)
    data['mfa'] = {'totp': {'fernet_key': Fernet.generate_key().decode('ascii')}}
    data['branding'] = {'title_mode': 'auto', 'organization': 'Example', 'account': {'username_format': 'upn'}}
    fixture = state_dir / 'config.yaml'
    fixture.write_text(yaml.safe_dump(data, allow_unicode=True), encoding='utf-8')
    config = init_config(fixture, {})
    runtime = build_runtime_settings(config, {'APP_ENV': 'dev'})
    capture_yaml_baseline(config, runtime)
    runtime.pop('DATABASES')
    for name, value in runtime.items():
        setattr(settings, name, value)
    settings.CONSOLE_MFA_REQUIRED = True
    settings.CONFIG_FILE = fixture
    settings.TEMPLATES[0]['OPTIONS']['context_processors'].append('apps.password_manager.branding.branding')


def _seed_console():
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from django.utils import timezone

    from apps.control.approval_models import ApprovalRequest
    from apps.control.directory_roles import grant_directory_role
    from apps.control.mfa import _cipher, _recovery_codes
    from apps.control.mfa_models import ConsoleMFA
    from apps.control.models import ControlIdentity
    from apps.control.permissions import bootstrap_roles, grant_role

    call_command('migrate', verbosity=0, interactive=False)
    bootstrap_roles()
    admin = get_user_model().objects.create_user(**ADMIN)
    grant_role(admin, 'system')
    for realm in REALMS:
        for role in ('approver', 'auditor', 'analyst', 'operator'):
            grant_role(admin, role, realm)
        ControlIdentity.objects.create(user=admin, realm=realm, stable_id=_stable_id(realm, ADMIN['username']))
    grant_directory_role(EMPLOYEE_REALM, 'user', 'alex.morgan', 'operator')
    ApprovalRequest.objects.create(
        realm=APPROVAL_REALM, requester='taylor.park', stable_id=_stable_id(APPROVAL_REALM, 'taylor.park'),
        operation=ApprovalRequest.Operation.UNLOCK, expires_at=timezone.now() + timedelta(hours=1),
    )
    state = ConsoleMFA(user=admin)
    secret = pyotp.random_base32()
    state.encrypted_secret = _cipher(state).encrypt(secret.encode('ascii')).decode('ascii')
    recovery_codes, state.recovery_digests = _recovery_codes(state)
    state.save()
    return {**ADMIN, 'otpSecret': secret, 'recoveryCode': recovery_codes[0]}


def _emit(event, **data):
    print(json.dumps({'event': event, **data}), flush=True)


def _capture_recovery_email(_subject, message, _sender, recipients):
    recipients_allowed = {_email(realm, username) for realm, username, _name, _locked in EMPLOYEES}
    code = re.search(r'\b[0-9]{6}\b', message)
    if len(recipients) != 1 or recipients[0] not in recipients_allowed or code is None:
        return 0
    _emit('recovery_code', recipient=recipients[0], code=code[0])
    return 1


def _simulate_twilio(_session, request, **_kwargs):
    from requests import ConnectionError, Response

    endpoint = f'https://api.twilio.com/2010-04-01/Accounts/{TEST_SMS["account_sid"]}/Messages.json'
    if request.method != 'POST' or request.url != endpoint:
        raise ConnectionError('Unexpected HTTP request in the demo')
    form = parse_qs(request.body or '')
    code = re.search(r'\b[0-9]{6}\b', ''.join(form.get('Body', ())))
    response = Response()
    recipients = form.get('To', ())
    if (len(recipients) != 1 or recipients[0] not in (TEST_MOBILE, TEST_RESET_MOBILE)
            or form.get('MessagingServiceSid') != [TEST_SMS['messaging_service_sid']]
            or code is None):
        response.status_code = 400
        return response
    _emit('sms_recovery_code', recipient=recipients[0], code=code[0])
    response.status_code = 201
    response._content = json.dumps({'sid': 'SM' + 'd' * 32, 'status': 'queued'}).encode('utf-8')
    return response


def _employee_details(index):
    from apps.password_manager.personal_codes import _regenerate_codes
    from utils.config.realms import use_realm

    realm, username, name, _locked = EMPLOYEES[index]
    with use_realm(realm):
        recovery_codes = _regenerate_codes({'realm': realm, 'stable_id': _stable_id(realm, username)}, None)
    return {'username': username, 'displayName': name, 'password': EMPLOYEE_PASSWORD,
            'realm': realm, 'email': _email(realm, username), 'recoveryCode': recovery_codes[0]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default=8765, type=int, metavar='PORT',
                        help='Loopback port (default: 8765, 0 selects a free port)')
    parser.add_argument('--test-sms', action='store_true', help='Enable the synthetic Twilio transport for automation')
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error('--port must be between 0 and 65535')
    # The offline suite installs the same guard in its subprocesses at startup.
    try:
        sys.audit('socket.getaddrinfo', 'offline-guard.invalid', None, 0, 0, 0)
    except PermissionError:
        pass
    else:
        install_network_guard()
    sys.addaudithook(_block_outbound)
    signal.signal(signal.SIGTERM, _stop_demo)

    with TemporaryDirectory(prefix='sspp-demo-') as directory:
        state_dir = Path(directory)
        with (
            patch.dict(os.environ, _local_environment(state_dir), clear=True),
            make_server('127.0.0.1', args.port, None, handler_class=QuietHandler) as server,
        ):
            origin = f'http://127.0.0.1:{server.server_port}'
            _configure(origin, state_dir, test_sms=args.test_sms)
            from django.contrib.staticfiles.handlers import StaticFilesHandler
            from django.core.wsgi import get_wsgi_application

            from utils.config.realms import current_realm
            from utils.ldap.factory import LDAPFactory

            directories = {realm: DemoDirectory(realm, test_sms=args.test_sms) for realm in REALMS}

            def demo_adapter(ldap_type=None, *, read_only=False, config=None):
                return directories[current_realm()]

            with patch.object(LDAPFactory, 'create_adapter', new=staticmethod(demo_adapter)):
                server.set_app(StaticFilesHandler(get_wsgi_application()))
                with ExitStack() as delivery:
                    delivery.enter_context(patch(
                        'apps.password_manager.recovery_otp.send_mail', new=_capture_recovery_email,
                    ))
                    if args.test_sms:
                        delivery.enter_context(patch('requests.sessions.Session.send', new=_simulate_twilio))
                    admin = _seed_console()
                    _emit('ready', origin=origin, employee=_employee_details(0), lockedEmployee=_employee_details(1),
                          approvalEmployee=_employee_details(2), admin=admin, approvalRealm=APPROVAL_REALM)
                    try:
                        server.serve_forever()
                    except KeyboardInterrupt:
                        pass


if __name__ == '__main__':
    main()
