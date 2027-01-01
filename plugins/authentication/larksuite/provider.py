"""Lark International sign-in for enterprise custom apps."""

import re
import secrets
from base64 import urlsafe_b64encode
from hashlib import sha256
from urllib.parse import urlsplit

import requests

from utils.config import get_config
from utils.config.authentication_schema import compatibility_credentials
from utils.config.config_manager import ConfigurationError
from utils.logger_factory import get_logger
from utils.oauth.base_provider import BaseOAuthProvider
from utils.oauth.login import OAuthField, OAuthLogin, authorization_url
from utils.oauth.feishu_protocol import FeishuAPIClient, _active

logger = get_logger(__name__)

_ACCOUNTS = 'https://accounts.larksuite.com'
_SECTION = 'oauth_providers.larksuite'
_TRUST_FIELD = 'trust_user_id_mapping'
_TENANT_KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')
_OPEN_ID = re.compile(r'ou[-_][A-Za-z0-9_-]{1,128}')
_DIRECTORY_USER_ID = re.compile(r'[A-Za-z0-9_.-]{1,64}')
_VERIFIER = re.compile(r'[A-Za-z0-9_-]{43}')


def _is_https_url(value):
    if not isinstance(value, str) or any(char.isspace() or ord(char) < 32 for char in value):
        return False
    try:
        url = urlsplit(value)
        return (url.scheme == 'https' and bool(url.hostname) and url.port != 0
                and url.username is None and '#' not in value and '\\' not in value)
    except ValueError:
        return False


def _validate_config(config):
    if config.get(f'{_SECTION}.{_TRUST_FIELD}') is not True:
        raise ConfigurationError(f'{_SECTION}.{_TRUST_FIELD}', '请确认 Lark User ID 与目录登录名一一对应。')
    if not _is_https_url(config.get('oauth.home_url')):
        raise ConfigurationError('oauth.home_url', 'Lark 认证需要 HTTPS 来源。')


def _accepts_exchange(exchange):
    verifier = exchange.get('code_verifier')
    return isinstance(verifier, str) and bool(_VERIFIER.fullmatch(verifier))


def _authorization(provider, _home_url, redirect_uri, state, exchange):
    if not _is_https_url(redirect_uri):
        raise ValueError('Lark authorization requires an HTTPS callback')
    verifier = exchange['code_verifier'].encode('ascii')
    challenge = urlsafe_b64encode(sha256(verifier).digest()).rstrip(b'=').decode('ascii')
    return {'authorization_url': authorization_url(
        f'{_ACCOUNTS}/open-apis/authen/v1/authorize',
        client_id=provider.app_id, redirect_uri=redirect_uri, response_type='code',
        state=state, code_challenge=challenge, code_challenge_method='S256',
    )}


def _identifier(_oauth_id, member, _exchange):
    user_id = member.get('user_id')
    if isinstance(user_id, str) and _DIRECTORY_USER_ID.fullmatch(user_id):
        return True, user_id
    return False, '缺少有效的 Lark User ID'


class LarkSuiteAPIClient(FeishuAPIClient):
    BASE_URL = 'https://open.larksuite.com/open-apis'
    TOKEN_NAMESPACE = 'larksuite'

    def exchange_user_token(self, code, redirect_uri, verifier):
        response = requests.request(
            'POST', f'{_ACCOUNTS}/oauth/v3/token', proxies=self.proxies, timeout=10,
            allow_redirects=False, data={
                'grant_type': 'authorization_code',
                'client_id': self.app_id,
                'client_secret': self.app_secret,
                'code': code,
                'redirect_uri': redirect_uri,
                'code_verifier': verifier,
            },
        )
        if response.status_code != 200:
            raise ValueError('Lark user token request failed')
        result = response.json()
        if not isinstance(result, dict) or 'error' in result or 'error_description' in result:
            raise ValueError('Invalid Lark user token response')
        code = result.get('code', 0)
        token_type = result.get('token_type')
        token = result.get('access_token')
        if (
            type(code) not in (int, str) or code not in (0, '0')
            or not isinstance(token_type, str) or token_type.lower() != 'bearer'
            or not isinstance(token, str) or not token
        ):
            raise ValueError('Lark bearer token unavailable')
        return token


class LarkSuiteProvider(BaseOAuthProvider):
    provider_name = 'Lark'
    provider_type = 'larksuite'
    login = OAuthLogin(
        label=provider_name,
        required=(
            OAuthField('app_id', '应用 ID', 'LARKSUITE_APP_ID', application_id=True),
            OAuthField('tenant_key', 'Lark 租户标识', 'LARKSUITE_TENANT_KEY', application_id=True,
                       validator=lambda value: bool(_TENANT_KEY.fullmatch(value))),
            OAuthField('app_secret', '应用 Secret', 'LARKSUITE_APP_SECRET'),
        ),
        active=_active,
        authorize=_authorization,
        prepare=lambda provider: {'code_verifier': secrets.token_urlsafe(32)},
        accepts_exchange=_accepts_exchange,
        exchange=lambda provider, code, uri, exchange, issuer: provider.complete_exchange(code, uri, exchange, issuer),
        identifier=_identifier,
        map_username=lambda identifier, exchange: (True, identifier),
        mapping_label='已核对的 Lark User ID',
        validate=_validate_config,
        identity_fields=(_TRUST_FIELD,),
    )
    config_extension = compatibility_credentials('larksuite', login, source=__file__)

    def __init__(self):
        config = get_config()
        self.login.validate_config(config, self.provider_type)
        settings = config.get_dict(_SECTION)
        self._app_id = settings['app_id']
        self._tenant_key = settings['tenant_key']
        self._client = LarkSuiteAPIClient(self._app_id, settings['app_secret'])

    @property
    def app_id(self):
        return self._app_id

    @property
    def corp_id(self):
        return self._tenant_key

    def complete_exchange(self, code, redirect_uri, exchange, issuer):
        if issuer not in (None, _ACCOUNTS) or not _accepts_exchange(exchange) or not _is_https_url(redirect_uri):
            return False, None, None
        try:
            token = self._client.exchange_user_token(code, redirect_uri, exchange['code_verifier'])
            profile = self._client.get_user_info(token)
            if profile.get('tenant_key') != self._tenant_key:
                return False, None, None
            open_id = profile.get('open_id')
            if not isinstance(open_id, str) or not _OPEN_ID.fullmatch(open_id):
                return False, None, None
            member = self._client.get_employee(open_id)
            if member.get('open_id') != open_id:
                return False, None, None
            return True, open_id, {'status': member.get('status'), 'user_id': member.get('user_id')}
        except (AttributeError, KeyError, ValueError, TypeError, RuntimeError, requests.RequestException):
            logger.warning('[Lark] OAuth 请求失败')
        return False, None, None

    def get_user_detail(self, code, redirect_uri):
        return False, None, None

    def get_user_id_by_code(self, code):
        return False, None

    def get_user_detail_by_user_id(self, user_id):
        return False, None
