"""Loopback-only Teams, Entra ID and Slack fixtures for the English walkthrough."""

import ssl
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

TENANT = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
OBJECT = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
WORKSPACE = 'T0123ABCD'
MEMBER = 'U0123ABCD'


def enable_https(server):
    # Both providers require HTTPS callbacks, even for the offline walkthrough.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with TemporaryDirectory() as folder:
        key, cert = Path(folder, 'key.pem'), Path(folder, 'cert.pem')
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=127.0.0.1', '-keyout', key, '-out', cert],
                       check=True, stderr=subprocess.PIPE)
        context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    # An idle speculative browser connection must not block this single-threaded fixture.
    server.RequestHandlerClass.timeout = 2
    server.base_environ['HTTPS'] = 'on'


def configure_providers(config, directory, patches):
    from plugins.authentication.entra.provider import EntraProvider
    from plugins.authentication.slack.provider import SlackProvider, _ENDPOINTS

    config.get_dict('auth').update(provider='entra', providers=['entra', 'slack'])
    config.get_dict('oauth_providers').update(
        entra=dict(tenant_id=TENANT, client_id='cccccccc-cccc-4ccc-8ccc-cccccccccccc',
                   client_secret='synthetic-only', directory_attribute='entraAccountKey'),
        slack=dict(workspace_id=WORKSPACE, client_id='123456.789012',
                   client_secret='synthetic-only', directory_attribute='ssppSlackIdentity'),
    )
    alex, jamie = directory.employees.values()
    alex.update(display_name='Alex Morgan', user_principal_name='alex.morgan@example.invalid')
    jamie.update(display_name='Jamie Chen', user_principal_name='jamie.chen@example.invalid', locked=True)
    directory.employees = {'alex.morgan': alex, 'jamie.chen': jamie}
    directory.workplace_demo = True
    bindings = {
        ('entraAccountKey', f'{TENANT}:{OBJECT}', None): 'alex.morgan',
        ('ssppSlackIdentity', f'slack:{WORKSPACE}:{MEMBER}', 'slack'): 'jamie.chen',
    }

    def resolve(attribute, identifier, *, namespace=None):
        return directory.resolve_identity(bindings[attribute, identifier, namespace])

    directory.resolve_federated_identity = resolve

    def discovery(provider, method, url, **kwargs):
        if method != 'GET' or url != provider.issuer + '/.well-known/openid-configuration':
            raise AssertionError('Unexpected preview request')
        endpoints = provider._endpoints if isinstance(provider, EntraProvider) else _ENDPOINTS
        return dict(issuer=provider.issuer, response_types_supported=['code'],
                    id_token_signing_alg_values_supported=['RS256'],
                    token_endpoint_auth_methods_supported=[provider.auth_method], **endpoints)

    def exchange(provider, code, redirect_uri, state, issuer):
        if isinstance(provider, EntraProvider) and code == 'entra-preview-1':
            claims = dict(tid=TENANT, oid=OBJECT, ver='2.0')
        elif isinstance(provider, SlackProvider) and code == 'slack-preview-1':
            claims = {'https://slack.com/team_id': WORKSPACE, 'sub': MEMBER}
        else:
            raise AssertionError('Unexpected preview callback')
        return True, *provider._verified_identity(claims, {}, state)

    for cls in (EntraProvider, SlackProvider):
        patches.enter_context(patch.object(cls, '_request_json', discovery))
        patches.enter_context(patch.object(cls, 'complete_exchange', exchange))
