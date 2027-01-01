from base64 import b64decode, b64encode
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit
import zlib

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings
from django.core.cache import cache
from django.test import Client, SimpleTestCase, override_settings
from lxml import etree
from onelogin.saml2.constants import OneLogin_Saml2_Constants as SAML
from onelogin.saml2.utils import OneLogin_Saml2_Utils

from utils.config import get_config


ORIGIN = 'https://sp.example.test'
ISSUER = 'https://idp.example.test/saml'
SSO = 'https://idp.example.test/login'
ENTITY_ID = 'urn:example:password-service'
ACS_PATH = '/sso/saml/default/acs'
ACS = ORIGIN + ACS_PATH
SUBJECT = 'employee-immutable-subject'
ID_TOKEN_FORMAT = SAML.NAMEID_PERSISTENT
COOKIE = '__Host-sspp_saml'


def _keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    issuer = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, 'IdP test fixture')])
    cert = (x509.CertificateBuilder().subject_name(issuer).issuer_name(issuer).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1)).sign(key, hashes.SHA256()))
    return (
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                          serialization.NoEncryption()).decode(),
        cert.public_bytes(serialization.Encoding.PEM).decode(),
    )


def _timestamp(offset=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=offset)).strftime('%Y-%m-%dT%H:%M:%SZ')


def _saml_element(tag, parent=None, *, ns=SAML.NS_SAML, value=None, **attrs):
    name = f'{{{ns}}}{tag}'
    node = etree.Element(name, attrib=attrs) if parent is None else etree.SubElement(parent, name, attrib=attrs)
    if value is not None:
        node.text = value
    return node


@override_settings(ALLOWED_HOSTS=['sp.example.test'], PUBLIC_ORIGIN=ORIGIN)
class SamlTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.key, cls.cert = _keypair()

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.browser = Client(enforce_csrf_checks=True, HTTP_HOST='sp.example.test')
        self.credentials = {
            'idp_entity_id': ISSUER, 'idp_sso_url': SSO,
            'idp_signing_certificates': [self.cert], 'sp_entity_id': ENTITY_ID, 'directory_attribute': 'employeeNumber',
        }
        data = get_config()._config
        self.enterContext(patch.dict(data, {
            'auth': {**data['auth'], 'provider': '', 'providers': ['saml']},
            'oauth_providers': {'saml': self.credentials},
        }))
        adapter = self.enterContext(patch('apps.password_manager.saml.LDAPFactory.create_adapter'))
        self.resolve_identity = adapter.return_value.__enter__.return_value.resolve_federated_identity
        self.resolve_identity.return_value = {'username': 'employee-fixture', 'stable_id': 'employee-directory-id'}

    def begin(self, browser=None, *, signed=False):
        browser = self.browser if browser is None else browser
        result = browser.get('/auth?provider=saml&next=serviceCenter', secure=True)
        self.assertEqual(result.status_code, 302)
        location = urlsplit(result['Location'])
        self.assertEqual(f'{location.scheme}://{location.netloc}{location.path}', SSO)
        params = parse_qs(location.query)
        self.assertEqual('Signature' in params, signed)
        self.assertEqual('SigAlg' in params, signed)
        message = etree.fromstring(zlib.decompress(b64decode(params['SAMLRequest'][0]), wbits=-15))
        self.assertEqual(message.get('AssertionConsumerServiceURL'), ACS)
        self.assertEqual(result.cookies[COOKIE]['samesite'], 'None')
        self.assertTrue(result.cookies[COOKIE]['secure'])
        self.assertTrue(result.cookies[COOKIE]['httponly'])
        return (message.get('ID'), params['RelayState'][0])

    def wire(self, request_id, *, signing_key=None, destination=ACS, recipient=ACS, issuer=ISSUER,
             audience=ENTITY_ID, expires=180, signature=True, confirmation_request_id=None, subject=SUBJECT):
        attributes = {'Version': '2.0', 'IssueInstant': _timestamp(), 'Destination': destination,
                      'ID': '_fixture_response', 'InResponseTo': request_id}
        root = _saml_element('Response', ns=SAML.NS_SAMLP, **attributes)
        _saml_element('Issuer', root, value=issuer)
        status = _saml_element('Status', root, ns=SAML.NS_SAMLP)
        _saml_element('StatusCode', status, ns=SAML.NS_SAMLP, Value=SAML.STATUS_SUCCESS)
        assertion = _saml_element('Assertion', ID='_fixture_assertion', Version='2.0', IssueInstant=_timestamp())
        _saml_element('Issuer', assertion, value=issuer)
        assertion_subject = _saml_element('Subject', assertion)
        _saml_element('NameID', assertion_subject, value=subject, Format=ID_TOKEN_FORMAT)
        confirmation = _saml_element('SubjectConfirmation', assertion_subject, Method=SAML.CM_BEARER)
        _saml_element('SubjectConfirmationData', confirmation, Recipient=recipient, NotOnOrAfter=_timestamp(expires),
                      InResponseTo=confirmation_request_id or request_id)
        conditions = _saml_element('Conditions', assertion, NotBefore=_timestamp(-120), NotOnOrAfter=_timestamp(expires))
        restriction = _saml_element('AudienceRestriction', conditions)
        _saml_element('Audience', restriction, value=audience)
        statement = _saml_element('AuthnStatement', assertion, AuthnInstant=_timestamp())
        context = _saml_element('AuthnContext', statement)
        _saml_element('AuthnContextClassRef', context, value=SAML.AC_PASSWORD_PROTECTED)
        if signing_key is None:
            signing_key = (self.key, self.cert)
        key, cert = signing_key
        assertion = etree.fromstring(OneLogin_Saml2_Utils.add_sign(etree.tostring(assertion), key, cert))
        root.append(assertion)
        wire = OneLogin_Saml2_Utils.add_sign(etree.tostring(root), key, cert) if signature else etree.tostring(root)
        return b64encode(wire).decode()

    def post(self, relay, wire, *, browser=None):
        callback = Client(enforce_csrf_checks=True, HTTP_HOST='sp.example.test')
        original = self.browser if browser is None else browser
        callback.cookies[COOKIE] = original.cookies[COOKIE].value
        # An IdP's cross-site form POST omits the employee session's Lax cookie.
        response = callback.post(ACS_PATH, urlencode({'RelayState': relay, 'SAMLResponse': wire}),
                                 content_type='application/x-www-form-urlencoded', secure=True)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        return response

    def test_signed_saml_is_bound_to_original_browser_and_ldap_subject(self):
        request_id, relay = self.begin()
        self.assertIsNotNone(self.browser.cookies.get(settings.SESSION_COOKIE_NAME))
        accepted = self.post(relay, self.wire(request_id))
        self.assertEqual(accepted.status_code, 303)
        self.assertEqual(accepted['Location'], '/sso/saml/complete')
        self.resolve_identity.assert_not_called()

        detached = Client(HTTP_HOST='sp.example.test')
        detached.cookies[COOKIE] = self.browser.cookies[COOKIE].value
        rejected = detached.get(accepted['Location'], secure=True)
        self.assertTrue(rejected['Location'].startswith('/messages?'))
        self.resolve_identity.assert_not_called()

        completion = self.browser.get(accepted['Location'], secure=True)
        self.assertEqual(completion['Location'], '/serviceCenter')
        external_id = f'saml:{sha256(ISSUER.encode()).hexdigest()}:{sha256(SUBJECT.encode()).hexdigest()}'
        self.resolve_identity.assert_called_once_with('employeeNumber', external_id, namespace='saml')
        self.assertNotIn('employee-immutable-subject', completion['Location'])

    def test_saml_response_and_relay_can_only_be_used_once(self):
        request_id, relay = self.begin()
        wire = self.wire(request_id)
        self.assertEqual(self.post(relay, wire).status_code, 303)
        self.assertTrue(self.post(relay, wire)['Location'].startswith('/messages?'))
        request_id, relay = self.begin()
        self.assertTrue(self.post(relay, self.wire(request_id))['Location'].startswith('/messages?'))
        self.resolve_identity.assert_not_called()

    def test_rejects_untrusted_and_mismatched_assertions(self):
        alternate_signer = _keypair()
        for changes in (
            {'signing_key': alternate_signer}, {'issuer': 'https://other-idp.example.test'},
            {'audience': 'urn:example:other-sp'}, {'destination': ORIGIN + '/wrong-destination'},
            {'recipient': ORIGIN + '/wrong-recipient'}, {'expires': -10}, {'signature': False},
            {'confirmation_request_id': '_other_authn_request'},
        ):
            with self.subTest(changes=tuple(changes)):
                request_id, relay = self.begin()
                self.assertTrue(self.post(relay, self.wire(request_id, **changes))['Location'].startswith('/messages?'))
        self.resolve_identity.assert_not_called()

    def test_saml_rejects_mismatched_relay_and_changed_trust(self):
        request_id, relay = self.begin()
        wire = self.wire(request_id)
        self.assertTrue(self.post('B' * 43, wire)['Location'].startswith('/messages?'))
        with patch.dict(self.credentials, {'directory_attribute': 'otherAttribute'}):
            self.assertTrue(self.post(relay, wire)['Location'].startswith('/messages?'))
        self.resolve_identity.assert_not_called()

    def test_saml_rejects_unsolicited_and_uncorrelated_responses(self):
        request_id, relay = self.begin()
        callback = Client(enforce_csrf_checks=True, HTTP_HOST='sp.example.test')
        rejected = callback.post(ACS_PATH, urlencode({'RelayState': relay, 'SAMLResponse': self.wire(request_id)}),
                                 content_type='application/x-www-form-urlencoded', secure=True)
        self.assertTrue(rejected['Location'].startswith('/messages?'))
        self.assertTrue(self.post(relay, self.wire('_other_authn_request'))['Location'].startswith('/messages?'))
        self.resolve_identity.assert_not_called()

    def test_metadata_has_only_the_public_sp_contract(self):
        response = self.browser.get('/sso/saml/default/metadata', secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Content-Type'], 'application/samlmetadata+xml')
        self.assertContains(response, ENTITY_ID)
        self.assertContains(response, ACS)
        self.assertNotContains(response, self.cert)
        self.assertEqual(self.browser.get(ACS_PATH, secure=True).status_code, 405)

    def test_can_sign_the_authentication_request_with_configured_sp_key(self):
        key, certificate = _keypair()
        with patch.dict(self.credentials, {'sp_signing_certificate': certificate, 'sp_signing_private_key': key}):
            self.begin(signed=True)
            response = self.browser.get('/sso/saml/default/metadata', secure=True)
        self.assertContains(response, 'AuthnRequestsSigned="true"')
        self.assertNotContains(response, 'PRIVATE KEY')
