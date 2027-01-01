"""OpenID Connect 登录与 ID Token 校验。"""

from utils.config import get_config
from utils.config.authentication_schema import compatibility_credentials
from utils.oauth.login import OAuthField, OAuthLogin
from utils.oauth.oidc_protocol import _OIDCCodeProvider, _https_endpoint, requests as requests

from .validation import validate_oidc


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


class OIDCProvider(_OIDCCodeProvider):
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
        validate=validate_oidc,
        validate_managed=lambda baseline, config, prefix: validate_oidc(config),
        identity_fields=('tenant_claim', 'tenant_value', 'backchannel_origin', 'ca_certs_file'),
    )
    config_extension = compatibility_credentials(
        'oidc', login, source=__file__, validators={'backchannel_origin': _endpoint_field},
    )

    def __init__(self):
        settings = get_config().get_dict('oauth_providers.oidc')
        super().__init__(
            settings['issuer'], settings['client_id'], settings['client_secret'],
            auth_method=settings.get('token_endpoint_auth_method', 'client_secret_basic'),
            ca_file=settings.get('ca_certs_file'), backchannel=settings.get('backchannel_origin'),
        )
        self.email_domains = {domain.lower() for domain in settings['allowed_email_domains']}
        self.tenant_claim = settings.get('tenant_claim')
        self.tenant_value = settings.get('tenant_value')

    def _validate_id_token(self, token, exchange):
        claims = super()._validate_id_token(token, exchange)
        if self.tenant_claim and claims.get(self.tenant_claim) != self.tenant_value:
            raise ValueError("OIDC tenant claim mismatch")
        return claims

    def _verified_identity(self, claims, tokens, exchange):
        email = self._verified_email(claims, tokens, exchange)
        return claims['sub'], {'email': email, 'email_verified': True}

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
