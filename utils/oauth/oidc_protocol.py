"""Shared OpenID Connect authorization-code and ID token handling."""

import secrets
from abc import abstractmethod
from base64 import urlsafe_b64encode
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit

import jwt
import requests
from django.utils.crypto import constant_time_compare

from utils.config.django_defaults import BASE_DIR
from utils.config.schema_runtime import canonical_host
from utils.logger_factory import get_logger
from utils.oauth.base_provider import BaseOAuthProvider
from utils.proxy_manager import get_proxies


logger = get_logger(__name__)


def parse_oidc_backchannel_origin(value):
    if not isinstance(value, str) or any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError("invalid OIDC backchannel origin")
    url = urlsplit(value)
    if (
        url.scheme != "https" or url.port == 0 or not url.hostname
        or url.username is not None or url.password is not None
        or url.path not in ("", "/") or any(char in value for char in "?#\\")
    ):
        raise ValueError("invalid OIDC backchannel origin")
    canonical_host(url.hostname)
    return url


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


class _OIDCCodeProvider(BaseOAuthProvider):
    scope = 'openid email'

    def __init__(self, issuer, client_id, client_secret, *, auth_method='client_secret_basic',
                 ca_file=None, backchannel=None):
        self.issuer = _https_endpoint(issuer)
        self._client_id = client_id
        self._client_secret = client_secret
        self.auth_method = auth_method
        self.ca_certs_file = str(Path(BASE_DIR) / ca_file) if ca_file else ''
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
            'scope': self.scope,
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
            identifier, profile = self._verified_identity(claims, tokens, exchange)
            return True, identifier, profile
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
            and self._key_matches_issuer(key)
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
        return claims

    def _key_matches_issuer(self, key):
        return True

    @abstractmethod
    def _verified_identity(self, claims, tokens, exchange):
        """Return the provider's verified identifier and profile after validating its ID token."""

    def get_user_detail(self, code: str, redirect_uri: str):
        # OIDC 必须带回与授权请求关联的 PKCE 和 nonce。
        return False, None, None

    def get_user_id_by_code(self, code: str):
        return False, None

    def get_user_detail_by_user_id(self, user_id: str):
        return False, None
