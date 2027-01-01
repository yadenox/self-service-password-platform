import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.utils.crypto import salted_hmac

from apps.control.office_link_models import OfficeIdentityLink
from apps.control.office_links import (
    has_trusted_office_recipient, list_office_links, record_oauth_office_link,
    resolve_trusted_office_recipient, revoke_office_link,
)
from apps.password_manager.response_handler import SessionManager
from apps.password_manager.views import _oauth_callback
from utils.config import get_config
from utils.config.realms import use_realm
from utils.ldap.factory import LDAPFactory


@override_settings(CONTROL_ENABLED=True)
class OfficeLinksTests(TestCase):
    realm = 'default'
    stable_id = 'fixture-stable-directory-object'
    mail = 'employee@corp.invalid'
    member = 'fixture-company-member'
    apps = {
        'wework': {'corp_id': 'corp-wework', 'agent_id': 100001},
        'ding': {'corp_id': 'corp-ding', 'app_id': 200002, 'app_key': 'ding-app-key'},
        'feishu': {'tenant_key': 'tenant-feishu', 'app_id': 'cli_feishu'},
    }
    feishu_active = {
        'is_activated': True, 'is_frozen': False, 'is_resigned': False, 'is_exited': False, 'is_unjoin': False,
    }

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = get_config()
        self.data = self.config.to_dict()
        self.data['auth'] = {'providers': list(self.apps)}
        self.data['oauth_providers'] = deepcopy(self.apps)
        self.data['office_links'] = {'enabled': True, 'fernet_key': Fernet.generate_key().decode()}
        self.enterContext(patch.object(self.config, '_config', self.data))

    def platform(self, provider='wework', member=None, *, mail=None):
        member = member or ('ou_fixture_member' if provider == 'feishu' else self.member)
        mail = mail or self.mail
        if provider == 'feishu':
            payload = {
                'open_id': member, 'user_id': 'other-id-namespace', 'email': mail,
                'status': self.feishu_active.copy(),
                'raw_data': {'open_id': member, 'tenant_key': self.apps[provider]['tenant_key']},
            }
        else:
            payload = {'userid': member, 'email': mail}
            payload.update({'status': 1} if provider == 'wework' else {'active': True})
        client = SimpleNamespace(provider_type=provider, **self.apps[provider])
        client.get_user_detail_by_user_id = Mock(return_value=(True, payload.copy()))
        channel = SimpleNamespace(provider=provider, credentials=self.apps[provider].copy())
        return client, channel, member, payload

    def link(self, provider='wework', member=None, *, stable_id=None, mail=None):
        client, _, member, payload = self.platform(provider, member, mail=mail)
        oauth_id = payload['user_id'] if provider == 'feishu' else member
        return record_oauth_office_link(
            self.realm, stable_id or self.stable_id, provider, client, oauth_id, payload, mail or self.mail,
        )

    def resolve(self, provider='wework', *, stable_id=None, mail=None):
        client, channel, _, _ = self.platform(provider, mail=mail)
        with patch('utils.oauth.get_oauth_factory') as factory:
            factory.return_value.create_provider.return_value = client
            return resolve_trusted_office_recipient(
                self.realm, stable_id or self.stable_id, channel, directory_mail=mail or self.mail,
            )

    def test_each_platform_encrypts_member_and_returns_only_the_scoped_verified_id(self):
        for provider in self.apps:
            with self.subTest(provider=provider):
                self.assertTrue(self.link(provider))
                self.assertTrue(self.link(provider))
                row = OfficeIdentityLink.objects.get(provider=provider)
                expected = 'ou_fixture_member' if provider == 'feishu' else self.member
                self.assertNotIn(expected, row.encrypted_member)
                self.assertNotIn(self.mail, row.encrypted_member)
                self.assertNotIn(self.stable_id, row.identity_key)
                self.assertEqual(self.resolve(provider), expected)
        self.assertEqual(list_office_links(self.realm, stable_id=self.stable_id).count(), 3)

    def test_feature_off_or_unverified_identifiers_do_not_create_links(self):
        self.data['office_links']['enabled'] = False
        self.assertFalse(self.link())
        self.data['office_links']['enabled'] = True
        client, _, member, payload = self.platform('feishu')
        payload['raw_data']['tenant_key'] = 'other-tenant'
        self.assertFalse(record_oauth_office_link('default', self.stable_id, 'feishu', client, member, payload, self.mail))
        client, _, member, payload = self.platform()
        self.assertFalse(record_oauth_office_link('default', self.stable_id, 'wework', client, member, payload, 'display name'))
        self.assertFalse(record_oauth_office_link('default', self.stable_id, 'wework', client, member, payload, member))
        payload['status'] = 4
        self.assertFalse(record_oauth_office_link('default', self.stable_id, 'wework', client, member, payload, self.mail))
        self.assertFalse(OfficeIdentityLink.objects.exists())

    def test_existing_ding_scope_key_matches_the_declared_order_and_numeric_normalization(self):
        self.assertTrue(self.link('ding'))
        row = OfficeIdentityLink.objects.get(provider='ding')
        scope = json.dumps(('default', 'ding', 'corp-ding', 'ding-app-key', '200002'), separators=(',', ':'))
        self.assertEqual(row.scope_key, salted_hmac('sspp.office-links.scope', scope, algorithm='sha256').hexdigest())
        self.data['oauth_providers']['ding']['app_id'] = '000200002'
        self.assertTrue(self.link('ding'))
        self.assertEqual(OfficeIdentityLink.objects.count(), 1)
        self.assertEqual(self.resolve('ding'), self.member)

    def test_live_membership_rejects_inactive_mismatch_and_lookup_failure(self):
        self.assertTrue(self.link())
        client, channel, _, profile = self.platform()
        with patch('utils.oauth.get_oauth_factory') as factory:
            factory.return_value.create_provider.return_value = client
            for changed in ({'status': 4}, {'userid': 'other-member'}, {'email': 'other@corp.invalid'}):
                with self.subTest(changed=changed):
                    client.get_user_detail_by_user_id.return_value = (True, profile | changed)
                    self.assertIsNone(resolve_trusted_office_recipient('default', self.stable_id, channel, directory_mail=self.mail))
            client.get_user_detail_by_user_id.side_effect = RuntimeError('sensitive provider failure')
            with self.assertLogs('apps.control.office_links') as logs:
                self.assertIsNone(resolve_trusted_office_recipient('default', self.stable_id, channel, directory_mail=self.mail))
            self.assertNotIn('sensitive provider failure', '\n'.join(logs.output))

    def test_directory_mail_scope_and_feature_switch_are_verified_before_remote_read(self):
        self.assertTrue(self.link())
        _, channel, _, _ = self.platform()
        with patch('utils.oauth.get_oauth_factory') as factory:
            self.assertIsNone(resolve_trusted_office_recipient('other-realm', self.stable_id, channel, directory_mail=self.mail))
            self.assertIsNone(resolve_trusted_office_recipient('default', self.stable_id, channel, directory_mail='renamed@corp.invalid'))
            channel.credentials['agent_id'] = 1234
            self.assertIsNone(resolve_trusted_office_recipient('default', self.stable_id, channel, directory_mail=self.mail))
            channel.credentials['agent_id'] = self.apps['wework']['agent_id']
            self.data['office_links']['enabled'] = False
            self.assertIsNone(resolve_trusted_office_recipient('default', self.stable_id, channel, directory_mail=self.mail))
        factory.assert_not_called()

    def test_candidate_preview_keeps_recipient_private_and_offline(self):
        self.assertTrue(self.link())
        _, channel, _, _ = self.platform()
        with patch('utils.oauth.get_oauth_factory') as factory:
            self.assertIs(has_trusted_office_recipient('default', self.stable_id, channel, directory_mail=self.mail), True)
            self.assertIs(has_trusted_office_recipient('default', self.stable_id, channel, directory_mail='other@corp.invalid'), False)
        factory.assert_not_called()

    def test_member_login_requires_an_independent_identifier_and_rechecks_it(self):
        client, channel, member, profile = self.platform('ding')
        profile['unionid'] = 'fixture-person-stable'
        self.assertTrue(record_oauth_office_link(self.realm, self.stable_id, 'ding', client, member, profile, member))
        client.get_user_detail_by_user_id.return_value = (True, profile)
        with patch('utils.oauth.get_oauth_factory') as factory:
            factory.return_value.create_provider.return_value = client
            self.assertEqual(resolve_trusted_office_recipient(self.realm, self.stable_id, channel), member)
            changed = profile | {'unionid': 'fixture-reassigned-member'}
            client.get_user_detail_by_user_id.return_value = (True, changed)
            self.assertIsNone(resolve_trusted_office_recipient(self.realm, self.stable_id, channel))
        self.assertFalse(record_oauth_office_link(self.realm, self.stable_id, 'ding', client, member, changed, member))
        self.assertIsNotNone(OfficeIdentityLink.objects.get().conflicted_at)

    def test_revocation_clears_ciphertext_and_prevents_relinking(self):
        self.assertTrue(self.link())
        record = OfficeIdentityLink.objects.get()
        self.assertFalse(revoke_office_link('other-realm', record.pk))
        self.assertTrue(revoke_office_link('default', record.pk))
        self.assertFalse(revoke_office_link('default', record.pk))
        record.refresh_from_db()
        self.assertEqual(record.encrypted_member, '')
        self.assertIsNotNone(record.revoked_at)
        self.assertFalse(self.link())
        self.assertIsNone(self.resolve())

    def test_revocation_during_member_read_cancels_the_result(self):
        self.assertTrue(self.link())
        record = OfficeIdentityLink.objects.get()
        client, channel, _, profile = self.platform()

        def verify_and_revoke(member):
            self.assertTrue(revoke_office_link(self.realm, record.pk))
            return True, profile

        client.get_user_detail_by_user_id.side_effect = verify_and_revoke
        with patch('utils.oauth.get_oauth_factory') as factory:
            factory.return_value.create_provider.return_value = client
            self.assertIsNone(resolve_trusted_office_recipient(self.realm, self.stable_id, channel, directory_mail=self.mail))

    def test_conflict_disables_both_subject_and_member_claims(self):
        self.assertTrue(self.link())
        self.assertFalse(self.link(member='new-company-member'))
        self.assertFalse(self.link(member='new-company-member', stable_id='different-directory-object'))
        self.assertIsNone(self.resolve())
        self.assertIsNone(self.resolve(stable_id='different-directory-object'))
        self.assertEqual(OfficeIdentityLink.objects.filter(conflicted_at__isnull=False, encrypted_member='').count(), 3)

    def test_ciphertext_cannot_be_moved_between_directory_subjects(self):
        self.assertTrue(self.link())
        first = OfficeIdentityLink.objects.get()
        self.assertTrue(self.link(member='next-member', stable_id='next-object', mail='next@corp.invalid'))
        OfficeIdentityLink.objects.exclude(pk=first.pk).update(encrypted_member=first.encrypted_member)
        self.assertIsNone(self.resolve(stable_id='next-object', mail='next@corp.invalid'))

    def test_openldap_and_second_realm_have_independent_scopes(self):
        self.data['realms'] = {
            name: {'ldap': {'type': 'openldap'}, 'oauth_providers': deepcopy(self.apps)}
            for name in ('default', 'staff')
        }
        self.assertTrue(self.link())
        with use_realm('staff'):
            self.realm = 'staff'
            self.assertIsNone(self.resolve())
            self.assertTrue(self.link())
            self.assertEqual(self.resolve(), self.member)
        self.assertEqual(OfficeIdentityLink.objects.count(), 2)

    def test_completed_callback_links_only_the_resolved_directory_identity(self):
        client, _, member, payload = self.platform()
        client.get_user_detail = Mock(return_value=(True, member, payload))
        request = RequestFactory().get('/callback', {'code': 'offline-code', 'state': 'offline-state'})
        request.session = SessionStore()
        pending = {'provider': 'wework', 'realm': 'default', 'destination': 'serviceCenter'}
        with (
            patch.object(SessionManager, 'consume_oauth_state', return_value=pending),
            patch('apps.password_manager.views._oauth_provider', return_value=client),
            patch.object(LDAPFactory, 'create_adapter') as factory,
        ):
            adapter = factory.return_value.__enter__.return_value
            adapter.resolve_identity.return_value = {'username': 'employee', 'stable_id': self.stable_id}
            response = _oauth_callback(request)
        self.assertEqual(response.url, '/serviceCenter')
        adapter.resolve_identity.assert_called_once_with('employee', mail=self.mail)
        self.assertEqual(list_office_links(self.realm, stable_id=self.stable_id).count(), 1)
        self.assertEqual(self.resolve(), self.member)

    def test_callback_keeps_valid_session_when_optional_storage_fails(self):
        client, _, member, payload = self.platform()
        client.get_user_detail = Mock(return_value=(True, member, payload))
        request = RequestFactory().get('/callback', {'code': 'offline-code', 'state': 'offline-state'})
        request.session = SessionStore()
        pending = {'provider': 'wework', 'realm': 'default', 'destination': 'serviceCenter'}
        with (
            patch.object(SessionManager, 'consume_oauth_state', return_value=pending),
            patch('apps.password_manager.views._oauth_provider', return_value=client),
            patch.object(LDAPFactory, 'create_adapter') as factory,
            patch('apps.control.office_links.record_oauth_office_link', side_effect=RuntimeError('sensitive failure')) as store,
            self.assertLogs('apps.password_manager.views', 'WARNING') as messages,
        ):
            adapter = factory.return_value.__enter__.return_value
            adapter.resolve_identity.return_value = {'username': 'employee', 'stable_id': self.stable_id}
            response = _oauth_callback(request)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, '/serviceCenter')
        self.assertIsNotNone(SessionManager.get_authorization(request))
        self.assertNotIn('sensitive failure', '\n'.join(messages.output))
        store.assert_called_once()
