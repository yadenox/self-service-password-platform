from copy import deepcopy
from unittest.mock import call, patch

from django.test import SimpleTestCase

from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.managed import describe_managed_fields, validate_overrides
from utils.config.realms import use_realm
from utils.config.wework import (
    WEWORK_MAPPING, WEWORK_PRIVATE_SCOPE, WEWORK_SCOPE_FIELD, WEWORK_SILENT_SCOPE, WEWORK_TRUST_FIELD,
    wework_scope,
)
from utils.oauth.providers.wework_provider import WeWorkProvider


USER_ID = 'Employee.Example_7'
TICKET = WeWorkProvider.CORP_API_TYPE['GET_USER_TICKET_OAUTH2']
MEMBER = WeWorkProvider.CORP_API_TYPE['USER_GET']
DETAIL = WeWorkProvider.CORP_API_TYPE['GET_USER_INFO_OAUTH2']
PRIMARY = f'{WEWORK_MAPPING}.primary'
FALLBACK = f'{WEWORK_MAPPING}.fallback'
DEV = {'APP_ENV': 'dev'}


class WeWorkScopeTests(SimpleTestCase):
    def setUp(self):
        self.active = get_config()
        self.data = deepcopy(self.active.to_dict())
        self.mapping = self.data['oauth']['user_identifier_mapping']['wework']
        self.provider = self.data['oauth_providers']['wework']
        self.enterContext(patch.object(self.active, '_config', self.data))

    def silent_mode(self):
        self.provider['scope'] = WEWORK_SILENT_SCOPE
        self.mapping.update(primary='userid', fallback=[])

    def test_silent_uses_matching_active_contact_and_never_fetches_private_details(self):
        self.silent_mode()
        with patch.object(WeWorkProvider, 'http_call', side_effect=[
            {'UserId': USER_ID, 'DeviceId': 'irrelevant'},
            {'userid': USER_ID, 'status': 1, 'email': 'other@example.invalid', 'mobile': '13800138000'},
        ]) as transport:
            result = WeWorkProvider().get_user_detail('offline-code', 'https://testserver/resetPassword')

        self.assertEqual(result, (True, USER_ID, {'userid': USER_ID, 'status': 1}))
        self.assertEqual(transport.call_args_list, [call(TICKET, {'code': 'offline-code'}), call(MEMBER, {'userid': USER_ID})])

    def test_silent_rejects_missing_conflicting_or_inactive_member_proof(self):
        self.silent_mode()
        cases = (
            ({'OpenId': 'external-identity'}, None),
            ({'UserId': USER_ID, 'external_userid': 'external-identity'}, None),
            ({'UserId': USER_ID, 'userid': 'other-employee'}, None),
            ({'UserId': USER_ID}, {'userid': 'other-employee', 'status': 1}),
            ({'UserId': USER_ID}, {'userid': USER_ID, 'status': 2}),
            ({'UserId': USER_ID}, {'userid': USER_ID, 'status': True}),
            ({'UserId': USER_ID}, {'userid': USER_ID}),
            ({'UserId': 'Employee@example.invalid'}, {'userid': 'Employee@example.invalid', 'status': 1}),
            ({'UserId': r'BRANCH\Employee'}, {'userid': r'BRANCH\Employee', 'status': 1}),
        )
        for ticket, member in cases:
            with self.subTest(ticket=ticket, member=member):
                replies = [ticket] if member is None else [ticket, member]
                with patch.object(WeWorkProvider, 'http_call', side_effect=replies) as transport:
                    result = WeWorkProvider().get_user_detail('offline-code', 'https://testserver/resetPassword')
                self.assertEqual(result, (False, None, None))
                self.assertEqual(transport.call_count, len(replies))

    def test_missing_scope_preserves_private_ticket_and_email_lookup(self):
        self.provider.pop('scope', None)
        self.assertEqual(wework_scope(self.active), WEWORK_PRIVATE_SCOPE)
        ticket = {'UserId': USER_ID, 'user_ticket': 'offline-ticket'}
        member = {'userid': USER_ID, 'status': 1}
        detail = {'userid': USER_ID, 'email': 'employee@example.invalid', 'mobile': '13800138000'}
        with patch.object(WeWorkProvider, 'http_call', side_effect=[ticket, member, detail]) as transport:
            success, user_id, info = WeWorkProvider().get_user_detail('offline-code', 'https://testserver/resetPassword')
        self.assertTrue(success)
        self.assertEqual(user_id, USER_ID)
        self.assertEqual(info['email'], detail['email'])
        self.assertEqual(info['mobile'], detail['mobile'])
        self.assertEqual(transport.call_args.args, (DETAIL, {'user_ticket': 'offline-ticket'}))

        with patch.object(WeWorkProvider, 'http_call', return_value={'UserId': USER_ID}) as transport:
            result = WeWorkProvider().get_user_detail('offline-code', 'https://testserver/resetPassword')
        self.assertEqual(result, (False, None, None))
        transport.assert_called_once_with(TICKET, {'code': 'offline-code'})

    def test_runtime_validation_rejects_non_boolean_redirect_and_mixed_silent_mapping(self):
        self.data['app']['auto_redirect_in_office_clients'] = 'false'
        with self.assertRaises(ConfigurationError) as error:
            build_runtime_settings(self.active, DEV)
        self.assertEqual(error.exception.field, 'app.auto_redirect_in_office_clients')
        self.data['app']['auto_redirect_in_office_clients'] = False

        self.provider['scope'] = 'snsapi_userinfo'
        with self.assertRaises(ConfigurationError) as error:
            build_runtime_settings(self.active, DEV)
        self.assertEqual(error.exception.field, WEWORK_SCOPE_FIELD)

        self.silent_mode()
        build_runtime_settings(self.active, DEV)
        for changes in ({'primary': 'email', 'fallback': []}, {'primary': 'userid', 'fallback': ['email']}):
            self.mapping.update(changes)
            with self.subTest(changes=changes), self.assertRaises(ConfigurationError) as error:
                build_runtime_settings(self.active, DEV)
            self.assertEqual(error.exception.field, WEWORK_MAPPING)

    def test_managed_mode_switch_requires_explicit_trust_and_supported_mappings(self):
        self.mapping['fallback'] = ['biz_mail']
        self.provider.pop('scope', None)
        request = {WEWORK_SCOPE_FIELD: WEWORK_SILENT_SCOPE, PRIMARY: 'userid', FALLBACK: []}
        with self.assertRaises(ConfigurationError):
            validate_overrides(self.active, request, DEV)
        request[WEWORK_TRUST_FIELD] = True
        updated, _ = validate_overrides(self.active, request, DEV)
        self.assertEqual(wework_scope(updated), WEWORK_SILENT_SCOPE)
        self.assertEqual(updated.get(PRIMARY), 'userid')
        self.assertEqual(updated.get(FALLBACK), [])
        rows = {row['path']: row for row in describe_managed_fields(self.active, request)}
        self.assertEqual(rows[WEWORK_SCOPE_FIELD]['value'], WEWORK_SILENT_SCOPE)
        self.assertFalse(rows['oauth_providers.wework.corp_id']['read_only'])

        for invalid in ({PRIMARY: 'mobile'}, {PRIMARY: 'userid'}, {FALLBACK: ['mobile']},
                        {WEWORK_SCOPE_FIELD: WEWORK_SILENT_SCOPE, PRIMARY: 'userid'}):
            with self.subTest(invalid=invalid), self.assertRaises(ConfigurationError):
                validate_overrides(self.active, invalid, DEV)

    def test_existing_userid_mapping_allows_mode_switch_only_in_that_realm(self):
        self.data['realms'] = {
            'staff': {'ldap': self.data['ldap'], 'providers': ['wework'],
                      'oauth_providers': {'wework': self.provider},
                      'oauth': {'user_identifier_mapping': {'wework': {'primary': 'userid'}}}},
            'branch': {'ldap': self.data['ldap'], 'providers': ['wework'],
                       'oauth_providers': {'wework': deepcopy(self.provider)}},
        }
        baseline = ConfigManager()
        baseline._config = self.data
        updated, _ = validate_overrides(baseline, {f'realms.staff.{WEWORK_SCOPE_FIELD}': WEWORK_SILENT_SCOPE}, DEV)
        with use_realm('staff', config=updated):
            self.assertEqual(wework_scope(updated), WEWORK_SILENT_SCOPE)
            self.assertEqual(updated.get(PRIMARY), 'userid')
        with use_realm('branch', config=updated):
            self.assertEqual(wework_scope(updated), WEWORK_PRIVATE_SCOPE)
            self.assertEqual(updated.get(PRIMARY), 'email')
        with self.assertRaises(ConfigurationError):
            validate_overrides(baseline, {f'realms.branch.{WEWORK_SCOPE_FIELD}': WEWORK_SILENT_SCOPE}, DEV)
