from copy import deepcopy
from datetime import timedelta
import re
from unittest.mock import MagicMock, Mock, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.control.audit_models import AuditEvent
from apps.control.notice_delivery_models import NoticeDelivery, NoticeRun
from apps.control.office_link_models import OfficeIdentityLink
from apps.control.permissions import SESSION_COOKIE, bootstrap_roles, grant_role
from apps.password_manager import expiry_runtime
from apps.password_manager.expiry_reminders import resolve_test_recipient
from apps.password_manager.expiry_sms import _Recipient as SmsRecipient
from apps.password_manager.notifications import Recipient, deliver_notification_test
from apps.password_manager.office_notifications import OfficeMessageAdapter, OfficeMessageExtension, office_message_adapters
from utils.audit_logger import AuditPersistenceError
from utils.config import get_config
from utils.config.managed import ManagedField, describe_managed_fields


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
class ControlNoticeTests(TestCase):
    password = 'offline-notice-admin-password'
    stable_id = 'fixture-directory-stable-id'
    email = 'notices-fixture@example.invalid'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        config = get_config()
        self.enterContext(patch.dict(config._config, {
            'realms': {
                'staff': {'label': '员工域', 'notifications': {'testing': {'accounts': {
                    'test-lab': {'username': 'fixture-employee', 'stable_id': self.stable_id,
                                 'channels': ['email', 'sms'], 'label': '通知测试账号'},
                }}}},
                'branch': {'label': '分支域'},
            },
        }))
        bootstrap_roles()
        users = get_user_model().objects
        self.admin = users.create_user('notice-admin', password=self.password)
        grant_role(self.admin, 'system')
        self.resolver = self.enterContext(patch('apps.control.notice_views.expiry_reminders.resolve_test_recipient'))
        self.resolver.return_value = Recipient(self.email, realm='staff', stable_id=self.stable_id)
        self.transport = self.enterContext(patch('apps.control.notice_views.deliver_notification_test', return_value='accepted'))

    def sign_in(self, user=None):
        response = self.client.post(reverse('console_login'), {
            'username': (user or self.admin).get_username(), 'password': self.password,
        })
        self.assertIn(SESSION_COOKIE, response.cookies)

    def prepare(self, channel='email', realm='staff', **extra):
        return self.client.post(reverse('console_notice_test_prepare'), {
            **{'realm': realm, 'account': 'test-lab', 'channel': channel}, **extra,
        })

    def send(self, token, **extra):
        return self.client.post(reverse('console_notice_test'), {
            **{'realm': 'staff', 'confirmation': token, 'confirmed': 'yes'}, **extra,
        })

    def test_only_managed_system_admin_can_open_and_scope_notifications(self):
        url = reverse('console_notices')
        self.assertRedirects(self.client.get(url), reverse('console_login'))
        operator = get_user_model().objects.create_user('notice-operator', password=self.password)
        grant_role(operator, 'operator', 'staff')
        self.sign_in(operator)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.post(reverse('console_logout'))
        self.sign_in()
        with self.settings(SSPP_MANAGED_CONFIG=False):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get(url), '通知测试账号')
        self.assertContains(self.client.get(url, {'realm': 'staff'}), '通知测试账号')
        self.assertNotContains(self.client.get(url, {'realm': 'branch'}), '通知测试账号')
        self.assertEqual(self.client.get(url, {'realm': 'missing'}).status_code, 404)
        grant_role(self.admin, 'operator', 'staff')
        self.assertEqual(self.client.get(url, {'realm': 'branch'}).status_code, 404)
        self.resolver.assert_not_called()

    def test_preview_displays_only_counts_and_limits_repeated_scans(self):
        self.sign_in()
        url = reverse('console_notice_preview')
        with patch('apps.control.notice_views.expiry_reminders.preview_expiry', return_value={
            'scanned': 4, 'eligible': 2, 'skipped': 2, 'recipient': self.email,
            'channels': {'email': {'candidates': 2, 'selected': 1, 'recipient': self.email}},
        }) as preview:
            response = self.client.post(url, {'realm': 'staff'})
            self.assertContains(response, '已扫描 4 个账号，2 个符合条件，跳过 2 个。')
            self.assertNotContains(response, self.email)
            self.assertEqual(self.client.post(url, {'realm': 'staff'}).status_code, 429)
            preview.assert_called_once_with('staff')
        self.transport.assert_not_called()
        self.assertFalse(NoticeDelivery.objects.exists())
        self.assertFalse(NoticeRun.objects.exists())

    def test_channel_pagination_keeps_get_scope_and_preserves_the_post_preview(self):
        self.sign_in()
        summary = [{'channel': f'Example {index:02}', 'name': f'fixture-{index:02}', 'enabled': index >= 10,
                    'operation_enabled': index % 2 == 0, 'operation_status': '-'}
                   for index in range(12)]
        with patch('apps.control.notice_views._channel_summary', return_value=summary):
            overview = reverse('console_notices')
            result = self.client.get(overview, {'realm': 'staff', 'page': 2, 'confirmation': 'query-credential'})
            self.assertContains(result, 'Example 11')
            self.assertNotContains(result, 'Example 00')
            self.assertNotContains(result, 'query-credential')
            self.assertNotContains(result, 'data-local-pagination')
            self.assertEqual(result.context['page'].previous_url, '?realm=staff&page=1')
            filtered = self.client.get(overview, {'realm': 'staff', 'expiry': 'enabled', 'q': 'fixture-11'})
            self.assertEqual(filtered.context['page'].paginator.count, 1)
            self.assertContains(filtered, 'Example 11')
            self.assertNotContains(filtered, 'Example 10')
            self.assertContains(filtered, 'name="q" value="fixture-11"')
            with patch('apps.control.notice_views.expiry_reminders.preview_expiry', return_value={
                'scanned': 4, 'eligible': 2, 'skipped': 2,
                'channels': {'email': {'candidates': 2, 'selected': 1}},
            }) as preview:
                result = self.client.post(reverse('console_notice_preview') + '?page=2', {'realm': 'staff'})
                self.assertContains(result, '已扫描 4 个账号，2 个符合条件，跳过 2 个。')
                self.assertContains(result, 'Example 00')
                self.assertContains(result, 'Example 11')
                self.assertContains(result, 'data-local-pagination', count=2)
                self.assertContains(result, 'table-pagination.js?v=2')
                self.assertContains(result, 'data-local-search')
                self.assertIsNone(result.context['page'])
                preview.assert_called_once_with('staff')

    def test_test_send_rechecks_and_records_only_one_approved_recipient(self):
        self.sign_in()
        response = self.prepare()
        self.assertContains(response, self.resolver.return_value.masked)
        self.assertNotContains(response, self.email)
        self.assertNotContains(response, self.stable_id)
        self.transport.assert_not_called()
        token = response.context['confirmation']['token']
        self.assertEqual(self.send(token, recipient='arbitrary@example.invalid').status_code, 400)
        self.assertEqual(self.send(token, realm='branch').status_code, 409)
        self.assertContains(self.send(token), '渠道已受理')
        self.assertEqual(self.send(token).status_code, 409)
        self.transport.assert_called_once_with(self.resolver.return_value)
        self.assertEqual(self.resolver.call_count, 2)
        self.resolver.assert_called_with('email', {
            'realm': 'staff', 'username': 'fixture-employee', 'stable_id': self.stable_id,
        })
        row = NoticeDelivery.objects.get()
        self.assertEqual((row.realm, row.kind, row.channel, row.outcome), ('staff', 'test', 'email', 'accepted'))
        self.assertNotIn(self.email, row.recipient_digest)
        self.assertTrue(AuditEvent.objects.filter(realm='staff', data__operation='notice_test', data__status='success').exists())

    def test_sms_confirmation_binds_number_and_valid_send_uses_private_recipient(self):
        self.sign_in()
        number = '13800138000'
        self.resolver.return_value = Recipient(None, sms=SmsRecipient(number, 'staff', False),
                                               realm='staff', stable_id=self.stable_id)
        response = self.prepare('sms')
        self.assertContains(response, '138****8000')
        self.assertNotContains(response, number)
        token = response.context['confirmation']['token']
        new_number = '13800139999'
        self.resolver.return_value = Recipient(None, sms=SmsRecipient(new_number, 'staff', False),
                                               realm='staff', stable_id=self.stable_id)
        self.assertEqual(self.send(token).status_code, 409)
        self.assertFalse(NoticeDelivery.objects.exists())
        self.transport.assert_not_called()
        token = self.prepare('sms').context['confirmation']['token']
        self.assertContains(self.send(token), '渠道已受理')
        self.transport.assert_called_once_with(self.resolver.return_value)
        self.assertEqual(NoticeDelivery.objects.get().channel, 'sms')

    def test_mock_sms_confirmation_cannot_be_used_after_switching_to_real_transport(self):
        self.sign_in()
        number = '13800138000'
        self.resolver.return_value = Recipient(None, sms=SmsRecipient(number, 'staff', True),
                                               realm='staff', stable_id=self.stable_id)
        token = self.prepare('sms').context['confirmation']['token']
        self.resolver.return_value = Recipient(None, sms=SmsRecipient(number, 'staff', False),
                                               realm='staff', stable_id=self.stable_id)
        self.assertEqual(self.send(token).status_code, 409)
        self.transport.assert_not_called()

    def test_invalid_message_adapter_is_reported_and_isolated(self):
        from apps.password_manager.office_notifications import office_message_rejections

        class InvalidAdapter(OfficeMessageAdapter):
            def deliver(self, recipient):
                raise AssertionError

        office_message_adapters.cache_clear()
        self.addCleanup(office_message_adapters.cache_clear)
        with patch('apps.password_manager.office_notifications.discover_provider_classes',
                   return_value=[('broken_adapter', InvalidAdapter)]):
            self.assertNotIn('broken_adapter', office_message_adapters())
            self.assertIn('broken_adapter', office_message_rejections())

    def test_discovered_office_adapter_has_its_own_fields_preview_and_test_send(self):
        delivered = Mock(return_value=('accepted', ''))

        class FixtureMessageAdapter(OfficeMessageAdapter):
            message_extension = OfficeMessageExtension(
                label='合成办公消息', capabilities=frozenset({'expiry'}), recipient_pattern=re.compile(r'office-[0-9]+'),
                credential_fields=(ManagedField('app_id', '应用标识', deployment_editable=True),
                                   ManagedField('token', '令牌', secret=True)),
                scope_fields=('app_id',),
            )

            def deliver(self, recipient, message):
                return delivered(recipient, message, self.credentials)

        channel = 'fixture_message'
        config = get_config()
        values = deepcopy(config.to_dict())
        realm_notice = values['realms']['staff']['notifications']
        realm_notice['office'] = {
            channel: {'recipient_attribute': 'employeeMessageId', 'app_id': 'fixture-app', 'token': 'fixture-transport-secret'},
        }
        realm_notice['testing']['accounts']['test-lab']['channels'] = [channel, 'oidc']
        realm_notice['expiry'] = {'base_dn': 'ou=staff,dc=example,dc=invalid'}
        values['notifications']['office'] = {'expiry': {'enabled': True}}
        values['notifications']['expiry']['channel_priority'] = [channel]
        dn = 'uid=fixture-employee,ou=staff,dc=example,dc=invalid'
        adapter = MagicMock()
        adapter.__enter__.return_value = adapter
        adapter.resolve_identity.return_value = {'username': 'fixture-employee', 'stable_id': self.stable_id, 'dn': dn}
        adapter.search_user.return_value = (True, {'employeeMessageId': 'office-982'})
        adapter.get_account_status.return_value = (True, {
            'password_expiry_known': True, 'password_expires_at': timezone.now() + timedelta(days=7),
        })
        office_message_adapters.cache_clear()
        self.addCleanup(office_message_adapters.cache_clear)
        self.resolver.side_effect = resolve_test_recipient
        self.transport.side_effect = deliver_notification_test
        with patch('apps.password_manager.office_notifications.discover_provider_classes',
                   return_value=[(channel, FixtureMessageAdapter), ('another_message', FixtureMessageAdapter)]), \
                patch.object(config, '_config', values), \
                patch('apps.password_manager.expiry_reminders.LDAPFactory.create_adapter', return_value=adapter), \
                patch('apps.password_manager.expiry_reminders.iter_reminder_accounts',
                      return_value=[('fixture-employee', dn, self.stable_id)]), \
                patch('socket.socket.connect', side_effect=AssertionError('Unexpected network call')):
            fields = {row['path']: row for row in describe_managed_fields(config, {})}
            token_path = 'realms.staff.notifications.office.fixture_message.token'
            from apps.control.deployment_changes import _project
            _, editable, _ = _project(values, b'test', '0' * 64)
            self.assertIn(('realms', 'realm-1', 'notifications', 'office', channel, 'app_id'), editable)
            self.assertFalse(any(path[-1] == 'token' for path in editable))
            self.assertTrue(fields[token_path]['yaml_first'])
            group = fields[token_path]['module_id']
            self.assertEqual(group, 'staff.notifications.office.fixture_message')
            self.assertEqual({path for path, item in fields.items() if item['module_id'] == group}, {
                token_path, 'realms.staff.notifications.office.fixture_message.app_id',
                'realms.staff.notifications.office.fixture_message.recipient_attribute',
            })
            other = fields['realms.staff.notifications.office.another_message.token']
            self.assertNotEqual(fields[token_path]['module_label'], other['module_label'])
            self.assertNotEqual(group, fields['realms.branch.notifications.office.fixture_message.token']['module_id'])
            self.assertIsNone(fields[token_path]['value'])
            self.assertTrue(fields[token_path]['configured'])
            self.sign_in()
            self.assertEqual(self.prepare('oidc').status_code, 403)
            realm_notice['testing']['accounts']['test-lab']['channels'] = [channel]
            preview = self.client.post(reverse('console_notice_preview'), {'realm': 'staff'})
            self.assertContains(preview, '合成办公消息')
            self.assertIn({'channel': '合成办公消息', 'candidates': 1, 'selected': 1}, preview.context['preview']['channels'])
            delivered.assert_not_called()
            response = self.prepare(channel)
            self.assertContains(response, '合成办公消息')
            self.assertNotContains(response, 'office-982')
            self.assertNotContains(response, 'fixture-transport-secret')
            self.assertContains(self.send(response.context['confirmation']['token']), '渠道已受理')
        self.assertEqual(delivered.call_args.args[0], 'office-982')
        self.assertEqual(NoticeDelivery.objects.get().channel, channel)

    def test_send_requires_csrf_and_recent_mfa(self):
        self.sign_in()
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.cookies[SESSION_COOKIE] = self.client.cookies[SESSION_COOKIE].value
        url = reverse('console_notice_test')
        self.assertEqual(csrf_client.post(url, {'realm': 'staff'}).status_code, 403)
        with patch('apps.control.mfa.recent_console_mfa', return_value=False):
            self.assertEqual(self.send('a' * 32).status_code, 403)
            self.assertEqual(self.prepare().status_code, 403)
        self.resolver.assert_not_called()
        self.transport.assert_not_called()

    def test_allowlist_rejects_raw_accounts_and_unlisted_channels_before_lookup(self):
        self.sign_in()
        self.assertEqual(self.prepare(account=self.email).status_code, 403)
        self.assertEqual(self.prepare('feishu').status_code, 403)
        self.assertEqual(self.prepare(realm='branch').status_code, 403)
        self.resolver.assert_not_called()
        self.transport.assert_not_called()

    def test_confirmation_is_bound_to_console_session_and_target_is_rate_limited(self):
        self.sign_in()
        token = self.prepare().context['confirmation']['token']
        self.client.post(reverse('console_logout'))
        self.sign_in()
        self.assertEqual(self.send(token).status_code, 409)
        first = self.prepare().context['confirmation']['token']
        second = self.prepare().context['confirmation']['token']
        self.assertContains(self.send(first), '渠道已受理')
        self.assertEqual(self.send(second).status_code, 429)
        self.transport.assert_called_once()

    def test_no_transport_when_mandatory_audit_fails(self):
        self.sign_in()
        token = self.prepare().context['confirmation']['token']

        def audit(*args, require_persistence=False, **kwargs):
            if require_persistence:
                raise AuditPersistenceError('isolated audit failure')

        with patch('utils.audit_logger.AuditLogger.log_admin_event', side_effect=audit):
            self.assertEqual(self.send(token).status_code, 503)
        self.assertFalse(NoticeDelivery.objects.exists())
        self.transport.assert_not_called()

    def test_read_only_reports_scope_records_and_do_not_expose_raw_identities(self):
        self.sign_in()
        now = timezone.now()
        visible = NoticeDelivery.objects.create(realm='staff', kind='expiry', expired=True, channel='email',
                                                 recipient_digest='a' * 64, last_attempt_at=now)
        hidden = NoticeDelivery.objects.create(realm='branch', kind='test', channel='email',
                                                recipient_digest='b' * 64, last_attempt_at=now)
        response = self.client.get(reverse('console_notice_deliveries'), {'realm': 'staff'})
        self.assertContains(response, str(visible.pk))
        self.assertContains(response, '过期提醒')
        self.assertNotContains(response, 'a' * 64)
        self.assertNotContains(response, str(hidden.pk))
        NoticeRun.objects.create(realm='staff', kind='expiry', failed=True, finished_at=now)
        NoticeRun.objects.create(realm='branch', kind='expiry', delivered_count=987)
        with patch('apps.password_manager.expiry_scheduler.job_status', return_value={
            'enabled': True, 'source': 'cron', 'time': '09:00', 'timezone': 'Asia/Shanghai',
            'last_status': 'succeeded', 'last_run_at': now.isoformat(),
        }):
            response = self.client.get(reverse('console_notice_jobs'), {'realm': 'staff'})
        self.assertContains(response, 'cron')
        self.assertContains(response, '成功')
        self.assertEqual(response.context['entries'][0]['status'], '失败')
        self.assertNotContains(response, '987')

    def test_delivery_filters_apply_before_both_pagers_and_search_only_visible_digest(self):
        self.sign_in()
        now = timezone.now()
        expired = {'kind': 'expiry', 'channel': 'email', 'expired': True, 'outcome': 'failed',
                   'recipient_digest': 'a' * 64, 'last_attempt_at': now}
        NoticeDelivery.objects.bulk_create([
            *(NoticeDelivery(realm='staff', **expired) for _ in range(11)),
            NoticeDelivery(realm='staff', **{**expired, 'expired': False}),
            NoticeDelivery(realm='staff', **{**expired, 'channel': 'sms'}),
            NoticeDelivery(realm='branch', **expired),
        ])
        url = reverse('console_notice_deliveries')
        response = self.client.get(url, {'realm': 'staff', 'kind': 'expired', 'outcome': 'failed',
                                         'q': '邮件', 'password': 'query-credential'})
        self.assertEqual((response.context['page'].paginator.count, len(response.context['entries'])), (11, 10))
        self.assertContains(response, 'rel="next"', count=2)
        self.assertNotContains(response, 'query-credential')
        next_url = response.context['page'].next_url
        self.assertIn('realm=staff', next_url)
        self.assertIn('kind=expired', next_url)
        self.assertIn('outcome=failed', next_url)
        self.assertEqual(len(self.client.get(url + next_url).context['entries']), 1)
        self.assertEqual(self.client.get(url, {'realm': 'staff', 'q': 'a' * 12}).context['page'].paginator.count, 13)
        self.assertEqual(self.client.get(url, {'realm': 'staff', 'q': 'a' * 13}).context['page'].paginator.count, 0)

    def test_job_type_mode_and_state_filters_only_include_the_selected_realm(self):
        self.sign_in()
        now = timezone.now()
        NoticeRun.objects.bulk_create([
            NoticeRun(realm='staff', kind='expiry', delivery_mode='mixed', finished_at=now, delivered_count=3),
            NoticeRun(realm='staff', kind='expiry', delivery_mode='mixed', finished_at=now, failed=True),
            NoticeRun(realm='staff', kind='expiry', delivery_mode='simulated', finished_at=now),
            NoticeRun(realm='branch', kind='expiry', delivery_mode='mixed', finished_at=now),
        ])
        page = self.client.get(reverse('console_notice_jobs'),
                               {'realm': 'staff', 'q': '到期提醒', 'mode': 'mixed', 'status': 'finished'})
        self.assertEqual([entry['sent'] for entry in page.context['entries']], [3])
        self.assertContains(page, 'name="status"')
        self.assertContains(page, 'data-local-filter="state"')
        self.assertContains(page, 'table-pagination.js?v=2')

    def test_jobs_display_independent_versions_and_busy_status(self):
        self.sign_in()
        now = timezone.now()
        with patch.object(expiry_runtime, 'get_managed_runtime_version', return_value=3):
            expiry_runtime.report_worker(cache, 'compose', now)
            expiry_runtime.report_worker(cache, 'systemd', now - timedelta(minutes=5))
        with (patch.object(expiry_runtime, 'get_managed_runtime_version', return_value=4),
              patch.object(expiry_runtime, 'published_version', return_value=4),
              patch.object(expiry_runtime, 'shared_cache', return_value=cache)):
            expiry_runtime.report_external(cache, 'cron', ('staff',), now,
                                           attempt=expiry_runtime.attempt_record('cron', now, 'busy', sent=0))
            response = self.client.get(reverse('console_notice_jobs'), {'realm': 'staff'})
        self.assertContains(response, '常驻调度器 · Compose')
        self.assertContains(response, '外部定时作业 · cron')
        self.assertContains(response, '互斥忙，本次跳过')
        self.assertNotContains(response, '已发送 0')
        self.assertContains(response, 'id="notice-runtime-rows"')
        self.assertContains(response, 'data-local-pagination', count=1)
        self.assertEqual([(title, row['version'], row['state']) for title, row in response.context['job']['runtime_rows']], [
            ('Web', 4, '已确认'), ('常驻调度器', 3, '版本落后，待确认'), ('常驻调度器', 3, '上报过期，待确认'), ('外部定时作业', 4, '已确认'),
        ])

    def test_office_link_revocation_is_scoped_and_audited(self):
        self.sign_in()
        link = OfficeIdentityLink.objects.create(realm='staff', provider='feishu', scope_key='a' * 64,
                                                 identity_key='b' * 64, member_key='c' * 64,
                                                 encrypted_member='synthetic-encrypted-identity')
        url = reverse('console_notice_revoke', args=[link.pk])
        response = self.client.get(reverse('console_notice_links'), {'realm': 'staff'})
        self.assertContains(response, '飞书')
        self.assertNotContains(response, 'synthetic-encrypted-identity')
        self.assertNotContains(response, 'b' * 64)
        self.assertEqual(self.client.post(url, {'realm': 'branch', 'confirmed': 'yes'}).status_code, 404)
        link.refresh_from_db()
        self.assertIsNone(link.revoked_at)
        self.assertEqual(self.client.post(url, {'realm': 'staff', 'confirmed': 'yes'}).status_code, 302)
        link.refresh_from_db()
        self.assertIsNotNone(link.revoked_at)
        self.assertEqual(link.encrypted_member, '')
        self.assertTrue(AuditEvent.objects.filter(realm='staff', data__operation='office_link_revoke').exists())

    def test_link_filters_keep_revoke_action_and_do_not_index_hidden_identifiers(self):
        self.sign_in()
        now = timezone.now()
        records = [
            OfficeIdentityLink(realm=realm, provider=provider, scope_key=str(index) * 64,
                               identity_key='f' * 64, member_key='d' * 64,
                               conflicted_at=conflicted, revoked_at=revoked, encrypted_member='hidden-value')
            for index, (realm, provider, conflicted, revoked) in enumerate((
                ('staff', 'feishu', now, None),
                ('staff', 'feishu', now, now),
                ('staff', 'wework', None, None),
                ('branch', 'feishu', now, None),
            ))
        ]
        conflict = OfficeIdentityLink.objects.bulk_create(records)[0]
        url = reverse('console_notice_links')
        result = self.client.get(url, {'realm': 'staff', 'q': '飞书', 'provider': 'feishu', 'status': 'conflicted'})
        self.assertEqual([entry['id'] for entry in result.context['entries']], [conflict.pk])
        action = reverse('console_notice_revoke', args=[conflict.pk])
        self.assertContains(result, f'action="{action}"')
        self.assertNotContains(result, 'hidden-value')
        self.assertEqual(self.client.get(url, {'realm': 'staff', 'q': 'f' * 12}).context['page'].paginator.count, 3)
        for term in ('f' * 13, 'd' * 12, 'hidden-value'):
            with self.subTest(term=term):
                self.assertEqual(self.client.get(url, {'realm': 'staff', 'q': term}).context['entries'], [])
        self.assertEqual(self.client.post(action, {'realm': 'staff', 'confirmed': 'yes'}).status_code, 302)
