"""Serve the real Django employee portal on loopback with synthetic identities."""

import json
import os
import sys
from datetime import timedelta
from unittest.mock import patch
from wsgiref.simple_server import WSGIRequestHandler, make_server

from tests.offline import install_network_guard


USERNAME = 'lin.xia'
PASSWORD = 'Preview!Employee48'
DISPLAY_NAME = '林晓'
UPN = 'lin.xia@example.invalid'
OTHER_USERNAME = 'chen.rui'
OTHER_PASSWORD = 'Alternate!Employee51'
OTHER_DISPLAY_NAME = '陈睿'
OTHER_UPN = 'chen.rui@example.invalid'


class DirectoryFixture:
    def __init__(self):
        self.employees = {
            USERNAME: {
                'password': PASSWORD,
                'display_name': DISPLAY_NAME,
                'user_principal_name': UPN,
                'stable_id': '94b43ecc-fef4-4b0d-957b-88f66eef2468',
            },
            OTHER_USERNAME: {
                'password': OTHER_PASSWORD,
                'display_name': OTHER_DISPLAY_NAME,
                'user_principal_name': OTHER_UPN,
                'stable_id': '15c11ef4-7a51-43e3-8f45-e23060131dc9',
            },
        }

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def resolve_identity(self, username, *, mail=None):
        from utils.ldap.errors import LDAPErrorCode, LDAPException

        record = self.employees.get(username)
        if not record or (mail and mail != record['user_principal_name']):
            raise LDAPException(LDAPErrorCode.ACCOUNT_NOT_FOUND)
        return {
            'username': username,
            'stable_id': record['stable_id'],
            'dn': f'CN={username},OU=Staff,DC=example,DC=invalid',
        }

    def authenticate(self, username, password):
        record = self.employees.get(username)
        return record is not None and password == record['password'], ''

    def get_account_status(self, username, *, include_display_name=False, include_upn=False):
        from django.utils import timezone

        self.resolve_identity(username)
        record = self.employees[username]
        info = {
            'locked': False,
            'disabled': False,
            'expired': False,
            'password_expired': False,
            'password_expiry_known': True,
            'password_expires_at': timezone.now() + timedelta(days=42),
        }
        if include_display_name:
            info['display_name'] = record['display_name']
        if include_upn:
            info['user_principal_name'] = record['user_principal_name']
        return True, info

    def connection_info(self):
        return {'role': 'primary'}

    def change_password(self, username, old_password, new_password):
        if not self.authenticate(username, old_password)[0]:
            return False, ''
        return self.reset_password(username, new_password)

    def reset_password(self, username, new_password):
        self.resolve_identity(username)
        self.employees[username]['password'] = new_password
        return True, ''

    def unlock_account(self, username):
        self.resolve_identity(username)
        return True, ''


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *_):
        pass


def main(*, oidc=False):
    install_network_guard()
    os.environ['DJANGO_SETTINGS_MODULE'] = 'tests.settings'

    from django.conf import settings
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application

    settings.ALLOWED_HOSTS = ['127.0.0.1']
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    settings.CONTROL_ENABLED = True
    settings.APPROVALS_ENABLED = False
    settings.TEMPLATES[0]['OPTIONS']['context_processors'].append('apps.password_manager.branding.branding')
    application = StaticFilesHandler(get_wsgi_application())

    from utils.config import get_config
    from utils.ldap.factory import LDAPFactory
    from utils.oauth.providers.wework_provider import WeWorkProvider

    directory = DirectoryFixture()
    endpoints = WeWorkProvider.CORP_API_TYPE

    def wework_exchange(endpoint, payload):
        code = payload.get('code', '')
        if endpoint == endpoints['GET_USER_TICKET_OAUTH2'] and code.startswith('employee-preview-'):
            return {'UserId': USERNAME}
        if endpoint == endpoints['USER_GET'] and payload == {'userid': USERNAME}:
            return {'userid': USERNAME, 'status': 1}
        raise RuntimeError('Unexpected preview OAuth request')

    with make_server('127.0.0.1', 0, application, handler_class=QuietHandler) as server:
        origin = f'http://127.0.0.1:{server.server_port}'
        settings.PUBLIC_ORIGIN = origin
        config = get_config()
        config.get_dict('ldap').update(type='ad', domain='SSPPLAB')
        config.get_dict('oauth').update(home_url=origin, user_identifier_mapping={
            'wework': {'primary': 'userid', 'fallback': []},
        })
        config.get_dict('auth').update(provider='wework', providers=['wework'], directory_login=True)
        issuer = 'https://identity.example.invalid'
        if oidc:
            config.get_dict('auth').update(provider='oidc', providers=['oidc', 'wework'])
            config.get_dict('oauth_providers')['oidc'] = {
                'issuer': issuer, 'client_id': 'preview-browser', 'client_secret': 'synthetic-only',
                'allowed_email_domains': ['example.invalid'],
            }
            config._config['login'] = {'labels': {'oidc': '公司统一登录'}}
        config.get_dict('oauth_providers.wework')['scope'] = 'snsapi_base'
        config._config['branding'] = {'title_mode': 'auto', 'account': {'username_format': 'upn'}}
        config._config['recovery'] = {
            'reset': [['email'], ['totp'], ['recovery_code']], 'unlock': [['email'], ['recovery_code']],
        }
        with (
            patch('utils.oauth.providers.oidc_provider.OIDCProvider._request_json', return_value={
                'issuer': issuer, 'authorization_endpoint': issuer + '/authorize',
                'token_endpoint': issuer + '/token', 'jwks_uri': issuer + '/keys',
                'response_types_supported': ['code'], 'id_token_signing_alg_values_supported': ['RS256'],
            }),
            patch.object(LDAPFactory, 'create_adapter', return_value=directory),
            patch.object(WeWorkProvider, 'http_call', side_effect=wework_exchange),
        ):
            call_command('migrate', verbosity=0)
            print(json.dumps({
                'origin': origin, 'username': USERNAME, 'displayName': DISPLAY_NAME, 'upn': UPN,
                'otherUsername': OTHER_USERNAME, 'otherDisplayName': OTHER_DISPLAY_NAME, 'otherUpn': OTHER_UPN,
            }), flush=True)
            server.serve_forever()


if __name__ == '__main__':
    main(oidc='--oidc' in sys.argv[1:])
