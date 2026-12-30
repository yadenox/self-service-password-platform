import json
import secrets
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from unittest.mock import MagicMock, patch

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone
from webauthn.helpers import bytes_to_base64url

from apps.control.passkey_models import PasskeyChallenge, PasskeyCredential
from apps.password_manager import passkeys
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.realms import use_realm


ORIGIN = 'https://passwords.example.test:8443'
RP_ID = 'passwords.example.test'


class Authenticator:
    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.identifier = secrets.token_bytes(32)

    def _response(self, body, *, user_verified, cross_origin, origin, options, count, kind):
        client_data = json.dumps({
            'type': f'webauthn.{kind}', 'challenge': options['challenge'], 'origin': origin,
            'crossOrigin': cross_origin,
        }).encode()
        flags = 0x01 | (0x04 if user_verified else 0) | (0x40 if kind == 'create' else 0)
        auth_data = sha256(RP_ID.encode()).digest() + bytes([flags]) + count.to_bytes(4, 'big')
        identifier = bytes_to_base64url(self.identifier)
        return {
            'id': identifier, 'rawId': identifier, 'type': 'public-key',
            'response': {'clientDataJSON': bytes_to_base64url(client_data), **body(auth_data, client_data)},
        }

    def attestation(self, options, *, user_verified=True, cross_origin=False, origin=ORIGIN):
        def body(auth_data, _):
            numbers = self.key.public_key().public_numbers()
            cose_key = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, 'big'), -3: numbers.y.to_bytes(32, 'big')})
            auth_data += bytes(16) + len(self.identifier).to_bytes(2, 'big') + self.identifier + cose_key
            return {'attestationObject': bytes_to_base64url(cbor2.dumps({'fmt': 'none', 'attStmt': {}, 'authData': auth_data}))}

        return self._response(body, user_verified=user_verified, cross_origin=cross_origin, origin=origin,
                              options=options, count=0, kind='create')

    def assertion(self, options, user_handle, *, count=1, user_verified=True, cross_origin=False, origin=ORIGIN):
        def body(auth_data, client_data):
            signature = self.key.sign(auth_data + sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
            return {
                'authenticatorData': bytes_to_base64url(auth_data), 'signature': bytes_to_base64url(signature),
                'userHandle': user_handle,
            }

        return self._response(body, user_verified=user_verified, cross_origin=cross_origin, origin=origin,
                              options=options, count=count, kind='get')


@override_settings(CONTROL_ENABLED=True, PUBLIC_ORIGIN=ORIGIN, ALLOWED_HOSTS=[RP_ID])
class PasskeyTests(TestCase):
    realm = 'staff'
    other_realm = 'field'
    username = 'lab-employee'
    stable_id = '5caaa4a5-b57f-4c77-ae8b-cc13a750153d'
    password = ' lab credential '

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.factory = RequestFactory()
        self.identity = {'realm': self.realm, 'username': self.username, 'stable_id': self.stable_id}
        config = get_config()
        self.policy = {'reset': [['passkey']], 'unlock': [['passkey']]}
        self.enterContext(patch.object(config, '_config', {
            **config.to_dict(), 'recovery': self.policy,
            'realms': {name: {
                'ldap': deepcopy(config.get_dict('ldap')), 'providers': ['wework'],
                'oauth_providers': deepcopy(config.get_dict('oauth_providers')), 'directory_login': True,
            } for name in (self.realm, self.other_realm)},
        }))
        self.enterContext(use_realm(self.realm))
        self.adapter = MagicMock()
        self.adapter.__enter__.return_value = self.adapter
        self.adapter.resolve_identity.return_value = self.identity
        self.adapter.authenticate.side_effect = lambda _, password: (password == self.password, '')
        self.enterContext(patch.object(passkeys.LDAPFactory, 'create_adapter', return_value=self.adapter))
        self.signed_in = self.session('directory')
        self.authenticator = Authenticator()

    def session(self, provider=None):
        request = self.factory.get('/', secure=True)
        request.session = SessionStore()
        if provider == 'directory':
            SessionManager.bind_directory_identity(request, self.username, self.stable_id)
        elif provider == 'recovery':
            SessionManager.bind_recovery_identity(request, self.username, self.stable_id, 'reset', ['passkey'])
        else:
            request.session.create()
        return request.session

    def call(self, view, *, session=None, **form):
        token = secrets.token_hex(16)
        request = self.factory.post(
            '/', {'csrfmiddlewaretoken': token, **form}, secure=True,
            HTTP_HOST=f'{RP_ID}:8443', HTTP_ORIGIN=ORIGIN, HTTP_COOKIE=f'csrftoken={token}',
        )
        request.session = self.signed_in if session is None else session
        response = view(request)
        self.assertIn('no-store', response['Cache-Control'])
        return json.loads(response.content)

    def register(self):
        result = self.call(passkeys.registration_begin, password=self.password)
        self.assertTrue(result['success'], result)
        pending = result['data']
        options = pending['public_key']
        saved = self.call(passkeys.registration_finish, challenge_id=pending['challenge_id'],
                          response=json.dumps(self.authenticator.attestation(options)))
        self.assertTrue(saved['success'], saved)
        return pending

    def begin(self, *, operation='reset', identity=True, expires_at=None):
        request = self.factory.post('/', secure=True)
        request.session = self.session()
        token = secrets.token_urlsafe(32)
        options = passkeys.begin_recovery_passkey(
            request, identity=self.identity if identity is True else identity,
            challenge_id=token, operation=operation, expires_at=expires_at,
        )
        return request, token, options

    def verify(self, request, token, assertion, *, operation='reset', identity=True, expires_at=None):
        return passkeys.verify_recovery_passkey(
            request, identity=self.identity if identity is True else identity, challenge_id=token,
            operation=operation, response=json.dumps(assertion), expires_at=expires_at,
        )

    def test_management_requires_current_password_and_registered_realm_identity(self):
        self.assertEqual(self.call(passkeys.registration_begin, password='bad')['error_code'], 'PASSKEY_PASSWORD_INVALID')
        self.assertEqual(
            self.call(passkeys.registration_begin, session=self.session('recovery'), password=self.password)['error_code'],
            'PASSKEY_AUTH_REQUIRED',
        )
        self.adapter.resolve_identity.return_value = {**self.identity, 'stable_id': 'replacement'}
        self.assertEqual(self.call(passkeys.registration_begin, password=self.password)['error_code'], 'PASSKEY_PASSWORD_INVALID')
        self.assertFalse(PasskeyChallenge.objects.exists())

    def test_registration_resident_uv_same_origin_and_one_use(self):
        with patch.object(passkeys, 'notify_security_change') as notify:
            pending = self.register()
            notify.assert_called_once()
            self.assertEqual(notify.call_args.args[1], 'passkey_added')
        options = pending['public_key']
        selection = options['authenticatorSelection']
        self.assertEqual(options['rp']['id'], RP_ID)
        self.assertEqual(selection['userVerification'], 'required')
        self.assertEqual(selection['residentKey'], 'required')
        self.assertTrue(selection['requireResidentKey'])
        self.assertEqual(PasskeyCredential.objects.get().stable_id, self.stable_id)
        proof = self.authenticator.attestation(options)
        replay = self.call(passkeys.registration_finish, challenge_id=pending['challenge_id'], response=json.dumps(proof))
        self.assertEqual(replay['error_code'], 'PASSKEY_CHALLENGE_INVALID')

        self.authenticator = Authenticator()
        for attributes in ({'user_verified': False}, {'origin': 'https://different.example.test'}, {'cross_origin': True}):
            with self.subTest(**attributes):
                pending = self.call(passkeys.registration_begin, password=self.password)['data']
                proof = self.authenticator.attestation(pending['public_key'], **attributes)
                denied = self.call(passkeys.registration_finish, challenge_id=pending['challenge_id'], response=json.dumps(proof))
                self.assertEqual(denied['error_code'], 'PASSKEY_REGISTRATION_FAILED')
        self.assertEqual(PasskeyCredential.objects.count(), 1)

    def test_registration_cannot_complete_in_another_browser(self):
        pending = self.call(passkeys.registration_begin, password=self.password)['data']
        form = {'challenge_id': pending['challenge_id'], 'response': json.dumps(self.authenticator.attestation(pending['public_key']))}
        self.assertEqual(self.call(passkeys.registration_finish, session=self.session('directory'), **form)['error_code'],
                         'PASSKEY_CHALLENGE_INVALID')
        self.assertTrue(self.call(passkeys.registration_finish, **form)['success'])

    def test_recovery_signed_assertion_operation_browser_and_replay_scope(self):
        handle = self.register()['public_key']['user']['id']
        request, token, options = self.begin()
        self.assertNotIn('allowCredentials', options)
        self.assertEqual(options['userVerification'], 'required')
        assertion = self.authenticator.assertion(options, handle)
        self.assertFalse(self.verify(request, token, assertion, operation='unlock'))
        wrong_request, _, _ = self.begin()
        self.assertFalse(self.verify(wrong_request, token, assertion))
        alternate = {**self.identity, 'stable_id': 'replacement'}
        self.assertFalse(self.verify(request, token, assertion, identity=alternate))
        with use_realm(self.other_realm):
            self.assertFalse(self.verify(request, token, assertion, identity={**self.identity, 'realm': self.other_realm}))
        self.assertTrue(self.verify(request, token, assertion))
        self.assertFalse(self.verify(request, token, assertion))
        record = PasskeyCredential.objects.get()
        self.assertEqual(record.sign_count, 1)
        self.assertIsNotNone(record.last_used_at)

    def test_recovery_decoy_wrong_handle_missing_uv_origin_and_counter(self):
        handle = self.register()['public_key']['user']['id']
        request, token, options = self.begin(identity=None)
        self.assertNotIn('allowCredentials', options)
        self.assertFalse(self.verify(request, token, self.authenticator.assertion(options, handle), identity=None))
        request, token, options = self.begin()
        self.assertTrue(self.verify(request, token, self.authenticator.assertion(options, handle, count=2)))
        for user_handle, attributes in (
            (None, {'count': 3}), (bytes_to_base64url(secrets.token_bytes(32)), {'count': 3}),
            (handle, {'count': 3, 'user_verified': False}), (handle, {'count': 3, 'origin': 'https://off.example.test'}),
            (handle, {'count': 3, 'cross_origin': True}), (handle, {'count': 2}),
        ):
            with self.subTest(handle=user_handle, **attributes):
                request, token, options = self.begin()
                assertion = self.authenticator.assertion(options, user_handle, **attributes)
                self.assertFalse(self.verify(request, token, assertion))
        self.assertEqual(PasskeyCredential.objects.get().sign_count, 2)

    def test_expired_challenge_and_password_required_for_realm_scoped_removal(self):
        handle = self.register()['public_key']['user']['id']
        deadline = (timezone.now() + timedelta(seconds=10)).timestamp()
        request, token, options = self.begin(expires_at=deadline)
        self.assertLessEqual(options['timeout'], 10000)
        PasskeyChallenge.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertFalse(self.verify(request, token, self.authenticator.assertion(options, handle)))
        credential = str(PasskeyCredential.objects.get().pk)
        self.assertEqual(self.call(passkeys.remove, credential=credential, password='bad')['error_code'], 'PASSKEY_PASSWORD_INVALID')
        with use_realm(self.other_realm):
            response = self.call(passkeys.remove, session=self.session('directory'), credential=credential, password=self.password)
            self.assertEqual(response['error_code'], 'PASSKEY_NOT_FOUND')
        with patch.object(passkeys, 'notify_security_change') as notify:
            self.assertTrue(self.call(passkeys.remove, credential=credential, password=self.password)['success'])
            notify.assert_called_once()
            self.assertEqual(notify.call_args.args[1], 'passkey_removed')
        self.assertFalse(PasskeyCredential.objects.exists())

    @override_settings(CONTROL_ENABLED=False, PUBLIC_ORIGIN='')
    def test_feature_disabled_needs_no_origin_and_issues_no_challenge(self):
        self.assertFalse(passkeys.passkeys_enabled())
        with self.assertRaises(Http404):
            self.call(passkeys.registration_begin, password=self.password)
        _, _, options = self.begin()
        self.assertEqual(options, {})
        self.assertFalse(PasskeyChallenge.objects.exists())
