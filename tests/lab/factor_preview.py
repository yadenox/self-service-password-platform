"""Serve the independent recovery forms with a synthetic account on localhost."""

import json
import os
import signal
import sys
from copy import deepcopy
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from wsgiref.simple_server import make_server

import pyotp
import yaml
from cryptography.fernet import Fernet

from tests.lab.demo import EMPLOYEE_REALM, DemoDirectory, _block_outbound, _local_environment
from tests.lab.employee_preview import QuietHandler
from tests.offline import install_network_guard


USERNAME = 'demo.employee'
PASSWORD = 'Demo!Employee48'
STABLE_ID = '17fb648f-dee6-4ad0-a926-6d727df06868'
REALM = 'default'


def configure(origin, state_dir):
    from django.conf import settings
    from utils.config import get_config, init_config
    from utils.config.django_runtime import build_runtime_settings

    _ = settings.DATABASES
    data = deepcopy(get_config().to_dict())
    data['app'].update(secret_key=token_urlsafe(48), allowed_hosts=['localhost'], trust_proxy_headers=False)
    data['auth'].update(provider='', providers=[], directory_login=True)
    data['oauth']['home_url'] = origin
    data['control'].update(enabled=True, file_config=False, managed_config=False)
    data['control']['database']['name'] = str(state_dir / 'unused.sqlite3')
    data['recovery'].update(reset=[['totp'], ['recovery_code'], ['passkey']], unlock=[])
    data['mfa'] = {'totp': {'fernet_key': Fernet.generate_key().decode('ascii')}}
    data['branding'] = {'title_mode': 'auto', 'account': {'username_format': 'username'}}
    fixture = state_dir / 'config.yaml'
    fixture.write_text(yaml.safe_dump(data), encoding='utf-8')
    runtime = build_runtime_settings(init_config(fixture, {}), {'APP_ENV': 'dev'})
    runtime.pop('DATABASES')
    for name, value in runtime.items():
        setattr(settings, name, value)
    settings.TEMPLATES[0]['OPTIONS']['context_processors'].append('apps.password_manager.branding.branding')


def seed_factors():
    from django.core.management import call_command

    from apps.control.factor_models import TotpEnrollment
    from apps.password_manager.factors import _encrypt_secret
    from apps.password_manager.personal_codes import _regenerate_codes

    call_command('migrate', verbosity=0, interactive=False)
    identity = {'realm': REALM, 'stable_id': STABLE_ID}
    recovery_code = _regenerate_codes(identity, None)[0]
    secret = pyotp.random_base32()
    TotpEnrollment.objects.create(**identity, encrypted_secret=_encrypt_secret(identity, secret), last_time_step=0)
    return secret, recovery_code


def main():
    install_network_guard()
    sys.addaudithook(_block_outbound)
    with TemporaryDirectory(prefix='sspp-factors-') as directory:
        state_dir = Path(directory)
        with (
            patch.dict(os.environ, _local_environment(state_dir), clear=True),
            make_server('127.0.0.1', 0, None, handler_class=QuietHandler) as server,
        ):
            signal.signal(signal.SIGTERM, lambda *_: Thread(target=server.shutdown, daemon=True).start())
            origin = f'http://localhost:{server.server_port}'
            configure(origin, state_dir)
            from django.contrib.staticfiles.handlers import StaticFilesHandler
            from django.core.wsgi import get_wsgi_application

            from utils.ldap.factory import LDAPFactory

            adapter = DemoDirectory(EMPLOYEE_REALM)
            adapter.employees = {
                USERNAME: {
                    'password': PASSWORD,
                    'display_name': USERNAME,
                    'user_principal_name': f'{USERNAME}@example.invalid',
                    'stable_id': STABLE_ID,
                    'locked': False,
                },
            }
            with patch.object(LDAPFactory, 'create_adapter', return_value=adapter):
                server.set_app(StaticFilesHandler(get_wsgi_application()))
                secret, recovery_code = seed_factors()
                print(json.dumps({
                    'origin': origin, 'username': USERNAME, 'password': PASSWORD,
                    'totpSecret': secret, 'recoveryCode': recovery_code,
                }), flush=True)
                server.serve_forever()


if __name__ == '__main__':
    main()
