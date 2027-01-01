"""Serve the Django console on loopback using a fresh, synthetic local administrator."""

import json
import os
import sys
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch
from uuid import uuid4
from wsgiref.simple_server import make_server

import yaml

from tests.lab.employee_preview import QuietHandler
from tests.offline import install_network_guard


def main(state_dir):
    install_network_guard()
    os.environ['DJANGO_SETTINGS_MODULE'] = 'tests.settings'
    os.environ['APP_ENV'] = 'dev'

    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application

    settings.ALLOWED_HOSTS = ['127.0.0.1']
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    settings.CONTROL_ENABLED = True
    settings.CONSOLE_MFA_REQUIRED = True
    settings.SSPP_MANAGED_CONFIG = True
    settings.TEMPLATES[0]['OPTIONS']['context_processors'].append('apps.password_manager.branding.branding')
    application = StaticFilesHandler(get_wsgi_application())

    from apps.control.audit_models import AuditEvent
    from apps.control.mfa import issue_console_activation
    from apps.control.permissions import bootstrap_roles, grant_role
    from utils.config import extensions, get_config
    from utils.config.managed import ManagedField

    config = get_config()._config
    extension = extensions.ConfigExtension('合成界面模块', fields=(ManagedField('caption', '示例模块标题'),))
    with make_server('127.0.0.1', 0, application, handler_class=QuietHandler) as server:
        origin = f'http://127.0.0.1:{server.server_port}'
        settings.PUBLIC_ORIGIN = origin
        settings.CONFIG_FILE = state_dir / 'config.yaml'
        # The tests.settings database remains in memory. The deployment preview needs a valid baseline path.
        config['control'].update(enabled=True, managed_config=True, database={
            'engine': 'sqlite', 'name': str(state_dir / 'control.sqlite3'),
        })
        config['app']['allowed_hosts'] = ['127.0.0.1']
        config['oauth']['home_url'] = origin
        config['auth']['directory_login'] = True
        config['branding'] = {'name': '验收演示站点'}
        config['ldap']['managed_targets'] = [
            {'host': 'alternate.invalid', 'port': 1636, 'read_hosts': ['one.invalid', 'two.invalid']},
        ]
        config['extensions'] = {'ui_preview': {'caption': '合成扩展的部署配置'}}
        settings.CONFIG_FILE.write_text(yaml.safe_dump(config, allow_unicode=True), encoding='utf-8')

        with patch.object(extensions, 'module_extensions', return_value=(('ui_preview', extension),)):
            call_command('migrate', verbosity=0)
            bootstrap_roles()
            password = token_urlsafe(24)
            user = get_user_model().objects.create_user('demo-admin', password=password)
            grant_role(user, 'system')
            grant_role(user, 'auditor', 'default')
            AuditEvent.objects.bulk_create([
                AuditEvent(event_id=uuid4(), realm='default', kind='password_reset', data={'status': status})
                for status in ('success',) * 26 + ('failure',)
            ])
            descriptor = os.open(state_dir / 'credentials.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, 'w', encoding='utf-8') as credential_file:
                json.dump({'username': user.username, 'password': password,
                           'activation': issue_console_activation(user)}, credential_file)
            print(origin, flush=True)
            server.serve_forever()


if __name__ == '__main__':
    main(Path(sys.argv[1]))
