import json
from time import time
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.test import SimpleTestCase, override_settings

from apps.control import mock_inbox
from utils.config import get_config
from utils.config.realms import use_realm
from utils.sms.code_manager import DeliveryCodeManager
from utils.sms.errors import SMSException


@override_settings(MOCK_ENABLED=True)
class MockInboxTests(SimpleTestCase):
    identity = {
        'realm': 'default', 'username': 'synthetic.recipient',
        'stable_id': '503964da-4d40-40a9-8bc4-a184e6eb2836',
        'dn': 'uid=synthetic.recipient,ou=testing,dc=example,dc=invalid',
    }
    tester = SimpleNamespace(is_authenticated=True, is_active=True)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = {
            'enabled': True,
            'email': {'enabled': True, 'delay_seconds': 0, 'failure_rate': 0},
            'sms': {'enabled': True, 'delay_seconds': 0, 'failure_rate': 0},
            'inbox': {'enabled': True, 'retention_minutes': 5},
            'scope': {
                'allowed_realms': ['default'],
                'allowed_groups': ['cn=mock-employees,ou=testing,dc=example,dc=invalid'],
            },
        }
        self.enterContext(patch.dict(get_config()._config, {
            'mock': self.config, 'recovery': {'reset': [['email'], ['sms']], 'unlock': ['email']},
        }))
        self.roles = self.enterContext(patch(
            'apps.control.permissions.roles_for', return_value=(False, {'default': frozenset(('tester',))}),
        ))
        self.group = self.enterContext(patch.object(mock_inbox, 'mock_identity_allowed', return_value=True))

    @staticmethod
    def manager(channel='email'):
        manager = DeliveryCodeManager()
        manager.namespace = f'mock-recovery-{channel}'
        return manager

    def send(self, manager=None, *, identity=None, context='browser-test-challenge', channel='email',
             purpose='reset', expires_at=None):
        manager = self.manager(channel) if manager is None else manager
        identity = self.identity if identity is None else identity
        expires_at = time() + 120 if expires_at is None else expires_at
        return mock_inbox.deliver_mock_code(
            manager, identity=identity, channel=channel, purpose=purpose,
            username=identity['username'], authorization_code=context, expires_at=expires_at,
        )

    def messages(self, realm='default'):
        return mock_inbox.list_messages(realm, tester=self.tester)

    def reveal(self, message_id, realm='default'):
        return mock_inbox.get_message(realm, message_id, tester=self.tester)

    def test_only_the_live_synthetic_code_is_revealed_and_consumed(self):
        manager = self.manager()
        context = 'browser-test-challenge'
        expires_at = time() + 120
        self.assertTrue(self.send(manager, context=context, expires_at=expires_at))
        metadata, = self.messages()
        self.assertEqual(set(metadata), {'id', 'channel', 'purpose', 'recipient', 'status', 'created_at', 'expires_at', 'available'})
        self.assertEqual(metadata['status'], 'delivered')
        self.assertTrue(metadata['available'])
        for value in self.identity.values():
            if value != 'default':
                self.assertNotIn(value, str(metadata))

        code = self.reveal(metadata['id'])['code']
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isascii() and code.isdecimal())
        self.assertEqual(self.reveal(metadata['id'])['code'], code)
        user = self.identity['username']
        subject = self.identity['stable_id']
        challenge_key = cache.get(manager._authorization_key(user, subject, context))
        encrypted = cache.get(mock_inbox._key('body', challenge_key))
        self.assertIsInstance(encrypted, bytes)
        self.assertEqual(json.loads(mock_inbox._cipher().decrypt(encrypted))['code'], code)
        with self.assertRaises(ValueError):
            # Application message bodies are ciphertext in the shared cache.
            json.loads(encrypted)
        self.assertEqual(manager.verify_code(user, subject, context, expires_at, code), 'mock-inbox')
        self.assertIsNone(self.reveal(metadata['id']))
        self.assertFalse(self.messages()[0]['available'])
        mock_inbox.forget_mock_code(challenge_key)
        self.assertIsNone(cache.get(mock_inbox._key('body', challenge_key)))

    def test_real_namespace_disabled_channels_and_out_of_scope_accounts_never_issue_codes(self):
        real = DeliveryCodeManager()
        real.namespace = 'recovery-email'
        with patch.object(real, 'generate_code', side_effect=AssertionError('real code generator used')):
            self.assertFalse(self.send(real))
        with patch.dict(self.config['email'], {'enabled': False}):
            self.assertFalse(self.send())
        with override_settings(MOCK_ENABLED=False):
            self.assertFalse(self.send())
            with self.assertRaises(PermissionDenied):
                self.messages()
        self.assertFalse(self.send(identity=self.identity | {'realm': 'different'}))
        self.group.return_value = False
        self.assertFalse(self.send())
        self.assertEqual(self.messages(), [])

    def test_tester_role_and_test_group_are_rechecked_for_reveal(self):
        self.assertTrue(self.send())
        identifier = self.messages()[0]['id']
        self.roles.return_value = (True, {'default': frozenset(('operator',))})
        with self.assertRaises(PermissionDenied):
            self.reveal(identifier)
        self.roles.return_value = (False, {'default': frozenset(('tester',))})
        self.group.return_value = False
        self.assertIsNone(self.reveal(identifier))
        self.assertNotIn('code', self.messages()[0])
        with self.assertRaises(PermissionDenied):
            self.reveal(identifier, realm='different')

    def test_resend_revokes_the_old_challenge_across_browser_contexts(self):
        manager = self.manager()
        deadline = time() + 120
        self.assertTrue(self.send(manager, context='browser-1', expires_at=deadline))
        old_id = self.messages()[0]['id']
        old_code = self.reveal(old_id)['code']
        user, subject = self.identity['username'], self.identity['stable_id']
        old_key = cache.get(manager._authorization_key(user, subject, 'browser-1'))
        self.assertTrue(self.send(manager, context='browser-2', expires_at=deadline))
        self.assertFalse(mock_inbox.verify_active_mock_code(self.identity, 'email', 'reset', old_key))
        self.assertIsNone(self.reveal(old_id))
        self.assertIsNone(cache.get(mock_inbox._key('body', old_key)))
        with self.assertRaises(SMSException):
            manager.verify_code(user, subject, 'browser-1', deadline, old_code)
        self.assertTrue(self.messages()[0]['available'])

    def test_elapsed_challenge_and_exhausted_verification_are_not_revealable(self):
        manager = self.manager()
        deadline = time() + 20
        self.assertTrue(self.send(manager, expires_at=deadline))
        metadata, = self.messages()
        with patch.object(mock_inbox, 'time', return_value=deadline + 1):
            self.assertIsNone(self.reveal(metadata['id']))
            self.assertFalse(self.messages()[0]['available'])
        context = manager._authorization_key(self.identity['username'], self.identity['stable_id'], 'browser-test-challenge')
        cache.set(f'{cache.get(context)}:attempts', manager.verify_max_attempts, 20)
        self.assertIsNone(self.reveal(metadata['id']))

    def test_delivery_delay_failure_and_capacity_are_bounded(self):
        self.config['email'].update(delay_seconds=1.5, failure_rate=1)
        with (
            patch.object(mock_inbox, 'sleep') as delay,
            patch.object(mock_inbox, '_MESSAGE_LIMIT', 3),
        ):
            for index in range(5):
                self.assertFalse(self.send(context=f'failed-delivery-{index}'))
            self.assertEqual([item.args for item in delay.call_args_list], [(1.5,)] * 5)
            messages = self.messages()
            self.assertEqual(len(messages), 3)
            for metadata in messages:
                self.assertEqual(metadata['status'], 'failed')
                self.assertFalse(metadata['available'])
                self.assertIsNone(self.reveal(metadata['id']))

    def test_message_ids_are_scoped_even_for_testers_in_multiple_realms(self):
        self.config['scope']['allowed_realms'] = ['default', 'secondary']
        self.roles.return_value = (False, {realm: {'tester'} for realm in ('default', 'secondary')})
        with patch.dict(get_config()._config, {'realms': {'default': {}, 'secondary': {}}}):
            self.assertTrue(self.send())
            first_id = self.messages()[0]['id']
            with use_realm('secondary'):
                self.assertTrue(self.send(identity=self.identity | {'realm': 'secondary'}))
                self.assertNotEqual(self.messages('secondary')[0]['id'], first_id)
                self.assertIsNone(self.reveal(first_id, 'secondary'))
