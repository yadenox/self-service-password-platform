from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from io import StringIO
from threading import Barrier
from unittest.mock import MagicMock, patch

from django.core import mail
from django.core.cache import cache
from django.core.cache.backends.locmem import LocMemCache
from django.core.management import call_command, CommandError
from django.test import SimpleTestCase, override_settings
from ldap3 import DEREF_NEVER

from apps.password_manager.expiry_reminders import (
    PAGED_RESULTS_OID,
    ReminderScanError,
    iter_reminder_accounts,
)
from apps.password_manager.notifications import Recipient, deliver_expiry_reminder, deliver_notification_test, notify_operation
from apps.password_manager.office_notifications import OfficeChannel
from utils.config import get_config
from utils.ldap.adapter import LDAPAdapter


BASE_DN = 'dc=example,dc=invalid'
REMINDER_DN = f'ou=staff,{BASE_DN}'
USER_DN = f'uid=staff1,{REMINDER_DN}'
NOW = datetime(2026, 6, 20, 15, tzinfo=timezone.utc)
EXPIRY = datetime(2026, 6, 21, 17, tzinfo=timezone.utc)
COMMAND_MODULE = 'apps.password_manager.management.commands.remind_expiry'
EXPIRY_MODULE = 'apps.password_manager.expiry_reminders'
NOTIFICATION_MODULE = 'apps.password_manager.notifications'


def directory_adapter():
    adapter = MagicMock()
    adapter.__enter__.return_value = adapter
    adapter.base_dn = BASE_DN
    adapter.username_attr = 'uid'
    adapter.stable_id_attr = 'entryUUID'
    adapter._stable_id.side_effect = lambda entry: entry.entry_raw_attributes['entryUUID'][0].decode()
    adapter.search_filter = '(&(objectClass=inetOrgPerson)(uid={username}))'
    adapter._user_search_filter.side_effect = lambda value: LDAPAdapter._user_search_filter(adapter, value)
    adapter.resolve_identity.return_value = {
        'username': 'staff1',
        'dn': USER_DN,
        'stable_id': 'entry-1',
    }
    adapter.search_user.return_value = True, {'mail': 'employee@example.invalid'}
    adapter.get_account_status.return_value = True, {
        'password_expiry_known': True,
        'password_expires_at': EXPIRY,
    }
    return adapter


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class OperationNotificationTests(SimpleTestCase):
    def setUp(self):
        self.adapter = directory_adapter()
        self.factory = self.enterContext(patch(
            f'{NOTIFICATION_MODULE}.LDAPFactory.create_adapter', return_value=self.adapter,
        ))

    def test_defaults_off(self):
        self.assertFalse(notify_operation('staff1', 'change', stable_id='entry-1'))
        self.factory.assert_not_called()
        self.assertEqual(mail.outbox, [])

    @override_settings(PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=True)
    def test_sends_each_supported_operation_to_the_bound_directory_mailbox(self):
        for operation in ('change', 'reset', 'unlock'):
            with self.subTest(operation=operation):
                self.assertTrue(notify_operation('staff1', operation, stable_id='entry-1'))

        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual({message.subject for message in mail.outbox}, {'密码修改通知', '密码重置通知', '账号解锁通知'})
        self.assertTrue(all(message.to == ['employee@example.invalid'] for message in mail.outbox))
        self.adapter.search_user.assert_called_with('staff1', attributes=['mail'])
        self.assertNotIn('staff1', ''.join(message.body for message in mail.outbox))

    @override_settings(PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=True)
    def test_requires_the_stable_id_from_the_confirmed_write(self):
        self.assertFalse(notify_operation('staff1', 'reset'))
        self.factory.assert_not_called()
        self.assertFalse(notify_operation('staff1', 'reset', stable_id='replaced-entry'))
        self.adapter.search_user.assert_not_called()
        self.assertEqual(mail.outbox, [])

    @override_settings(PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=True)
    def test_skips_missing_malformed_or_multivalued_mail(self):
        for address in (
            None,
            ['first@example.invalid', 'second@example.invalid'],
            'staff1',
            'first@example.invalid\r\nBcc: second@example.invalid',
        ):
            with self.subTest(address=address):
                self.adapter.search_user.return_value = True, {'mail': address}
                self.assertFalse(notify_operation('staff1', 'reset', stable_id='entry-1'))
        self.assertEqual(mail.outbox, [])

    @override_settings(PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=True)
    def test_mail_failure_is_absorbed_and_redacted(self):
        with patch(f'{NOTIFICATION_MODULE}.send_mail', side_effect=OSError('sensitive SMTP response')):
            with self.assertLogs(NOTIFICATION_MODULE, level='WARNING') as captured:
                self.assertFalse(notify_operation('staff1', 'unlock', stable_id='entry-1'))
        self.assertNotIn('sensitive SMTP response', '\n'.join(captured.output))
        self.assertEqual(mail.outbox, [])


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    TIME_ZONE='Asia/Shanghai',
    USE_TZ=True,
    PASSWORD_EXPIRY_REMINDER_BASE_DN=REMINDER_DN,
    PASSWORD_EXPIRY_REMINDER_DAYS=[2],
)
class ExpiryReminderTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.adapter = directory_adapter()
        self.enterContext(patch(f'{EXPIRY_MODULE}.LDAPFactory.create_adapter', return_value=self.adapter))
        self.clock = self.enterContext(patch(f'{EXPIRY_MODULE}.timezone.now', return_value=NOW))
        self.lock = MagicMock()
        self.task_lock = self.enterContext(patch(f'{EXPIRY_MODULE}.expiry_task_lock', return_value=nullcontext(self.lock)))
        self.scan = self.enterContext(patch(f'{EXPIRY_MODULE}.iter_reminder_accounts', return_value=[('staff1', USER_DN, 'entry-1')]))

    def test_default_dry_run_reads_the_candidate_without_sending_or_reserving(self):
        output = StringIO()
        with patch(f'{EXPIRY_MODULE}.reserve_reminder') as reserve:
            call_command('remind_expiry', stdout=output)
        self.scan.assert_called_once_with(REMINDER_DN, read_only=True)
        self.adapter.get_account_status.assert_called_once_with('staff1')
        self.adapter.search_user.assert_called_once_with('staff1', attributes=['mail'])
        self.assertIn('预演完成。扫描 1，符合条件 1，已发送 0', output.getvalue())
        self.assertNotIn('employee@example.invalid', output.getvalue())
        reserve.assert_not_called()
        self.assertEqual(mail.outbox, [])

    def test_no_send_without_explicit_enablement(self):
        with self.assertRaisesMessage(CommandError, '密码到期提醒尚未启用'):
            call_command('remind_expiry', '--send')
        self.scan.assert_not_called()

    @override_settings(PASSWORD_EXPIRY_REMINDERS_ENABLED=True)
    def test_live_send_rejects_process_local_cache(self):
        with self.assertRaisesMessage(CommandError, '正式发送需要共享 Redis 缓存'):
            call_command('remind_expiry', '--send')
        self.scan.assert_not_called()

    @override_settings(PASSWORD_EXPIRY_REMINDERS_ENABLED=True)
    def test_same_expiry_and_day_are_reserved_once_across_command_runs(self):
        with patch(f'{COMMAND_MODULE}.RedisCache', LocMemCache):
            call_command('remind_expiry', '--dry-run', stdout=StringIO())
            call_command('remind_expiry', '--send', stdout=StringIO())
            duplicate_output = StringIO()
            call_command('remind_expiry', '--send', stdout=duplicate_output)
            self.adapter.get_account_status.return_value[1]['password_expires_at'] += timedelta(hours=1)
            call_command('remind_expiry', '--send', stdout=StringIO())

        self.assertIn('重复 1', duplicate_output.getvalue())
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[0].to, ['employee@example.invalid'])
        self.assertIn('2026-06-22 01:00+08:00', mail.outbox[0].body)

    @override_settings(PASSWORD_EXPIRY_REMINDERS_ENABLED=True)
    def test_cache_failure_aborts_without_a_mail_attempt(self):
        with patch(f'{COMMAND_MODULE}.RedisCache', LocMemCache):
            with patch.object(LocMemCache, 'add', side_effect=OSError('private cache connection')):
                with self.assertRaisesMessage(CommandError, '无法写入提醒去重缓存') as captured:
                    call_command('remind_expiry', '--send', stdout=StringIO())
        self.assertNotIn('private cache connection', str(captured.exception))
        self.assertEqual(mail.outbox, [])

    @override_settings(PASSWORD_EXPIRY_REMINDERS_ENABLED=True)
    def test_uncertain_mail_delivery_keeps_the_reservation(self):
        with patch(f'{COMMAND_MODULE}.RedisCache', LocMemCache):
            with patch(f'{NOTIFICATION_MODULE}.send_mail', side_effect=OSError('private SMTP response')) as send:
                with self.assertRaisesMessage(CommandError, '部分账号状态读取或提醒发送失败'):
                    call_command('remind_expiry', '--send', stdout=StringIO())
                call_command('remind_expiry', '--send', stdout=StringIO())
        send.assert_called_once()

    def test_unknown_never_expired_or_rebound_records_skip_mail_lookup(self):
        statuses = (
            {'password_expiry_known': False, 'password_expires_at': EXPIRY},
            {'password_expiry_known': True, 'password_expires_at': None},
            {'password_expiry_known': True, 'password_expires_at': NOW},
            {'password_expiry_known': True, 'password_expires_at': EXPIRY, 'password_expired': True},
        )
        for status in statuses:
            with self.subTest(status=status):
                self.adapter.get_account_status.return_value = True, status
                output = StringIO()
                call_command('remind_expiry', stdout=output)
                self.assertIn('跳过 1', output.getvalue())

        self.adapter.resolve_identity.return_value['dn'] = f'uid=staff1,ou=elsewhere,{BASE_DN}'
        self.adapter.get_account_status.return_value = True, statuses[-1]
        call_command('remind_expiry', stdout=StringIO())
        self.adapter.search_user.assert_not_called()

    @override_settings(PASSWORD_EXPIRY_REMINDERS_ENABLED=True, PASSWORD_EXPIRY_REMINDER_DAYS=[0])
    def test_same_local_day_before_and_after_expiry_are_distinct(self):
        config = get_config()
        data = config.to_dict()
        data['notifications'] = {'expiry': {'expired_days': [0]}}
        self.adapter.get_account_status.return_value[1]['password_expires_at'] = NOW + timedelta(minutes=20)
        with patch.object(config, '_config', data), patch(f'{COMMAND_MODULE}.RedisCache', LocMemCache):
            call_command('remind_expiry', '--send', stdout=StringIO())
            self.clock.return_value = NOW + timedelta(minutes=40)
            self.adapter.get_account_status.return_value[1]['password_expired'] = True
            call_command('remind_expiry', '--send', stdout=StringIO())
            call_command('remind_expiry', '--send', stdout=StringIO())
        self.assertEqual([message.subject for message in mail.outbox], ['密码到期提醒', '密码过期提醒'])

    @override_settings(PASSWORD_EXPIRY_REMINDERS_ENABLED=True)
    def test_scanned_and_resolved_stable_ids_must_match(self):
        self.adapter.resolve_identity.return_value['stable_id'] = 'replaced-entry'
        with patch(f'{COMMAND_MODULE}.RedisCache', LocMemCache):
            call_command('remind_expiry', '--send', stdout=StringIO())
        self.adapter.search_user.assert_not_called()
        self.assertEqual(mail.outbox, [])

    @override_settings(PASSWORD_EXPIRY_REMINDERS_ENABLED=True)
    def test_active_realm_task_and_lost_ownership_prevent_delivery(self):
        with patch(f'{COMMAND_MODULE}.RedisCache', LocMemCache):
            self.task_lock.return_value = nullcontext(None)
            output = StringIO()
            call_command('remind_expiry', '--send', stdout=output)
            self.assertIn('该目录域的提醒任务已在运行', output.getvalue())
            self.scan.assert_not_called()
            self.task_lock.return_value = nullcontext(self.lock)
            self.lock.extend.return_value = False
            with self.assertRaisesMessage(CommandError, '提醒任务锁已失效'):
                call_command('remind_expiry', '--send', stdout=StringIO())
        self.assertEqual(mail.outbox, [])

    def prepare_channels(self, strategy):
        config = get_config()
        data = config.to_dict()
        data['notifications'] = {'expiry': {'strategy': strategy, 'channel_priority': ['wework', 'email']}}
        self.enterContext(patch.object(config, '_config', data))
        office = OfficeChannel('wework', 'officeId', {'corp_id': 'fixture', 'agent_id': 1})
        self.enterContext(patch(f'{EXPIRY_MODULE}.office_channels', return_value=[office]))
        self.adapter.search_user.return_value[1]['officeId'] = 'platform-member-fixture'

    @override_settings(PASSWORD_EXPIRY_REMINDERS_ENABLED=True)
    def test_priority_preview_chooses_first_channel_and_unknown_stops_fallback(self):
        self.prepare_channels('priority')
        with patch(f'{COMMAND_MODULE}.RedisCache', LocMemCache):
            output = StringIO()
            with patch(f'{EXPIRY_MODULE}.deliver_expiry_reminder', return_value=('unknown', 'transport')) as send:
                call_command('remind_expiry', stdout=output)
                self.assertIn('wework 候选 1，选中 1', output.getvalue())
                self.assertIn('email 候选 1，选中 0', output.getvalue())
                send.assert_not_called()
                with self.assertRaisesMessage(CommandError, '有投递结果未知'):
                    call_command('remind_expiry', '--send', stdout=StringIO())
                call_command('remind_expiry', '--send', stdout=StringIO())
        self.assertEqual([call.args[0].channel for call in send.call_args_list], ['wework'])

    @override_settings(PASSWORD_EXPIRY_REMINDERS_ENABLED=True)
    def test_priority_can_fall_back_only_after_confirmed_failure(self):
        self.prepare_channels('priority')
        outcomes = [('failed', 'rejected'), ('accepted', '')]
        with (patch(f'{COMMAND_MODULE}.RedisCache', LocMemCache),
              patch(f'{EXPIRY_MODULE}.deliver_expiry_reminder', side_effect=outcomes) as send):
            with self.assertRaises(CommandError):
                call_command('remind_expiry', '--send', stdout=StringIO())
            call_command('remind_expiry', '--send', stdout=StringIO())
        self.assertEqual([call.args[0].channel for call in send.call_args_list], ['wework', 'email'])

    @override_settings(PUBLIC_ORIGIN='https://service.example.invalid')
    def test_office_test_and_formal_reminders_share_the_provider_link(self):
        config = get_config()
        realm = config.realm_names()[0]
        for provider, endpoint in (('fifth', '/auth'), ('wework', '/auth/wework')):
            with self.subTest(provider=provider), patch.object(config, 'enabled_providers', return_value=[provider]):
                office = OfficeChannel(provider, 'officeId', {})
                recipient = Recipient('office-1', office=office)
                with patch.object(office, 'deliver', return_value=('accepted', '')) as send:
                    self.assertEqual(deliver_notification_test(recipient), 'accepted')
                    self.assertEqual(deliver_expiry_reminder(recipient, EXPIRY), ('accepted', ''))
                query = f'realm={realm}&next=serviceCenter'
                if provider == 'fifth':
                    query += '&provider=fifth'
                self.assertEqual(send.call_count, 2)
                for call in send.call_args_list:
                    self.assertIn(f'https://service.example.invalid{endpoint}?{query}', call.args[1])

    @override_settings(PASSWORD_EXPIRY_REMINDERS_ENABLED=True)
    def test_all_channels_are_dispatched_without_waiting_for_each_other(self):
        self.prepare_channels('all')
        barrier = Barrier(2, timeout=3)

        def send(recipient, expires_at, *, expired):
            barrier.wait()
            return 'accepted', ''

        with (patch(f'{COMMAND_MODULE}.RedisCache', LocMemCache),
              patch(f'{EXPIRY_MODULE}.deliver_expiry_reminder', side_effect=send) as transport):
            call_command('remind_expiry', '--send', stdout=StringIO())
        self.assertCountEqual([call.args[0].channel for call in transport.call_args_list], ['wework', 'email'])


class DirectoryPaginationTests(SimpleTestCase):
    def setUp(self):
        self.adapter = directory_adapter()
        self.connection = self.adapter.conn
        self.adapter.search_controls = [('1.2.840.113556.1.4.1339', False, None)]
        self.enterContext(patch(f'{EXPIRY_MODULE}.LDAPFactory.create_adapter', return_value=self.adapter))

    def test_restricts_subtree_requests_identity_fields_and_disables_referrals(self):
        def search(*args, paged_cookie, **kwargs):
            self.connection.result = {
                'result': 0,
                'controls': {PAGED_RESULTS_OID: {'value': {'cookie': b'next' if paged_cookie is None else b''}}},
            }
            self.connection.response = [{
                'type': 'searchResEntry',
                'dn': USER_DN,
                'attributes': {'uid': ['staff1']},
                'raw_attributes': {'entryUUID': [b'entry-1']},
            }] if paged_cookie is None else []

        self.connection.search.side_effect = search
        self.assertEqual(list(iter_reminder_accounts(REMINDER_DN)), [('staff1', USER_DN, 'entry-1')])
        self.assertFalse(self.connection.auto_referrals)
        self.assertEqual(self.connection.search.call_count, 2)
        for call in self.connection.search.call_args_list:
            self.assertEqual(call.args, (REMINDER_DN, '(&(uid=*)(&(objectClass=inetOrgPerson)(uid=*)))'))
            self.assertEqual(call.kwargs['dereference_aliases'], DEREF_NEVER)
            self.assertEqual(call.kwargs['attributes'], ['uid', 'entryUUID'])
            self.assertEqual(call.kwargs['controls'], self.adapter.search_controls)
            self.assertTrue(call.kwargs['paged_criticality'])
        self.assertEqual(self.connection.search.call_args.kwargs['paged_cookie'], b'next')

    def test_refuses_outside_base_or_server_referral(self):
        with self.assertRaisesMessage(ReminderScanError, '提醒范围必须位于配置的目录查询范围内'):
            list(iter_reminder_accounts('dc=outside,dc=invalid'))
        self.adapter.__enter__.assert_not_called()

        self.connection.result = {'result': 0}
        self.connection.response = [{'type': 'searchResRef'}]
        with self.assertRaisesMessage(ReminderScanError, '目录分页查询失败或返回了转介'):
            list(iter_reminder_accounts(REMINDER_DN))
