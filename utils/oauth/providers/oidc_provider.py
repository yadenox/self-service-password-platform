"""OpenID Connect 登录与 ID Token 校验。"""

import secrets
from base64 import urlsafe_b64encode
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit

import jwt
import requests
from django.utils.crypto import constant_time_compare

from utils.config import get_config
from utils.config.managed import ManagedField
from utils.config.django_defaults import BASE_DIR
from utils.config.django_runtime import _validate_oidc, parse_oidc_backchannel_origin
from utils.logger_factory import get_logger
from utils.oauth.base_provider import BaseOAuthProvider
from utils.oauth.login import OAuthField, OAuthLogin
from utils.proxy_manager import get_proxies

logger = get_logger(__name__)


def _https_endpoint(value: str, *, query_allowed: bool = False) -> str:
    if not isinstance(value, str) or any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError("Invalid OIDC HTTPS endpoint")
    parsed = urlsplit(value)
    if (
        parsed.scheme != 'https' or not parsed.hostname or parsed.port == 0 or parsed.username is not None
        or '#' in value or '\\' in value or (not query_allowed and '?' in value)
    ):
        raise ValueError("Invalid OIDC HTTPS endpoint")
    return value


def _endpoint_field(value):
    try:
        return not value or bool(_https_endpoint(value))
    except (TypeError, ValueError):
        return False


def _directory_identifier(oauth_id, member, exchange):
    email = member.get('email')
    if isinstance(email, str) and '@' in email and member.get('email_verified') is True:
        return True, email
    return False, '缺少已验证的邮箱'


class OIDCProvider(BaseOAuthProvider):
    provider_type = 'oidc'
    provider_name = '企业单点登录'
    login = OAuthLogin(
        label=provider_name,
        admin_label='OIDC', priority=10,
        required=(
            OAuthField('issuer', '发行者 URL', 'OIDC_ISSUER', application_id=True, validator=_endpoint_field),
            OAuthField('client_id', '客户端 ID', 'OIDC_CLIENT_ID', application_id=True),
            OAuthField('client_secret', '客户端密钥', 'OIDC_CLIENT_SECRET'),
            OAuthField('allowed_email_domains', '允许的邮箱域名', 'OIDC_ALLOWED_EMAIL_DOMAINS', kind='string_list'),
        ),
        active=lambda member: member.get('email_verified') is True,
        authorize=lambda provider, _home, uri, state, exchange: provider.authorization_config(uri, state, exchange),
        prepare=lambda provider: provider.prepare_exchange(),
        exchange=lambda provider, code, uri, exchange, issuer: provider.complete_exchange(code, uri, exchange, issuer),
        identifier=_directory_identifier,
        mapping_label='已验证的企业邮箱',
        validate=_validate_oidc,
        validate_managed=lambda baseline, config, prefix: _validate_oidc(config),
        identity_fields=('tenant_claim', 'tenant_value', 'backchannel_origin', 'ca_certs_file'),
    )
    config_extension = login.application_credentials(
        'client_secret',
        fields=(
            ManagedField('console_login', '允许通过 OIDC 验证目录管理员身份', 'boolean', default=False,
                         help_text='仅适用于已授权的目录管理员，须重新登录并完成多因素验证。目录匹配使用已验证的邮箱。'),
            ManagedField('backchannel_origin', '后端 HTTPS 来源', validator=_endpoint_field),
            ManagedField('ca_certs_file', 'OIDC CA 文件'),
            ManagedField('allowed_email_domains', '信任的邮箱域', 'string_list'),
            ManagedField('tenant_claim', '租户声明'),
            ManagedField('tenant_value', '租户标识'),
            ManagedField('token_endpoint_auth_method', '令牌端点认证方式',
                         help_text='可选 client_secret_basic 或 client_secret_post。'),
        ),
        targets=('issuer', 'client_id', 'backchannel_origin', 'tenant_claim', 'tenant_value',
                 'token_endpoint_auth_method'),
    )

    def __init__(self):
        settings = get_config().get_dict('oauth_providers.oidc')
        self.issuer = _https_endpoint(settings['issuer'])
        self._client_id = settings['client_id']
        self._client_secret = settings['client_secret']
        self.email_domains = {domain.lower() for domain in settings['allowed_email_domains']}
        self.tenant_claim = settings.get('tenant_claim')
        self.tenant_value = settings.get('tenant_value')
        self.auth_method = settings.get('token_endpoint_auth_method', 'client_secret_basic')
        ca_file = settings.get('ca_certs_file')
        self.ca_certs_file = str(Path(BASE_DIR) / ca_file) if ca_file else ''
        backchannel = settings.get('backchannel_origin')
        self.backchannel_origin = parse_oidc_backchannel_origin(backchannel) if backchannel else None
        self._issuer_url = urlsplit(self.issuer)
        self.proxies = get_proxies()

    @property
    def app_id(self) -> str:
        return self._client_id

    @property
    def corp_id(self) -> str:
        return self.issuer

    def _backend_url(self, value: str) -> str:
        value = _https_endpoint(value, query_allowed=True)
        if self.backchannel_origin is None:
            return value

        endpoint = urlsplit(value)
        issuer = self._issuer_url
        if (endpoint.hostname, endpoint.port or 443) != (issuer.hostname, issuer.port or 443):
            raise ValueError("OIDC backchannel endpoint is outside the issuer origin")
        return urlunsplit(endpoint._replace(netloc=self.backchannel_origin.netloc))

    def _request_json(self, method: str, url: str, *, access_token=None, **kwargs) -> dict:
        url = self._backend_url(url)
        headers = {'Accept': 'application/json'}
        proxies = self.proxies
        if self.backchannel_origin is not None:
            headers['Host'] = self._issuer_url.netloc
            proxies = {'https': '', 'all': ''}
        if access_token is not None:
            headers['Authorization'] = f'Bearer {access_token}'
        if self.ca_certs_file:
            kwargs['verify'] = self.ca_certs_file
        response = requests.request(
            method, url, timeout=(3, 10), proxies=proxies, allow_redirects=False,
            headers=headers, **kwargs,
        )
        if response.status_code != 200:
            raise ValueError("OIDC endpoint request failed")
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("Invalid OIDC endpoint response")
        return data

    def prepare_exchange(self) -> dict:
        discovery_url = f"{self.issuer.rstrip('/')}/.well-known/openid-configuration"
        metadata = self._request_json('GET', discovery_url)
        if metadata.get('issuer') != self.issuer:
            raise ValueError("OIDC discovery issuer mismatch")
        for field, required, default in (
            ('response_types_supported', 'code', []),
            ('id_token_signing_alg_values_supported', 'RS256', []),
            ('code_challenge_methods_supported', 'S256', ['S256']),
            ('token_endpoint_auth_methods_supported', self.auth_method, ['client_secret_basic']),
        ):
            advertised = metadata.get(field, default)
            if not isinstance(advertised, list) or required not in advertised:
                raise ValueError("OIDC discovery does not support the configured flow")

        exchange = {
            'issuer': self.issuer,
            'client_id': self._client_id,
            'authorization_endpoint': _https_endpoint(metadata['authorization_endpoint'], query_allowed=True),
            'token_endpoint': _https_endpoint(metadata['token_endpoint'], query_allowed=True),
            'jwks_uri': _https_endpoint(metadata['jwks_uri'], query_allowed=True),
            'userinfo_endpoint': (
                _https_endpoint(metadata['userinfo_endpoint'], query_allowed=True)
                if 'userinfo_endpoint' in metadata else None
            ),
            'issuer_parameter_required': metadata.get('authorization_response_iss_parameter_supported') is True,
            'nonce': secrets.token_urlsafe(32),
            'code_verifier': secrets.token_urlsafe(32),
        }
        if self.backchannel_origin is not None:
            for field in ('token_endpoint', 'jwks_uri', 'userinfo_endpoint'):
                if exchange[field]:
                    self._backend_url(exchange[field])
        return exchange

    def authorization_config(self, redirect_uri: str, state: str, exchange: dict) -> dict:
        verifier = exchange['code_verifier'].encode('ascii')
        challenge = urlsafe_b64encode(sha256(verifier).digest()).rstrip(b'=').decode('ascii')
        params = {
            'response_type': 'code',
            'response_mode': 'query',
            'client_id': self._client_id,
            'redirect_uri': redirect_uri,
            'scope': 'openid email',
            'state': state,
            'nonce': exchange['nonce'],
            'code_challenge': challenge,
            'code_challenge_method': 'S256',
        }
        endpoint = urlsplit(exchange['authorization_endpoint'])
        query = parse_qsl(endpoint.query, keep_blank_values=True)
        if any(name in params for name, _ in query):
            raise ValueError("OIDC authorization endpoint overrides flow parameters")
        authorization_url = urlunsplit(endpoint._replace(query=urlencode([*query, *params.items()])))
        return {
            'provider_type': self.provider_type,
            'provider_name': self.provider_name,
            'redirect_url': redirect_uri,
            'state': state,
            'authorization_url': authorization_url,
        }

    def complete_exchange(self, code: str, redirect_uri: str, exchange: dict, response_issuer: str | None):
        try:
            if exchange['issuer'] != self.issuer or exchange['client_id'] != self._client_id:
                raise ValueError("OIDC provider configuration changed")
            if (response_issuer is not None or exchange['issuer_parameter_required']) and response_issuer != self.issuer:
                raise ValueError("OIDC response issuer mismatch")

            data = {
                'grant_type': 'authorization_code',
                'code': code,
                'redirect_uri': redirect_uri,
                'code_verifier': exchange['code_verifier'],
            }
            kwargs = {}
            if self.auth_method == 'client_secret_post':
                data.update(client_id=self._client_id, client_secret=self._client_secret)
            else:
                kwargs['auth'] = (quote_plus(self._client_id), quote_plus(self._client_secret))

            tokens = self._request_json('POST', exchange['token_endpoint'], data=data, **kwargs)
            claims = self._validate_id_token(tokens['id_token'], exchange)
            email = self._verified_email(claims, tokens, exchange)
            return True, claims['sub'], {'email': email, 'email_verified': True}
        except (KeyError, TypeError, ValueError, jwt.PyJWTError, requests.RequestException):
            logger.warning("OIDC 登录验证失败")
            return False, None, None

    def _validate_id_token(self, token: str, exchange: dict) -> dict:
        header = jwt.get_unverified_header(token)
        if header.get('alg') != 'RS256' or header.get('crit'):
            raise ValueError("Unsupported OIDC ID Token header")
        kid = header.get('kid')
        if kid is not None and (not isinstance(kid, str) or not kid):
            raise ValueError("Invalid OIDC ID Token key identifier")
        jwks = self._request_json('GET', exchange['jwks_uri'])
        eligible = [
            key for key in jwks['keys']
            if isinstance(key, dict)
            and key.get('kty') == 'RSA'
            and key.get('use') in (None, 'sig')
            and key.get('alg') in (None, 'RS256')
            and ('key_ops' not in key or (isinstance(key['key_ops'], list) and 'verify' in key['key_ops']))
            and (kid is None or key.get('kid') == kid)
        ]
        if len(eligible) != 1:
            raise ValueError("Missing or ambiguous OIDC signing key")
        key = jwt.PyJWK.from_dict(eligible[0], algorithm='RS256').key
        claims = jwt.decode(
            token, key, algorithms=['RS256'], audience=self._client_id, issuer=self.issuer,
            options={
                'require': ['iss', 'sub', 'aud', 'iat', 'exp', 'nonce'],
                'enforce_minimum_key_length': True,
            },
        )
        audiences = claims['aud'] if isinstance(claims['aud'], list) else [claims['aud']]
        if audiences != [self._client_id] or ('azp' in claims and claims['azp'] != self._client_id):
            raise ValueError("Unexpected OIDC authorized client")
        if not claims['sub'] or not isinstance(claims['nonce'], str):
            raise ValueError("Invalid OIDC identity claims")
        if any(type(claims[name]) not in (int, float) for name in ('iat', 'exp', 'nbf') if name in claims):
            raise ValueError("Invalid OIDC token timestamp")
        if not constant_time_compare(claims['nonce'], exchange['nonce']):
            raise ValueError("OIDC nonce mismatch")
        if self.tenant_claim and claims.get(self.tenant_claim) != self.tenant_value:
            raise ValueError("OIDC tenant claim mismatch")
        return claims

    def _verified_email(self, claims: dict, tokens: dict, exchange: dict) -> str:
        email_claims = ('email', 'email_verified')
        if 'email_verified' in claims and claims['email_verified'] is not True:
            raise ValueError("OIDC email is unverified")
        if all(name in claims for name in email_claims):
            profile = claims
        else:
            token = tokens.get('access_token')
            token_type = tokens.get('token_type')
            endpoint = exchange['userinfo_endpoint']
            if not endpoint or not isinstance(token, str) or not token or not isinstance(token_type, str) or token_type.lower() != 'bearer':
                raise ValueError("OIDC UserInfo is unavailable")
            profile = self._request_json('GET', endpoint, access_token=token)
            if profile.get('sub') != claims['sub']:
                raise ValueError("OIDC UserInfo subject mismatch")
            if any(name in claims and profile.get(name) != claims[name] for name in email_claims):
                raise ValueError("OIDC email claims conflict")

        email = profile.get('email')
        if not isinstance(email, str) or profile.get('email_verified') is not True:
            raise ValueError("OIDC email is unverified")
        local, separator, domain = email.partition('@')
        if not local or not separator or domain.lower() not in self.email_domains or any(char.isspace() for char in email):
            raise ValueError("OIDC email is outside the configured domains")
        return email

    def get_user_detail(self, code: str, redirect_uri: str):
        # OIDC 必须带回与授权请求关联的 PKCE 和 nonce。
        return False, None, None

    def get_user_id_by_code(self, code: str):
        return False, None

    def get_user_detail_by_user_id(self, user_id: str):
        return False, None
