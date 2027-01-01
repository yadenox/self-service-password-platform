"""Serve the configuration console against a temporary YAML file on loopback."""

import os
import re
import signal
import sys
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import time
from unittest.mock import patch
from wsgiref.simple_server import make_server

import yaml

from deploy.restart import file_agent
from tests.lab import demo
from tests.lab.employee_preview import QuietHandler
from tests.offline import install_network_guard


_VARIABLE = 'SSPP_SCHEMA_BROWSER_SECRET'
_SECRET = 'schema-browser-synthetic-directory-password'
_OAUTH_ENV = {
    'FEISHU_APP_SECRET': 'fsB1-synthetic-browser-secret-9qZ8',
    'WEWORK_CORP_ID': 'ww01-synthetic-browser-tenant-a1z9',
    'WEWORK_AGENT_ID': '123456',
    'WEWORK_AGENT_SECRET': 'wkB2-synthetic-browser-secret-8xR7',
}
_TITLE = '云桥自助 · Account Services'
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; img-src 'self' data:; font-src 'self'; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'none'"
)


class BrowserFileAgent(file_agent.FileAgent):
    def __init__(self, path):
        # Use the real revision, backup and atomic-write implementation with a directory
        # created by the fixture. The application cannot choose this path or run a command.
        self.path = path
        self.folder = path.parent / 'backups'
        self.folder.mkdir(mode=0o700, exist_ok=True)
        self.state = self.folder / '.apply.json'
        self.lock = Lock()
        self.worker = None
        self.job = {'state': 'idle'}

    def current(self):
        return file_agent.read(self.path)

    def restart(self):
        return True

    def exchange(self, action, **params):
        from apps.control.file_config import FileError

        result = self.process({'action': action, **params})
        if 'error' in result:
            raise FileError(result['error'])
        return result


def _configure_fixture(origin, folder):
    from django.conf import settings

    from utils.config import init_config

    demo._configure(origin, folder, test_sms=False)
    settings.SSPP_FILE_CONFIG = True
    settings.SSPP_FILE_CONFIG_WRITE = True
    settings.SSPP_MANAGED_CONFIG = False
    path = settings.CONFIG_FILE
    data = yaml.safe_load(path.read_text(encoding='utf-8'))
    data['sms'].update(provider='twilio', twilio={**demo.TEST_SMS, 'api_key_secret': '${' + _VARIABLE + '}'})
    data['realms']['headquarters']['label'] = 'Headquarters · 总部'
    research = data['realms']['research']
    research['label'] = 'Research · 研发中心'
    data['realms']['archive'] = {**deepcopy(research), 'label': 'Archive · 档案室'}
    data['realms']['archive']['ldap'].update(host='dc.archive.example.invalid', domain='archive.example.invalid',
                                           base_dn='OU=People,DC=archive,DC=example,DC=invalid')
    research['oauth_providers'] = {
        'feishu': {'app_id': 'demo42', 'app_secret': '${FEISHU_APP_SECRET:fallback-synthetic-browser-key}'},
        'wework': {
            **data['oauth_providers']['wework'],
            'corp_id': '${WEWORK_CORP_ID}',
            'agent_id': '${WEWORK_AGENT_ID}',
            'agent_secret': '${WEWORK_AGENT_SECRET}',
        },
        'oidc': {
            'issuer': 'https://id.research.example.invalid', 'client_id': 'research-demo',
            'client_secret': 'init-browser-client-secret-tail', 'allowed_email_domains': ['rd.example.invalid'],
        },
    }
    source = '# Browser fixture · 保留部署备注。\n' + yaml.safe_dump(data, allow_unicode=True)
    source = re.sub(r'(?m)^(  title:).+$', rf"\1 '{_TITLE}' # 站点标题", source)
    source = re.sub(r'(?m)^( +login_password:).+$', rf"\1 '${{{_VARIABLE}}}' # secret reference", source)
    source += "x-browser-fixture:\n  explicit: ['first', 'second'] # preserve unknown keys\n"
    path.write_bytes(source.replace('\n', '\r\n').encode('utf-8'))
    path.chmod(0o600)
    init_config(path, os.environ)
    return path


def _with_csp(application):
    def serve(environ, start_response):
        def respond(status, headers, exc_info=None):
            if environ['PATH_INFO'] == '/console/settings/':
                headers.append(('Content-Security-Policy', _CSP))
            return start_response(status, headers, exc_info)

        return application(environ, respond)

    return serve


def main(parent):
    try:
        sys.audit('socket.getaddrinfo', 'offline-guard.invalid', None, 0, 0, 0)
    except PermissionError:
        pass
    else:
        install_network_guard()
    sys.addaudithook(demo._block_outbound)
    signal.signal(signal.SIGTERM, demo._stop_demo)

    with TemporaryDirectory(prefix='fixture-', dir=parent) as directory:
        folder = Path(directory)
        environment = demo._local_environment(folder)
        environment.update(SSPP_FILE_CONFIG='1', **{_VARIABLE: _SECRET}, **_OAUTH_ENV)
        expired = folder / 'expire-mfa'
        with (
            patch.dict(os.environ, environment, clear=True),
            make_server('127.0.0.1', 0, None, handler_class=QuietHandler) as server,
        ):
            origin = f'http://127.0.0.1:{server.server_port}'
            path = _configure_fixture(origin, folder)

            from django.contrib.staticfiles.handlers import StaticFilesHandler
            from django.core.wsgi import get_wsgi_application

            application = StaticFilesHandler(get_wsgi_application())
            server.set_app(_with_csp(application))
            agent = BrowserFileAgent(path)

            from apps.control import file_config, mfa
            from utils.config.realms import current_realm, realm_names
            from utils.ldap.factory import LDAPFactory

            directories = {realm: demo.DemoDirectory(realm) for realm in realm_names()}

            def directory_adapter(*_args, **_kwargs):
                return directories[current_realm()]

            def fixture_time():
                return time() + (mfa._FRESH_AGE + 1 if expired.exists() else 0)

            with (
                patch.object(LDAPFactory, 'create_adapter', new=staticmethod(directory_adapter)),
                patch.object(file_config, 'exchange', new=agent.exchange),
                patch.object(mfa, '_now', new=fixture_time),
            ):
                admin = demo._seed_console()
                demo._emit('ready', origin=origin, config=str(path), mfaClock=str(expired), admin=admin)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    agent.stop()


if __name__ == '__main__':
    main(Path(sys.argv[1]))
