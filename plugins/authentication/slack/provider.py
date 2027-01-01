"""Sign in with Slack using one configured workspace and directory binding."""

import re
from urllib.parse import urlencode, urlsplit

from utils.config import get_config
from utils.config.authentication_schema import compatibility_credentials
from utils.config.config_manager import ConfigurationError
from utils.oauth.login import OAuthField, OAuthLogin, valid_directory_binding_attribute
from utils.oauth.oidc_protocol import _OIDCCodeProvider, _https_endpoint


_ISSUER = 'https://slack.com'
_DISCOVERY = f'{_ISSUER}/.well-known/openid-configuration'
_ENDPOINTS = {
    'authorization_endpoint': f'{_ISSUER}/openid/connect/authorize',
    'token_endpoint': f'{_ISSUER}/api/openid.connect.token',
    'jwks_uri': f'{_ISSUER}/openid/connect/keys',
}
_REQUESTS = {('GET', _DISCOVERY), ('POST', _ENDPOINTS['token_endpoint']), ('GET', _ENDPOINTS['jwks_uri'])}
_WORKSPACE_ID = re.compile(r'T[A-Z0-9]{1,63}')
_SUBJECT = re.compile(r'[A-Za-z0-9_-]{1,120}')


def _workspace_id(value):
    return isinstance(value, str) and bool(_WORKSPACE_ID.fullmatch(value))


def _validate_config(config):
    try:
        origin = _https_endpoint(config.get('oauth.home_url'))
        if urlsplit(origin).path not in ('', '/'):
            raise ValueError
    except ValueError:
        raise ConfigurationError('oauth.home_url', 'Slack 登录需要 HTTPS 来源。') from None


class SlackProvider(_OIDCCodeProvider):
    provider_type = 'slack'
    provider_name = 'Slack'
    scope = 'openid'
    login = OAuthLogin(
        label=provider_name,
        required=(
            OAuthField('workspace_id', 'Slack 工作区 ID', 'SLACK_SIGNIN_WORKSPACE_ID',
                       application_id=True, validator=_workspace_id),
            OAuthField('client_id', '客户端 ID', 'SLACK_SIGNIN_CLIENT_ID', application_id=True),
            OAuthField('client_secret', '客户端密钥', 'SLACK_SIGNIN_CLIENT_SECRET'),
            OAuthField('directory_attribute', '目录绑定属性', 'SLACK_SIGNIN_DIRECTORY_ATTRIBUTE',
                       validator=valid_directory_binding_attribute),
        ),
        active=lambda member: member.get('user_verified') is True,
        authorize=lambda provider, _home, uri, state, exchange: provider.authorization_config(uri, state, exchange),
        prepare=lambda provider: provider.prepare_exchange(),
        exchange=lambda provider, code, uri, exchange, issuer: provider.complete_exchange(code, uri, exchange, issuer),
        mapping_label='Slack 工作区与用户标识绑定',
        validate=_validate_config,
        identity_fields=('directory_attribute',),
        directory_binding_field='directory_attribute',
        directory_binding_namespace='slack',
    )
    config_extension = compatibility_credentials('slack', login, source=__file__)

    def __init__(self):
        config = get_config()
        self.login.validate_config(config, self.provider_type)
        settings = config.get_dict('oauth_providers.slack')
        super().__init__(_ISSUER, settings['client_id'], settings['client_secret'])
        self._workspace_id = settings['workspace_id']

    def prepare_exchange(self):
        exchange = super().prepare_exchange()
        if any(exchange[key] != endpoint for key, endpoint in _ENDPOINTS.items()):
            raise ValueError('Unexpected Slack discovery endpoint')
        exchange['userinfo_endpoint'] = None
        return exchange

    def authorization_config(self, redirect_uri, state, exchange):
        _https_endpoint(redirect_uri, query_allowed=True)
        config = super().authorization_config(redirect_uri, state, exchange)
        config['authorization_url'] += '&' + urlencode({'team': self._workspace_id})
        return config

    def _request_json(self, method, url, **kwargs):
        if (method, url) not in _REQUESTS:
            raise ValueError('Unexpected Slack request endpoint')
        response = super()._request_json(method, url, **kwargs)
        if method == 'POST' and (response.get('ok') is not True or 'error' in response):
            raise ValueError('Slack declined the token exchange')
        return response

    def _verified_identity(self, claims, _tokens, _exchange):
        subject = claims['sub']
        if claims.get('https://slack.com/team_id') != self._workspace_id or not _SUBJECT.fullmatch(subject):
            raise ValueError('Invalid Slack workspace or subject')
        return f'slack:{self._workspace_id}:{subject}', {'user_verified': True}
