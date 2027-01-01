"""Microsoft Entra ID 单租户员工登录。"""

import re
from urllib.parse import urlsplit

from utils.config import get_config
from utils.config.authentication_schema import compatibility_credentials
from utils.config.config_manager import ConfigurationError
from utils.oauth.login import OAuthField, OAuthLogin, valid_directory_binding_attribute
from utils.oauth.oidc_protocol import _OIDCCodeProvider, _https_endpoint


_AUTHORITY = 'https://login.microsoftonline.com'
_PERSONAL_TENANT = '9188040d-6c67-4c5b-b112-36a304b66dad'
_GUID = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')


def _canonical_guid(value):
    if isinstance(value, str) and _GUID.fullmatch(value) and value != '00000000-0000-0000-0000-000000000000':
        return value.lower()
    return None


def _enterprise_tenant(value):
    tenant = _canonical_guid(value)
    return tenant is not None and tenant != _PERSONAL_TENANT


def _validate_config(config):
    try:
        origin = _https_endpoint(config.get('oauth.home_url'))
        if urlsplit(origin).path not in ('', '/'):
            raise ValueError
    except ValueError:
        raise ConfigurationError('oauth.home_url', 'Microsoft Entra ID 登录需要 HTTPS 来源。') from None


class EntraProvider(_OIDCCodeProvider):
    provider_type = 'entra'
    provider_name = 'Microsoft Entra ID'
    scope = 'openid profile'
    login = OAuthLogin(
        label=provider_name,
        admin_label=provider_name,
        required=(
            OAuthField('tenant_id', '租户 ID', 'ENTRA_TENANT_ID', application_id=True, validator=_enterprise_tenant),
            OAuthField('client_id', '客户端 ID', 'ENTRA_CLIENT_ID', application_id=True, validator=_canonical_guid),
            OAuthField('client_secret', '客户端密钥', 'ENTRA_CLIENT_SECRET'),
            OAuthField('directory_attribute', '目录绑定属性', 'ENTRA_DIRECTORY_ATTRIBUTE',
                       validator=valid_directory_binding_attribute),
        ),
        active=lambda member: member.get('user_verified') is True,
        authorize=lambda provider, _home, uri, state, exchange: provider.authorization_config(uri, state, exchange),
        prepare=lambda provider: provider.prepare_exchange(),
        exchange=lambda provider, code, uri, exchange, issuer: provider.complete_exchange(code, uri, exchange, issuer),
        mapping_label='Microsoft Entra ID 目录绑定',
        validate=_validate_config,
        identity_fields=('directory_attribute',),
        directory_binding_field='directory_attribute',
    )
    config_extension = compatibility_credentials('entra', login, source=__file__)

    def __init__(self):
        settings = get_config().get_dict('oauth_providers.entra')
        tenant = _canonical_guid(settings.get('tenant_id'))
        client_id = _canonical_guid(settings.get('client_id'))
        secret = settings.get('client_secret')
        if (tenant is None or tenant == _PERSONAL_TENANT or client_id is None
                or not isinstance(secret, str) or not secret.strip()
                or not valid_directory_binding_attribute(settings.get('directory_attribute'))):
            raise ValueError('Invalid Microsoft Entra ID configuration')
        self.tenant = tenant
        tenant_url = f'{_AUTHORITY}/{tenant}'
        super().__init__(f'{tenant_url}/v2.0', client_id, secret, auth_method='client_secret_post')
        self._endpoints = {
            'authorization_endpoint': f'{tenant_url}/oauth2/v2.0/authorize',
            'token_endpoint': f'{tenant_url}/oauth2/v2.0/token',
            'jwks_uri': f'{tenant_url}/discovery/v2.0/keys',
        }
        self._requests = {
            ('GET', f'{self.issuer}/.well-known/openid-configuration'),
            ('POST', self._endpoints['token_endpoint']),
            ('GET', self._endpoints['jwks_uri']),
        }

    def prepare_exchange(self):
        exchange = super().prepare_exchange()
        if any(exchange[key] != endpoint for key, endpoint in self._endpoints.items()):
            raise ValueError('Unexpected Microsoft Entra ID discovery endpoint')
        exchange['userinfo_endpoint'] = None
        return exchange

    def authorization_config(self, redirect_uri, state, exchange):
        _https_endpoint(redirect_uri, query_allowed=True)
        return super().authorization_config(redirect_uri, state, exchange)

    def _request_json(self, method, url, **kwargs):
        if (method, url) not in self._requests:
            raise ValueError('Unexpected Microsoft Entra ID request endpoint')
        return super()._request_json(method, url, **kwargs)

    def _key_matches_issuer(self, key):
        return key.get('issuer', self.issuer) in (self.issuer, f'{_AUTHORITY}/{{tenantid}}/v2.0')

    def _verified_identity(self, claims, tokens, exchange):
        tenant = _canonical_guid(claims.get('tid'))
        object_id = _canonical_guid(claims.get('oid'))
        if (claims.get('ver') != '2.0' or claims.get('idtyp', 'user') != 'user'
                or tenant != self.tenant or object_id is None):
            raise ValueError('Invalid Microsoft Entra user identity')
        return f'{tenant}:{object_id}', {'user_verified': True}
