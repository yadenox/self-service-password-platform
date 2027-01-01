"""SAML service-provider configuration and validation for a deployment-pinned IdP."""

import base64
import json
from datetime import datetime, timezone
from hashlib import sha256
from time import time
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, RSAPublicKey
from lxml import etree
from onelogin.saml2.auth import OneLogin_Saml2_Auth
from onelogin.saml2.constants import OneLogin_Saml2_Constants as SAML
from onelogin.saml2.utils import OneLogin_Saml2_Utils

from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.oauth.base_provider import BaseOAuthProvider
from utils.oauth.login import OAuthField, OAuthLogin, valid_directory_binding_attribute
from utils.oauth.saml_contract import MAX_RESPONSE_BYTES, PROVIDER, RESPONSE_MAX_AGE


_CLOCK_SKEW = 60
_PERSISTENT = SAML.NAMEID_PERSISTENT
_NS = {'saml': SAML.NS_SAML, 'samlp': SAML.NS_SAMLP, 'ds': SAML.NS_DS}
_C14N = {
    'http://www.w3.org/TR/2001/REC-xml-c14n-20010315',
    'http://www.w3.org/2001/10/xml-exc-c14n#',
    'http://www.w3.org/2006/12/xml-c14n11',
}
_TRANSFORMS = _C14N | {'http://www.w3.org/2000/09/xmldsig#enveloped-signature'}
_SIGNATURE_METHODS = {SAML.RSA_SHA256, SAML.RSA_SHA384, SAML.RSA_SHA512}
_DIGEST_METHODS = {SAML.SHA256, SAML.SHA384, SAML.SHA512}


def _url(value, schemes, *, origin=False):
    if (not isinstance(value, str) or not value or len(value) > 1024 or '\\' in value
            or any(char.isspace() or not char.isprintable() for char in value)):
        return False
    try:
        parsed = urlsplit(value)
        if parsed.port == 0:
            return False
    except ValueError:
        return False
    if parsed.scheme not in schemes or parsed.fragment or parsed.username is not None or parsed.password is not None:
        return False
    if parsed.scheme == 'urn':
        return bool(parsed.path) and not parsed.netloc and not parsed.query
    return bool(parsed.hostname) and (not origin or (parsed.path in ('', '/') and not parsed.query))


def _entity_id(value):
    return _url(value, ('http', 'https', 'urn'))


def _sso_url(value):
    return _url(value, ('https',)) and not urlsplit(value).query


def _certificate(value):
    if not isinstance(value, str) or len(value) > 8192:
        raise ValueError('Invalid SAML certificate')
    certificate = x509.load_pem_x509_certificate(value.encode('ascii'))
    key = certificate.public_key()
    if not isinstance(key, RSAPublicKey) or key.key_size < 2048:
        raise ValueError('Unsupported SAML certificate key')
    return certificate


def _signing_certs(values):
    if not isinstance(values, list) or not 1 <= len(values) <= 4:
        raise ValueError('Invalid SAML signing certificate list')
    return [_certificate(value) for value in values]


def _validate_cert_list(values):
    try:
        return bool(_signing_certs(values))
    except ValueError:
        return False


def _certificate_current(certificate, now):
    return certificate.not_valid_before_utc <= now < certificate.not_valid_after_utc


def _validate(config):
    if not _url(config.get('oauth.home_url'), ('https',), origin=True):
        raise ConfigurationError('oauth.home_url', 'SAML 登录需要 HTTPS 来源。')
    SamlProvider(config)


def _unsupported_oauth(*args):
    raise ValueError('SAML requires the dedicated assertion consumer')


def _parse_response(encoded):
    if not isinstance(encoded, str) or not 1 <= len(encoded) <= MAX_RESPONSE_BYTES * 4 // 3 + 4:
        raise ValueError('Invalid SAML response size')
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError('Invalid SAML response size')
    parser = etree.XMLParser(
        resolve_entities=False, load_dtd=False, no_network=True, huge_tree=False,
        remove_comments=True, remove_pis=True,
    )
    node = etree.fromstring(raw, parser)
    if node.getroottree().docinfo.doctype or node.tag != f'{{{SAML.NS_SAMLP}}}Response':
        raise ValueError('Invalid SAML response document')
    return node


def _one(node, path):
    elements = node.findall(path, namespaces=_NS)
    if len(elements) != 1:
        raise ValueError('Missing or ambiguous SAML element')
    return elements[0]


def _signature(node):
    signature = _one(node, 'ds:Signature')
    signed_info = _one(signature, 'ds:SignedInfo')
    reference = _one(signed_info, 'ds:Reference')
    node_id = node.get('ID', '')
    if not node_id or len(node_id) > 256 or reference.get('URI') != f'#{node_id}':
        raise ValueError('Invalid SAML signature reference')
    if (_one(signed_info, 'ds:CanonicalizationMethod').get('Algorithm') not in _C14N
            or _one(signed_info, 'ds:SignatureMethod').get('Algorithm') not in _SIGNATURE_METHODS
            or _one(reference, 'ds:DigestMethod').get('Algorithm') not in _DIGEST_METHODS
            or any(
                transform.get('Algorithm') not in _TRANSFORMS
                for transform in _one(reference, 'ds:Transforms').findall('ds:Transform', namespaces=_NS)
            )):
        raise ValueError('Unsupported SAML signature algorithms')
    return node_id


def _valid_times(node, *, issued=None):
    now = time()
    if issued is not None:
        instant = OneLogin_Saml2_Utils.parse_SAML_to_time(issued)
        return now - RESPONSE_MAX_AGE <= instant <= now + _CLOCK_SKEW
    end = node.get('NotOnOrAfter')
    start = node.get('NotBefore')
    return bool(end and OneLogin_Saml2_Utils.parse_SAML_to_time(end) > now and (
        not start or OneLogin_Saml2_Utils.parse_SAML_to_time(start) <= now + _CLOCK_SKEW
    ))


class SamlProvider(BaseOAuthProvider):
    provider_type = PROVIDER
    provider_name = 'SAML 2.0'
    login = OAuthLogin(
        label=provider_name,
        required=(
            OAuthField('idp_entity_id', 'IdP Entity ID', 'SAML_IDP_ENTITY_ID', application_id=True, validator=_entity_id),
            OAuthField('idp_sso_url', 'IdP SSO URL', 'SAML_IDP_SSO_URL', application_id=True, validator=_sso_url),
            OAuthField('sp_entity_id', 'SP Entity ID', 'SAML_SP_ENTITY_ID', application_id=True, validator=_entity_id),
            OAuthField('idp_signing_certificates', 'IdP 签名证书', kind='string_list', validator=_validate_cert_list),
            OAuthField('directory_attribute', '目录绑定属性', 'SAML_DIRECTORY_ATTRIBUTE',
                       validator=valid_directory_binding_attribute),
        ),
        active=lambda member: member.get('user_verified') is True,
        authorize=_unsupported_oauth,
        validate=_validate,
        protocol='saml',
        identity_fields=('directory_attribute',),
        directory_binding_field='directory_attribute',
        directory_binding_namespace=PROVIDER,
        mapping_label='SAML 目录绑定',
    )

    def __init__(self, config=None):
        config = get_config() if config is None else config
        values = config.get_dict('oauth_providers.saml')
        for field in self.login.required:
            if not field.configured(values.get(field.name)):
                raise ConfigurationError(f'oauth_providers.saml.{field.name}', f'请填写有效的 {field.label}。')
        self.issuer = values['idp_entity_id']
        self.sso_url = values['idp_sso_url']
        self._sp_entity_id = values['sp_entity_id']
        self.directory_attribute = values['directory_attribute']
        now = datetime.now(timezone.utc)
        certs = _signing_certs(values['idp_signing_certificates'])
        self.certificates = [cert.public_bytes(serialization.Encoding.PEM).decode('ascii') for cert in certs
                             if _certificate_current(cert, now)]
        if not self.certificates:
            raise ConfigurationError('oauth_providers.saml.idp_signing_certificates', '至少需要一个有效期内的 IdP 签名证书。')
        self.sp_certificate = values.get('sp_signing_certificate', '')
        self._private_key = values.get('sp_signing_private_key', '')
        if self.sp_certificate or self._private_key:
            try:
                sp_cert = _certificate(self.sp_certificate)
                if not isinstance(self._private_key, str) or len(self._private_key) > 16384:
                    raise ValueError
                private_key = serialization.load_pem_private_key(self._private_key.encode('ascii'), password=None)
                if (not isinstance(private_key, RSAPrivateKey) or not _certificate_current(sp_cert, now)
                        or private_key.public_key().public_numbers() != sp_cert.public_key().public_numbers()):
                    raise ValueError
            except (TypeError, ValueError):
                raise ConfigurationError('oauth_providers.saml.sp_signing_private_key',
                                         'SP 签名证书和私钥必须成对配置且相互匹配。') from None
        settings = (self.issuer, self.sso_url, self.app_id, self.directory_attribute, self.certificates,
                    self.sp_certificate)
        self.settings_fingerprint = sha256(json.dumps(settings, ensure_ascii=False).encode()).hexdigest()

    @property
    def corp_id(self):
        return self.issuer

    @property
    def app_id(self):
        return self._sp_entity_id

    def get_user_detail(self, code, redirect_uri):
        return False, None, None

    def get_user_id_by_code(self, code):
        return False, None

    def get_user_detail_by_user_id(self, user_id):
        return False, None

    def _auth(self, acs, response=None):
        uri = urlsplit(acs)
        request = {'https': 'on', 'http_host': uri.netloc, 'script_name': uri.path, 'get_data': {},
                   'post_data': {'SAMLResponse': response} if response is not None else {}}
        settings = {
            'strict': True,
            'debug': False,
            'sp': {
                'entityId': self.app_id,
                'assertionConsumerService': {'url': acs, 'binding': SAML.BINDING_HTTP_POST},
                'NameIDFormat': _PERSISTENT,
                'x509cert': self.sp_certificate,
                'privateKey': self._private_key,
            },
            'idp': {
                'entityId': self.issuer,
                'singleSignOnService': {'url': self.sso_url, 'binding': SAML.BINDING_HTTP_REDIRECT},
                'x509certMulti': {'signing': self.certificates},
            },
            'security': {
                'authnRequestsSigned': bool(self._private_key),
                'wantMessagesSigned': True,
                'wantAssertionsSigned': True,
                'wantAttributeStatement': False,
                'requestedAuthnContext': False,
                'rejectDeprecatedAlgorithm': True,
                'signatureAlgorithm': SAML.RSA_SHA256,
                'digestAlgorithm': SAML.SHA256,
            },
        }
        return OneLogin_Saml2_Auth(request, settings)

    def begin(self, acs, relay, *, force_authn=False):
        auth = self._auth(acs)
        location = auth.login(return_to=relay, force_authn=force_authn)
        return location, auth.get_last_request_id()

    def metadata(self, acs):
        settings = self._auth(acs).get_settings()
        payload = settings.get_sp_metadata()
        if settings.validate_metadata(payload):
            raise ValueError('Invalid generated SP metadata')
        return payload

    def identity(self, acs, request_id, encoded):
        node = _parse_response(encoded)
        assertion = _one(node, 'saml:Assertion')
        response_id, assertion_id = _signature(node), _signature(assertion)
        if (len(node.findall('.//ds:Signature', namespaces=_NS)) != 2
                or len(node.findall('.//saml:Assertion', namespaces=_NS)) != 1
                or node.find('.//saml:EncryptedAssertion', namespaces=_NS) is not None
                or response_id == assertion_id):
            raise ValueError('Ambiguous SAML response content')

        conditions = _one(assertion, 'saml:Conditions')
        audience = _one(_one(conditions, 'saml:AudienceRestriction'), 'saml:Audience')
        if any(item.tag not in (f'{{{SAML.NS_SAML}}}AudienceRestriction', f'{{{SAML.NS_SAML}}}OneTimeUse')
               for item in conditions):
            raise ValueError('Unsupported SAML assertion condition')
        subject = _one(assertion, 'saml:Subject')
        confirmation = _one(subject, 'saml:SubjectConfirmation')
        data = _one(confirmation, 'saml:SubjectConfirmationData')
        name_id = _one(subject, 'saml:NameID')
        if (not request_id or node.get('InResponseTo') != request_id or data.get('InResponseTo') != request_id
                or node.get('Destination') != acs or data.get('Recipient') != acs
                or _one(node, 'saml:Issuer').text != self.issuer or _one(assertion, 'saml:Issuer').text != self.issuer
                or audience.text != self.app_id or not conditions.get('NotBefore')
                or confirmation.get('Method') != SAML.CM_BEARER or not _valid_times(conditions)
                or not _valid_times(data) or not node.get('IssueInstant') or not assertion.get('IssueInstant')
                or not _valid_times(node, issued=node.get('IssueInstant'))
                or not _valid_times(assertion, issued=assertion.get('IssueInstant'))
                or name_id.get('Format') != _PERSISTENT
                or name_id.get('NameQualifier', self.issuer) != self.issuer
                or name_id.get('SPNameQualifier', self.app_id) != self.app_id):
            raise ValueError('SAML assertion does not match the pending request')

        auth = self._auth(acs, encoded)
        auth.process_response(request_id=request_id)
        if (not auth.is_authenticated() or auth.get_errors()
                or auth.get_last_message_id() != response_id or auth.get_last_assertion_id() != assertion_id
                or auth.get_last_response_in_response_to() != request_id):
            raise ValueError('Untrusted SAML response')
        value = auth.get_nameid()
        if (not isinstance(value, str) or value != name_id.text or not 1 <= len(value) <= 1024
                or value != value.strip() or not value.isprintable()):
            raise ValueError('Invalid SAML subject')
        scope_hash = sha256(self.issuer.encode()).hexdigest()
        subject_hash = sha256(value.encode()).hexdigest()
        return f'saml:{scope_hash}:{subject_hash}', response_id, assertion_id
