import json
from copy import deepcopy
from datetime import timedelta
from unittest.mock import Mock, patch
from urllib.parse import urlencode

import pyotp
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.control.approval_models import ApprovalRequest
from apps.control.approval_notices import send_approval_notice
from apps.control.directory_role_models import DirectoryConsolePrincipal, DirectoryRoleGrant
from apps.control.mfa import issue_console_activation
from apps.control.models import ControlIdentity
from apps.control.permissions import bootstrap_roles, grant_role, revoke_role
from apps.password_manager.approvals import _request_approval
from apps.password_manager.office_message_providers.teams_provider import _CONVERSATIONS
from tests.test_global_office_channels import (
    HTTPS,
    SLACK_AUTH, SLACK_CONVERSATION, SLACK_CREDENTIALS, SLACK_DM, SLACK_LOOKUP, SLACK_SENT, SLACK_USER,
    TEAMS_CONVERSATION, TEAMS_CREDENTIALS, TEAMS_SENT, TEAMS_TOKEN, TEAMS_USER,
    response_connection,
)
from utils.config import get_config
from utils.config.approval_notices import validate_approval_notices
from utils.config.config_manager import ConfigurationError
from utils.config.realms import use_realm
from utils.ldap.errors import LDAPErrorCode, LDAPException


@override_settings(
    CONTROL_ENABLED=True, CONSOLE_MFA_REQUIRED=True, APPROVALS_ENABLED=True, APPROVAL_REALMS=('staff',),
    PUBLIC_ORIGIN='https://portal.example.invalid', SSPP_NOTIFICATION_LANGUAGE='en',
)
class WorkplaceApprovalTests(TestCase):
    password = 'offline-workplace-review-password'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        _CONVERSATIONS.clear()
        self.addCleanup(_CONVERSATIONS.clear)
        self.config = get_config()
        self.notices = {
            'approvals': {'channels': ['slack', 'teams'], 'reviewers': ['reviewer']},
            'office': {
                'slack': {'recipient_attribute': 'officeSlackMemberId', **SLACK_CREDENTIALS},
                'teams': {'recipient_attribute': 'officeTeamsObjectId', **TEAMS_CREDENTIALS},
            },
        }
        self.enterContext(patch.dict(self.config._config, {'realms': {
            'staff': {'notifications': self.notices}, 'other': {},
        }}))
        bootstrap_roles()
        self.reviewer = get_user_model().objects.create_user(username='local-reviewer', password=self.password)
        grant_role(self.reviewer, 'approver', 'staff')
        ControlIdentity.objects.create(user=self.reviewer, realm='staff', stable_id='reviewer-directory-id')
        self.approval = self.create_request('staff', 'private-requester')
        self.directory = Mock()
        self.directory.resolve_active_identity.return_value = {
            'stable_id': 'reviewer-directory-id', 'username': 'reviewer',
        }
        self.directory.get_unique_recovery_contact.side_effect = self.directory_recipient
        factory = self.enterContext(patch('apps.control.approval_notices.LDAPFactory.create_adapter'))
        factory.return_value.__enter__.return_value = self.directory

    @staticmethod
    def directory_recipient(_, attribute, normalize):
        return normalize({'officeSlackMemberId': SLACK_USER, 'officeTeamsObjectId': TEAMS_USER}[attribute])[0]

    @staticmethod
    def create_request(realm, requester):
        return ApprovalRequest.objects.create(
            realm=realm, requester=requester, stable_id=requester + '-directory-id',
            operation='reset', expires_at=timezone.now() + timedelta(minutes=10),
        )

    def review_link(self, item):
        return reverse('console_approvals') + '?' + urlencode({'request': str(item.id)})

    def test_sends_generic_cards_to_verified_personal_conversations(self):
        connections = [response_connection(body) for body in (
            SLACK_AUTH, SLACK_LOOKUP, SLACK_CONVERSATION, SLACK_SENT,
            TEAMS_TOKEN, TEAMS_CONVERSATION, TEAMS_SENT,
        )]
        with patch(HTTPS, side_effect=connections) as https:
            send_approval_notice('staff', self.approval.id)
        self.assertEqual(https.call_count, 7)
        slack_open = json.loads(connections[2].request.call_args.kwargs['body'])
        self.assertEqual(slack_open, {'users': SLACK_USER, 'return_im': True})
        slack_card = json.loads(connections[3].request.call_args.kwargs['body'])
        self.assertEqual(slack_card['channel'], SLACK_DM)
        self.assertFalse(slack_card['unfurl_links'])
        self.assertFalse(slack_card['unfurl_media'])
        teams_open = json.loads(connections[5].request.call_args.kwargs['body'])
        self.assertIs(teams_open['isGroup'], False)
        self.assertEqual(teams_open['members'], [{'id': TEAMS_USER}])
        teams_card = json.loads(connections[6].request.call_args.kwargs['body'])
        self.assertEqual(teams_card['attachments'][0]['contentType'], 'application/vnd.microsoft.card.adaptive')
        url = 'https://portal.example.invalid' + self.review_link(self.approval)
        self.assertEqual(slack_card['blocks'][1]['text']['text'], f'<{url}|Open approval request>')
        self.assertEqual(teams_card['attachments'][0]['content']['actions'], [
            {'type': 'Action.OpenUrl', 'title': 'Open approval request', 'url': url},
        ])
        for card in (slack_card, teams_card):
            output = json.dumps(card)
            self.assertIn('A request is waiting for review.', output)
            for value in (self.approval.requester, self.approval.stable_id, self.approval.operation, self.approval.realm):
                self.assertNotIn(value, output)
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.status, ApprovalRequest.Status.PENDING)

    def test_skips_self_review_wrong_realm_and_revoked_role(self):
        with patch(HTTPS) as https:
            self.directory.resolve_active_identity.return_value['stable_id'] = self.approval.stable_id
            send_approval_notice('staff', self.approval.id)
            self.directory.get_unique_recovery_contact.assert_not_called()
            self.directory.resolve_active_identity.return_value['stable_id'] = 'reviewer-directory-id'
            send_approval_notice('other', self.approval.id)
            revoke_role(self.reviewer, 'approver', 'staff')
            grant_role(self.reviewer, 'approver', 'other')
            send_approval_notice('staff', self.approval.id)
            self.directory.get_unique_recovery_contact.assert_not_called()
            https.assert_not_called()

    def test_skips_inactive_ambiguous_invalid_or_disabled_delivery(self):
        with patch(HTTPS) as https:
            self.directory.resolve_active_identity.side_effect = LDAPException(LDAPErrorCode.ACCOUNT_LOCKED, '')
            send_approval_notice('staff', self.approval.id)
            self.directory.resolve_active_identity.side_effect = None
            self.directory.get_unique_recovery_contact.side_effect = LDAPException(LDAPErrorCode.SEARCH_FAILED, '')
            send_approval_notice('staff', self.approval.id)
            self.directory.get_unique_recovery_contact.side_effect = lambda _, attribute, normalize: normalize(
                {'officeSlackMemberId': 'C00CHANNEL', 'officeTeamsObjectId': 'a:conversation'}[attribute],
            )[0]
            send_approval_notice('staff', self.approval.id)
            self.directory.get_unique_recovery_contact.side_effect = self.directory_recipient
            for settings in ({'CONSOLE_MFA_REQUIRED': False}, {'APPROVALS_ENABLED': False},
                             {'PUBLIC_ORIGIN': 'http://portal.example.invalid'}):
                with override_settings(**settings):
                    send_approval_notice('staff', self.approval.id)
            self.approval.expires_at = timezone.now()
            self.approval.save(update_fields=('expires_at',))
            send_approval_notice('staff', self.approval.id)
            https.assert_not_called()

    def test_revalidates_direct_group_membership_for_directory_reviewers(self):
        revoke_role(self.reviewer, 'approver', 'staff')
        shadow = get_user_model().objects.create_user(username='sspp-directory-test')
        DirectoryConsolePrincipal.objects.create(
            user=shadow, realm='staff', stable_id='reviewer-directory-id', username='reviewer',
        )
        group = DirectoryRoleGrant.objects.create(
            realm='staff', stable_id='group-directory-id', name='reviewers',
            dn='cn=reviewers,dc=example,dc=invalid', subject_type='group', role='approver',
        )
        connections = [response_connection(body) for body in (
            SLACK_AUTH, SLACK_LOOKUP, SLACK_CONVERSATION, SLACK_SENT,
        )]
        with patch.dict(self.notices['approvals'], channels=['slack']), patch(
            'utils.ldap.directory_admin.check_membership', return_value=set(),
        ) as membership, patch(HTTPS, side_effect=connections) as https:
            send_approval_notice('staff', self.approval.id)
            https.assert_not_called()
            membership.return_value = {group.stable_id}
            send_approval_notice('staff', self.approval.id)
            self.assertEqual(https.call_count, 4)

    def test_configuration_rejects_unlisted_channels_and_missing_recipient_mapping(self):
        reviewers, channels = validate_approval_notices(self.config, 'staff')
        self.assertEqual(reviewers, ['reviewer'])
        self.assertEqual([channel.provider for channel in channels], ['slack', 'teams'])
        self.assertEqual(validate_approval_notices(self.config, 'other'), ([], []))
        for override in ({'channels': ['email']}, {'channels': ['mattermost']}, {'channels': [{'id': 'slack'}]},
                         {'reviewers': []}, {'reviewers': ['reviewer', 'REVIEWER']}, {'reviewers': ['a', 'b', 'c', 'd']}):
            with patch.dict(self.notices['approvals'], override), self.assertRaises(ConfigurationError):
                validate_approval_notices(self.config, 'staff')
        for attr in ('', 'mail', 'displayName'):
            invalid = deepcopy(self.notices['office']['slack'])
            invalid['recipient_attribute'] = attr
            with patch.dict(self.notices['office'], {'slack': invalid}), self.assertRaises(ConfigurationError):
                validate_approval_notices(self.config, 'staff')

    def test_new_request_registers_one_delivery_after_commit(self):
        with use_realm('staff'), patch('apps.control.approval_notices._enqueue') as enqueue:
            with self.captureOnCommitCallbacks(execute=True):
                created = _request_approval('staff', 'second-requester-id', 'reset', 'second-requester')
                same = _request_approval('staff', 'second-requester-id', 'reset', 'second-requester')
                self.assertEqual(created.id, same.id)
                enqueue.assert_not_called()
                with transaction.atomic():
                    _request_approval('staff', 'rolled-back-id', 'reset', 'rolled-back')
                    transaction.set_rollback(True)
            enqueue.assert_called_once_with('staff', created.id)

    def test_review_link_requires_login_mfa_role_and_csrf(self):
        client = Client(enforce_csrf_checks=True)
        link = self.review_link(self.approval)
        login = reverse('console_login')
        activate = reverse('console_mfa_activate')
        self.assertRedirects(client.get(link), login)
        client.get(login)
        activation_code = issue_console_activation(self.reviewer)

        def post(url, **fields):
            return client.post(url, {**fields, 'csrfmiddlewaretoken': client.cookies['csrftoken'].value})

        self.assertRedirects(post(login, username=self.reviewer.username, password=self.password), activate)
        self.assertRedirects(client.get(link), login, fetch_redirect_response=False)
        first_step = post(activate, action='start', activation_code=activation_code)
        secret = first_step.context['provisioning']['secret']
        self.assertEqual(post(activate, action='confirm', code=pyotp.TOTP(secret).now()).status_code, 200)
        same_realm = self.create_request('staff', 'other-staff-record')
        other_realm = self.create_request('other', 'other-realm-record')
        page = client.get(link)
        self.assertContains(page, self.approval.requester)
        self.assertNotContains(page, same_realm.requester)
        self.assertNotContains(client.get(self.review_link(other_realm)), other_realm.requester)
        self.assertEqual(client.get(reverse('console_approvals'), {'request': 'invalid'}).status_code, 404)
        decision = reverse('console_approval_decision', args=(self.approval.pk, 'approve'))
        self.assertEqual(client.get(decision).status_code, 405)
        self.assertEqual(client.post(decision).status_code, 403)
        self.assertRedirects(post(decision), reverse('console_approvals'))
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.status, ApprovalRequest.Status.APPROVED)
        revoke_role(self.reviewer, 'approver', 'staff')
        self.assertEqual(client.get(link).status_code, 403)
