"""LINE WORKS confidential-client sign-in against one tenant's signing keys."""

import re
import secrets
from urllib.parse import urlsplit

import jwt
import requests

from utils.config import get_config
from utils.config.authentication_schema import compatibility_credentials
from utils.config.config_manager import ConfigurationError
from utils.logger_factory import get_logger
from utils.oauth.login import OAuthField, OAuthLogin, authorization_url, valid_directory_binding_attribute
from utils.oauth.oidc_protocol import _OIDCCodeProvider, _https_endpoint


logger = get_logger(__name__)
_ISSUER = 'https://auth.worksmobile.com'
_AUTHORIZE = f'{_ISSUER}/oauth2/v2.0/authorize'
_TOKEN = f'{_ISSUER}/oauth2/v2.0/token'
_TENANT_ID = re.compile(r'[1-9][0-9]{0,19}')
_SUBJECT = re.compile(r'[A-Za-z0-9_-]{1,120}')


def _tenant_id(value):
    return isinstance(value, str) and bool(_TENANT_ID.fullmatch(value))


def _validate_config(config):
    try:
        origin = _https_endpoint(config.get('oauth.home_url'))
        if urlsplit(origin).path not in ('', '/'):
            raise ValueError
    except ValueError:
        raise ConfigurationError('oauth.home_url', 'LINE WORKS 登录需要 HTTPS 来源。') from None


class LineWorksProvider(_OIDCCodeProvider):
    provider_type = 'lineworks'
    provider_name = 'LINE WORKS'
    scope = 'openid'
    login = OAuthLogin(
        label=provider_name,
        required=(
            OAuthField('tenant_id', 'LINE WORKS 租户 ID', 'LINEWORKS_SIGNIN_TENANT_ID',
                       application_id=True, validator=_tenant_id),
            OAuthField('client_id', '客户端 ID', 'LINEWORKS_SIGNIN_CLIENT_ID', application_id=True),
            OAuthField('client_secret', '客户端密钥', 'LINEWORKS_SIGNIN_CLIENT_SECRET'),
            OAuthField('directory_attribute', '目录绑定属性', 'LINEWORKS_SIGNIN_DIRECTORY_ATTRIBUTE',
                       validator=valid_directory_binding_attribute),
        ),
        active=lambda member: member.get('user_verified') is True,
        authorize=lambda provider, _home, uri, state, exchange: provider.authorization_config(uri, state, exchange),
        prepare=lambda provider: provider.prepare_exchange(),
        exchange=lambda provider, code, uri, exchange, issuer: provider.complete_exchange(code, uri, exchange, issuer),
        mapping_label='LINE WORKS 租户与用户标识绑定',
        validate=_validate_config,
        identity_fields=('directory_attribute',),
        directory_binding_field='directory_attribute',
        directory_binding_namespace='lineworks',
    )
    config_extension = compatibility_credentials('lineworks', login, source=__file__)

    def __init__(self):
        config = get_config()
        self.login.validate_config(config, self.provider_type)
        settings = config.get_dict('oauth_providers.lineworks')
        self._tenant_id = settings['tenant_id']
        super().__init__(_ISSUER, settings['client_id'], settings['client_secret'], auth_method='client_secret_post')
        self._discovery = f'{_ISSUER}/{self._tenant_id}/.well-known/openid-configuration'
        self._jwks = f'{_ISSUER}/oauth2/v2.0/certs/{self._tenant_id}'
        self._requests = {('GET', self._discovery), ('POST', _TOKEN), ('GET', self._jwks)}

    def prepare_exchange(self):
        metadata = self._request_json('GET', self._discovery)
        expected = {
            'issuer': _ISSUER, 'authorization_endpoint': _AUTHORIZE, 'token_endpoint': _TOKEN, 'jwks_uri': self._jwks,
        }
        if any(metadata.get(key) != value for key, value in expected.items()):
            raise ValueError('Unexpected LINE WORKS discovery endpoint')
        for field, required, default in (
            ('scopes_supported', self.scope, []),
            ('response_types_supported', 'code', []),
            ('response_modes_supported', 'query', ['query']),
            ('grant_types_supported', 'authorization_code', []),
            ('id_token_signing_alg_values_supported', 'RS256', []),
            ('token_endpoint_auth_methods_supported', self.auth_method, []),
        ):
            advertised = metadata.get(field, default)
            if not isinstance(advertised, list) or required not in advertised:
                raise ValueError('LINE WORKS discovery does not support the configured flow')
        return {
            'client_id': self.app_id, 'jwks_uri': self._jwks, 'nonce': secrets.token_urlsafe(32),
            'issuer_parameter_required': metadata.get('authorization_response_iss_parameter_supported') is True,
        }

    def authorization_config(self, redirect_uri, state, exchange):
        _https_endpoint(redirect_uri, query_allowed=True)
        return {'authorization_url': authorization_url(
            _AUTHORIZE, response_type='code', client_id=self.app_id, redirect_uri=redirect_uri,
            scope=self.scope, state=state, nonce=exchange['nonce'],
        )}

    def complete_exchange(self, code, redirect_uri, exchange, response_issuer):
        # LINE WORKS documents a confidential authorization-code flow with nonce.
        # This adapter never consumes an access token or invokes UserInfo.
        try:
            if exchange['client_id'] != self.app_id or exchange['jwks_uri'] != self._jwks:
                raise ValueError('LINE WORKS provider configuration changed')
            if (response_issuer is not None or exchange['issuer_parameter_required']) and response_issuer != _ISSUER:
                raise ValueError('LINE WORKS response issuer mismatch')
            _https_endpoint(redirect_uri, query_allowed=True)
            tokens = self._request_json('POST', _TOKEN, data={
                'grant_type': 'authorization_code', 'client_id': self.app_id, 'client_secret': self._client_secret,
                'redirect_uri': redirect_uri, 'code': code,
            })
            if 'error' in tokens:
                raise ValueError('LINE WORKS declined the token exchange')
            id_token = tokens['id_token']
            header = jwt.get_unverified_header(id_token)
            if header.get('typ') != 'JWT' or not header.get('kid'):
                raise ValueError('Invalid LINE WORKS ID token header')
            claims = self._validate_id_token(id_token, exchange)
            identifier, member = self._verified_identity(claims, tokens, exchange)
            return True, identifier, member
        except (KeyError, TypeError, ValueError, jwt.PyJWTError, requests.RequestException):
            logger.warning('LINE WORKS 登录验证失败')
            return False, None, None

    def _request_json(self, method, url, **kwargs):
        if (method, url) not in self._requests:
            raise ValueError('Unexpected LINE WORKS request endpoint')
        return super()._request_json(method, url, **kwargs)

    def _verified_identity(self, claims, _tokens, _exchange):
        subject = claims['sub']
        if not _SUBJECT.fullmatch(subject):
            raise ValueError('Invalid LINE WORKS subject')
        return f'lineworks:{self._tenant_id}:{subject}', {'user_verified': True}
