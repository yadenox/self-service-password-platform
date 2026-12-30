from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timedelta
from io import StringIO
from smtplib import SMTPDataError
from unittest.mock import Mock, patch

from django.core.cache.backends.locmem import LocMemCache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, IntegrityError, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.control.audit_models import AuditEvent
from apps.control.notice_delivery import (
    Outcome,
    RetryCandidate,
    finish_delivery,
    finish_run,
    reserve_delivery,
    retry_delivery,
    start_run,
)
from apps.control.notice_delivery_models import DeliveryMode, NoticeDelivery, NoticeRun
from apps.password_manager.expiry_reminders import ReminderCandidate, _send_candidate
from apps.password_manager.notifications import Recipient, notify_operation
from apps.password_manager.office_notifications import OfficeChannel
from utils.audit_logger import AuditPersistenceError
from utils.config.realms import realm_names


@override_settings(CONTROL_ENABLED=False)
class DisabledNoticeTest(SimpleTestCase):
    def test_reservation_uses_no_database(self):
        realm = realm_names()[0]
        self.assertIsNone(start_run(realm))
        reservation = reserve_delivery(realm=realm, channel='email', recipient='test@example.invalid', kind='test')
        self.assertEqual(finish_delivery(reservation, 'accepted'), Outcome.ACCEPTED)
        self.assertIsNone(retry_delivery(realm, reservation.pk, prepare=Mock(side_effect=AssertionError)))


@override_settings(CONTROL_ENABLED=True)
class NoticeDeliveryTest(TestCase):
    def setUp(self):
        self.realm = realm_names()[0]
        self.now = timezone.now()
        self.expires_at = self.now + timedelta(days=1)
        self.stable_id = 'test-directory-stable-id'
        self.recipient = 'test@example.invalid'

    def reserve(self, **options):
        fields = dict(realm=self.realm, stable_id=self.stable_id, channel='email', expires_at=self.expires_at,
                      reminder_day=1, recipient=self.recipient)
        return reserve_delivery(**(fields | options))

    def candidate(self, send, **options):
        fields = dict(stable_id=self.stable_id, expires_at=self.expires_at, recipient=self.recipient, send=send)
        return RetryCandidate(**(fields | options))

    def test_deduplication_ignores_address_changes_and_keeps_only_keyed_digests(self):
        first = self.reserve()
        self.assertIsNone(self.reserve(recipient='replacement@example.invalid'))
        self.assertIsNotNone(self.reserve(channel='wework'))
        with patch('apps.control.notice_delivery.realm_names', return_value=[self.realm, 'other']):
            other = self.reserve(realm='other')
        self.assertNotEqual(first.recipient_digest, other.recipient_digest)
        self.assertNotEqual(first.subject_digest, other.subject_digest)
        self.assertNotEqual(first.subject_digest, self.stable_id)
        self.assertNotEqual(first.recipient_digest, self.recipient)
        finish_delivery(first, 'unrecognized-result', code='test@example.invalid')
        first.refresh_from_db()
        self.assertEqual((first.outcome, first.code), (Outcome.UNKNOWN, ''))

    def test_expired_same_day_is_a_distinct_window(self):
        expiration = self.now.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=30)
        before, after = expiration - timedelta(minutes=1), expiration + timedelta(minutes=1)
        with patch('apps.control.notice_delivery.timezone.now', return_value=before):
            upcoming = self.reserve(expires_at=expiration, reminder_day=0)
        with patch('apps.control.notice_delivery.timezone.now', return_value=after):
            overdue = self.reserve(expires_at=expiration, reminder_day=0, expired=True)
        self.assertNotEqual(upcoming.pk, overdue.pk)
        self.assertTrue(overdue.expired)

    def test_run_summary_holds_original_results_and_counts_uncertain_claims(self):
        run = start_run(self.realm)
        finish_delivery(self.reserve(run=run), 'accepted')
        finish_delivery(self.reserve(run=run, channel='wework'), 'delivered')
        finish_delivery(self.reserve(run=run, channel='ding'), 'failed')
        self.reserve(run=run, channel='feishu')
        finish_run(run, failed=True, skipped=3)
        run.refresh_from_db()
        self.assertIsNotNone(run.finished_at)
        self.assertTrue(run.failed)
        self.assertEqual((run.accepted_count, run.delivered_count, run.failed_count, run.unknown_count,
                          run.skipped_count), (1, 1, 1, 1, 3))

    def test_retry_rejects_other_realms_ineligible_status_or_revalidation_mismatch(self):
        record = self.reserve()
        prepare = Mock(side_effect=AssertionError)
        for outcome in (Outcome.PENDING, Outcome.ACCEPTED, Outcome.DELIVERED, Outcome.UNKNOWN):
            NoticeDelivery.objects.filter(pk=record.pk).update(outcome=outcome)
            self.assertIsNone(retry_delivery(self.realm, record.pk, prepare=prepare))
        NoticeDelivery.objects.filter(pk=record.pk).update(outcome=Outcome.FAILED)
        self.assertIsNone(retry_delivery('other', record.pk, prepare=prepare))
        prepare.assert_not_called()

        send = Mock(side_effect=AssertionError)
        for changed in ({'stable_id': 'another-id'}, {'recipient': 'another@example.invalid'},
                        {'expires_at': self.expires_at + timedelta(seconds=1)}, {'expired': True}):
            candidate = self.candidate(send, **changed)
            self.assertIsNone(retry_delivery(self.realm, record.pk, prepare=lambda row: candidate))
        with patch('apps.control.notice_delivery.timezone.now', return_value=self.expires_at):
            self.assertIsNone(retry_delivery(self.realm, record.pk, prepare=prepare))
        send.assert_not_called()
        record.refresh_from_db()
        self.assertEqual((record.outcome, record.attempts), (Outcome.FAILED, 1))

    def test_claim_precedes_network_and_timeout_cannot_be_retried(self):
        record = self.reserve()
        finish_delivery(record, 'failed', code='rejected')

        def send():
            record.refresh_from_db()
            self.assertEqual((record.outcome, record.attempts), (Outcome.PENDING, 2))
            nested = Mock()
            self.assertIsNone(retry_delivery(self.realm, record.pk, prepare=nested))
            nested.assert_not_called()
            raise TimeoutError('sensitive-provider-text')

        self.assertEqual(retry_delivery(self.realm, record.pk, prepare=lambda row: self.candidate(send)), Outcome.UNKNOWN)
        record.refresh_from_db()
        self.assertEqual((record.outcome, record.attempts, record.code), (Outcome.UNKNOWN, 2, 'transport'))
        self.assertIsNone(retry_delivery(self.realm, record.pk, prepare=Mock(side_effect=AssertionError)))
        self.assertTrue(AuditEvent.objects.filter(realm=self.realm, data__operation='notice_retry',
                                                  data__status='success').exists())

    def test_priority_fallback_blocks_retry_of_the_primary_channel(self):
        for fallback_outcome in (Outcome.PENDING, Outcome.ACCEPTED, Outcome.DELIVERED, Outcome.UNKNOWN):
            with self.subTest(fallback_outcome=fallback_outcome):
                target = f'{self.stable_id}-{fallback_outcome}'
                primary = self.reserve(stable_id=target, mode='priority')
                self.assertIsNone(self.reserve(stable_id=target, channel='sms', mode='priority'))
                finish_delivery(primary, 'failed', code='rejected')
                fallback = self.reserve(stable_id=target, channel='sms', mode='priority')
                if fallback_outcome != Outcome.PENDING:
                    finish_delivery(fallback, fallback_outcome)
                prepare = Mock(side_effect=AssertionError)
                self.assertIsNone(retry_delivery(self.realm, primary.pk, prepare=prepare))
                prepare.assert_not_called()
                self.assertIsNone(self.reserve(stable_id=target, channel='ding', mode='priority'))

    def test_priority_constraint_also_blocks_a_conflicting_db_claim(self):
        primary = self.reserve(mode='priority')
        finish_delivery(primary, 'failed', code='rejected')
        self.reserve(channel='sms', mode='priority')
        with self.assertRaises(IntegrityError), transaction.atomic():
            NoticeDelivery.objects.filter(pk=primary.pk).update(outcome=Outcome.PENDING)

    def test_scan_can_resume_after_reservation_write_failure(self):
        email = Recipient(self.recipient)
        office = Recipient('synthetic-member', office=OfficeChannel('wework', 'officeId', {'corp_id': 'fixture'}))
        for strategy in ('all', 'priority'):
            stable_id = f'{self.stable_id}-{strategy}'
            recipients = (email, office) if strategy == 'priority' else (email,)
            candidate = ReminderCandidate(stable_id, recipients, self.expires_at, 1, False)
            cache = LocMemCache(f'test-db-reservation-{strategy}', {})
            self.addCleanup(cache.clear)
            counts = Counter()
            channels = {recipient.channel: Counter() for recipient in recipients}
            reserve = NoticeDelivery.objects.get_or_create

            def fail_reservation(**kwargs):
                if strategy == 'all' or kwargs['channel'] == 'wework':
                    raise DatabaseError('synthetic pre-insert error')
                return reserve(**kwargs)

            def send(realm, recipient, candidate):
                return ('failed', 'rejected') if strategy == 'priority' and recipient == email else ('accepted', '')

            with self.subTest(strategy=strategy), ThreadPoolExecutor(max_workers=1) as workers, patch(
                'apps.password_manager.expiry_reminders._send_one', side_effect=send,
            ) as transport:
                with patch.object(NoticeDelivery.objects, 'get_or_create', side_effect=fail_reservation):
                    with self.assertRaises(DatabaseError):
                        _send_candidate(self.realm, {'strategy': strategy}, candidate, recipients, counts, channels,
                                        cache, Mock(), None, workers)
                _send_candidate(self.realm, {'strategy': strategy}, candidate, recipients, counts, channels,
                                cache, Mock(), None, workers)
                _send_candidate(self.realm, {'strategy': strategy}, candidate, recipients, counts, channels,
                                cache, Mock(), None, workers)
                self.assertEqual([call.args[1] for call in transport.call_args_list], list(recipients))

    def test_all_channel_reminders_can_retry_independently(self):
        primary = self.reserve()
        finish_delivery(primary, 'failed', code='rejected')
        finish_delivery(self.reserve(channel='sms'), 'accepted')
        send = Mock(return_value='accepted')
        outcome = retry_delivery(self.realm, primary.pk, prepare=lambda row: self.candidate(send))
        self.assertEqual(outcome, Outcome.ACCEPTED)
        send.assert_called_once_with()

    def test_modes_isolate_reminders_priority_fallback_and_retry(self):
        simulated = self.reserve(channel='sms', mode='priority', delivery_mode=DeliveryMode.SIMULATED)
        self.assertIsNone(self.reserve(channel='sms', delivery_mode=DeliveryMode.SIMULATED))
        self.assertIsNotNone(self.reserve(channel='sms', mode='priority'))
        self.assertIsNone(self.reserve(channel='email', mode='priority'))
        finish_delivery(simulated, 'failed')
        send = Mock(return_value='accepted')
        prepare = Mock(return_value=self.candidate(send))
        self.assertIsNone(retry_delivery(self.realm, simulated.pk, prepare=prepare))
        send.assert_not_called()
        prepare.return_value = self.candidate(send, delivery_mode=DeliveryMode.SIMULATED)
        self.assertEqual(retry_delivery(self.realm, simulated.pk, prepare=prepare), Outcome.ACCEPTED)
        send.assert_called_once_with()

    def test_historical_mode_blocks_possible_duplicate_and_cannot_be_retried(self):
        historical = self.reserve(channel='sms')
        NoticeDelivery.objects.filter(pk=historical.pk).update(delivery_mode=DeliveryMode.UNKNOWN, outcome=Outcome.FAILED)
        self.assertIsNone(self.reserve(channel='sms'))
        self.assertIsNotNone(self.reserve(channel='sms', delivery_mode=DeliveryMode.SIMULATED))
        prepare = Mock(side_effect=AssertionError)
        self.assertIsNone(retry_delivery(self.realm, historical.pk, prepare=prepare))
        prepare.assert_not_called()

    def test_audit_failure_rolls_back_retry_and_prevents_send(self):
        record = self.reserve()
        finish_delivery(record, 'failed', code='rejected')
        send = Mock()
        with patch('apps.control.notice_delivery.get_audit_logger') as audit:
            audit.return_value.log_admin_event.side_effect = AuditPersistenceError
            with self.assertRaises(AuditPersistenceError):
                retry_delivery(self.realm, record.pk, prepare=lambda row: self.candidate(send))
        send.assert_not_called()
        record.refresh_from_db()
        self.assertEqual((record.outcome, record.attempts), (Outcome.FAILED, 1))

    def test_preview_and_purge_keep_recent_future_and_other_realm_records(self):
        old = self.now - timedelta(days=10)
        with patch('apps.control.notice_delivery.timezone.now', return_value=old):
            run = start_run(self.realm)
            expired = self.reserve(run=run, expires_at=old + timedelta(days=1))
            finish_delivery(expired, 'unknown')
            finish_run(run)
            with patch('apps.control.notice_delivery.realm_names', return_value=[self.realm, 'other']):
                other = self.reserve(realm='other', expires_at=old + timedelta(days=1))
        future = self.reserve()
        NoticeDelivery.objects.filter(pk=future.pk).update(updated_at=old)
        recent = self.reserve(channel='wework')

        call_command('purge_notice_delivery', realm=self.realm, days=3, stdout=StringIO())
        self.assertTrue(NoticeDelivery.objects.filter(pk=expired.pk).exists())
        self.assertTrue(NoticeRun.objects.filter(pk=run.pk).exists())
        call_command('purge_notice_delivery', realm=self.realm, days=3, execute=True, stdout=StringIO())
        self.assertEqual(set(NoticeDelivery.objects.values_list('pk', flat=True)), {other.pk, future.pk, recent.pk})
        self.assertFalse(NoticeRun.objects.filter(pk=run.pk).exists())
        self.assertTrue(AuditEvent.objects.filter(realm=self.realm, data__operation='notice_purge',
                                                  data__status='success').exists())

    def test_purge_keeps_records_if_audit_cannot_be_committed(self):
        old = self.now - timedelta(days=10)
        with patch('apps.control.notice_delivery.timezone.now', return_value=old):
            record = self.reserve(expires_at=old + timedelta(days=1))
        with patch('apps.control.management.commands.purge_notice_delivery.get_audit_logger') as audit:
            audit.return_value.log_admin_event.side_effect = AuditPersistenceError
            with self.assertRaises(CommandError):
                call_command('purge_notice_delivery', realm=self.realm, days=3, execute=True)
        self.assertTrue(NoticeDelivery.objects.filter(pk=record.pk).exists())

    def test_retry_command_can_select_only_a_failed_delivery(self):
        record = self.reserve()
        with patch('apps.control.management.commands.retry_notice_delivery.retry_delivery', return_value=Outcome.ACCEPTED):
            output = StringIO()
            call_command('retry_notice_delivery', '--realm', self.realm, '--id', str(record.pk), stdout=output)
        self.assertIn('渠道已受理', output.getvalue())
        with patch('apps.control.management.commands.retry_notice_delivery.retry_delivery', return_value=None):
            with self.assertRaisesMessage(CommandError, '没有符合补发条件'):
                call_command('retry_notice_delivery', '--realm', self.realm, '--id', str(record.pk))


@override_settings(CONTROL_ENABLED=True, PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=True)
class OperationNoticeTest(TestCase):
    def setUp(self):
        directory = Mock()
        directory.resolve_identity.return_value = {'username': 'test-employee', 'stable_id': 'test-directory-id'}
        directory.search_user.return_value = (True, {'mail': 'test@example.invalid'})
        self.enterContext(patch('apps.password_manager.notifications.LDAPFactory.create_adapter',
                                return_value=nullcontext(directory)))

    def test_records_acceptance_rejection_and_timeout_without_enabling_retry(self):
        with patch('apps.password_manager.notifications.send_mail', side_effect=[
            1, SMTPDataError(550, b'private address'), TimeoutError('private response'),
        ]):
            self.assertTrue(notify_operation('test-employee', 'change', stable_id='test-directory-id'))
            self.assertFalse(notify_operation('test-employee', 'reset', stable_id='test-directory-id'))
            self.assertFalse(notify_operation('test-employee', 'unlock', stable_id='test-directory-id'))

        rows = NoticeDelivery.objects.filter(realm=realm_names()[0], kind='operation').order_by('created_at')
        self.assertEqual(list(rows.values_list('outcome', 'code')), [
            (Outcome.ACCEPTED, ''), (Outcome.FAILED, 'rejected'), (Outcome.UNKNOWN, 'ambiguous'),
        ])
        failed = rows.get(outcome=Outcome.FAILED)
        self.assertIsNone(retry_delivery(failed.realm, failed.pk, prepare=Mock(side_effect=AssertionError)))

    def test_record_storage_failure_does_not_block_sending(self):
        with (patch('apps.control.notice_delivery.reserve_delivery', side_effect=DatabaseError('private detail')),
              patch('apps.password_manager.notifications.send_mail', return_value=1) as send,
              self.assertLogs('apps.password_manager.notifications', level='WARNING') as logs):
            self.assertTrue(notify_operation('test-employee', 'change', stable_id='test-directory-id'))
        send.assert_called_once()
        self.assertEqual(NoticeDelivery.objects.count(), 0)
        self.assertNotIn('private detail', '\n'.join(logs.output))
