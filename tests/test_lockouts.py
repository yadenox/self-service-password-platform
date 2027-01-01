import json
from datetime import timedelta, timezone as utc_timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.control.lockout_ingest import LockoutInputError, parse_lockout_records
from apps.control.lockout_models import LockoutEvent
from apps.control.permissions import bootstrap_roles, grant_role
from utils.config import get_config


ACCOUNT = 'private-test-employee'
SOURCE = 'private-test-workstation'
RECORDING_SERVER = 'dc-secret.example.invalid'


def ad_event(*, record_id=1, date=None, source=SOURCE, server=RECORDING_SERVER):
    return {
        'EventID': 4740,
        'Provider': 'Microsoft-Windows-Security-Auditing',
        'Channel': 'Security',
        'Computer': server,
        'TimeCreated': date or timezone.now().isoformat(),
        'EventRecordID': record_id,
        'EventData': {
            'TargetUserName': ACCOUNT,
            'TargetSid': 'S-1-5-21-111-222-333-1042',
            'TargetDomainName': source,
            'SubjectUserName': 'unrelated-system-user',
        },
    }


def parse_json(records, realm='default', kind='ad'):
    return [record.event for record in parse_lockout_records(json.dumps(records).encode(), realm, kind)]


class LockoutParserTests(SimpleTestCase):
    def test_standard_4740_xml_and_json_produce_same_event(self):
        date = '2026-12-26T04:21:47.123456700Z'
        xml = f'''<Events><Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">
  <System>
    <Provider Name="Microsoft-Windows-Security-Auditing" />
    <EventID>4740</EventID><Version>0</Version>
    <TimeCreated SystemTime="{date}" />
    <EventRecordID>1</EventRecordID><Channel>Security</Channel><Computer>{RECORDING_SERVER}</Computer>
  </System>
  <EventData>
    <Data Name="TargetUserName">{ACCOUNT}</Data>
    <Data Name="TargetSid">S-1-5-21-111-222-333-1042</Data>
    <Data Name="TargetDomainName">{SOURCE}</Data>
  </EventData>
</Event></Events>'''
        [record] = parse_lockout_records(xml.encode('utf-16'), 'default', 'ad')
        from_xml = record.event
        [from_json] = parse_json(ad_event(date=date))
        self.assertEqual(from_xml.__dict__.keys(), from_json.__dict__.keys())
        for field in ('occurred_at', 'fingerprint', 'account_key', 'source_key'):
            self.assertEqual(getattr(from_xml, field), getattr(from_json, field))
        self.assertEqual(from_xml.occurred_at.utcoffset(), utc_timezone.utc.utcoffset(None))
        self.assertNotIn(RECORDING_SERVER, str(from_xml.__dict__))
        self.assertNotIn(ACCOUNT, str(from_xml.__dict__))
        self.assertNotIn(SOURCE, str(from_xml.__dict__))

    def test_only_recorded_caller_is_used(self):
        missing = ad_event(source='-')
        duplicate = ad_event(date=missing['TimeCreated'], source='-')
        second_server = {**duplicate, 'Computer': 'dc-other.example.invalid'}
        [first, same, distinct] = parse_json([missing, duplicate, second_server])
        self.assertEqual(first.source_key, '')
        self.assertEqual(first.fingerprint, same.fingerprint)
        self.assertNotEqual(first.fingerprint, distinct.fingerprint)
        self.assertEqual(first.account_key, distinct.account_key)
        self.assertNotEqual(first.account_key, parse_json(missing, realm='other')[0].account_key)

    def test_rejects_other_events_ambiguous_fields_and_naive_timestamps(self):
        records = (
            {'record': {**ad_event(), 'EventID': 4625}},
            {'record': {**ad_event(), 'TimeCreated': '2026-12-26T04:21:47'}},
            {'record': {**ad_event(), 'Channel': 'Other'}},
        )
        for failure in records:
            with self.subTest(failure=failure), self.assertRaises(LockoutInputError):
                parse_json(failure['record'])
        with self.assertRaises(LockoutInputError):
            parse_lockout_records(b'{"EventID":4740,"EventID":4740}', 'default', 'ad')
        with self.assertRaisesMessage(LockoutInputError, 'DTD'):
            parse_lockout_records('<!DOCTYPE Events [<!ENTITY e "x">]><Events/>'.encode('utf-16'), 'default', 'ad')

    def test_openldap_requires_explicit_lockout_event(self):
        event = {
            'schema': 'sspp.openldap.lockout.v1', 'event': 'account_locked', 'record_id': 'locker:1',
            'server': RECORDING_SERVER, 'timestamp': timezone.now().isoformat(), 'account': ACCOUNT,
        }
        [parsed] = parse_json(event, kind='openldap')
        self.assertEqual(parsed.kind, LockoutEvent.Kind.OPENLDAP)
        self.assertEqual(parsed.source_key, '')
        with self.assertRaises(LockoutInputError):
            parse_json({**event, 'event': 'bind_failed', 'locked': True}, kind='openldap')


@override_settings(CONTROL_ENABLED=True)
class LockoutCommandAndConsoleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.input = Path(directory.name) / 'private-label.json'
        scope = {'realms': {'staff': {'ldap': {'type': 'ad'}}, 'other': {'ldap': {'type': 'ad'}}}}
        patcher = patch.dict(get_config()._config, scope)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.url = reverse('console_lockouts')

    def import_file(self, *events, realm='staff'):
        self.input.write_text(json.dumps(events), encoding='utf-8')
        output = StringIO()
        call_command('import_lockouts', str(self.input), '--realm', realm, stdout=output)
        return output.getvalue()

    def login_console(self, role, realm='staff'):
        bootstrap_roles()
        username = 'fixture-' + role
        password = 'offline-test-password'
        user = get_user_model().objects.create_user(username=username, password=password)
        grant_role(user, role, realm)
        result = self.client.post(reverse('console_login'), {'username': username, 'password': password})
        self.assertRedirects(result, reverse('console_home'), fetch_redirect_response=False)

    def test_import_deduplicates_skips_expired_and_audits_counts(self):
        present = ad_event()
        expired = ad_event(record_id=2, date=(timezone.now() - timedelta(days=31)).isoformat())
        with patch('apps.control.lockout_admin.get_audit_logger') as logger:
            output = self.import_file(present, present, expired)
            logger.return_value.log_admin_event.assert_called_once_with(
                'lockout_import', 'success', realm='staff', count=1, local_only=False,
            )
        self.assertIn('已导入 1 条，重复 1 条，已超出保留期 1 条', output)
        self.assertNotIn(str(self.input), output)
        self.assertEqual(LockoutEvent.objects.count(), 1)
        self.import_file(present, realm='other')
        self.assertEqual(LockoutEvent.objects.count(), 2)

    def test_invalid_input_writes_no_part_of_a_file(self):
        good = ad_event()
        bad = {**good, 'EventRecordID': 'private-invalid-record'}
        with self.assertRaises(CommandError) as caught:
            self.import_file(good, bad)
        self.assertNotIn(bad['EventRecordID'], str(caught.exception))
        self.assertEqual(LockoutEvent.objects.count(), 0)

    def test_purge_dry_run_and_apply_are_limited_to_requested_realm(self):
        old = ad_event(record_id=2, date=(timezone.now() - timedelta(days=31)).isoformat())
        LockoutEvent.objects.bulk_create(parse_json(old, realm='staff') + parse_json(old, realm='other'))
        call_command('purge_lockouts', '--realm', 'staff', stdout=StringIO())
        self.assertEqual(LockoutEvent.objects.count(), 2)
        call_command('purge_lockouts', '--realm', 'staff', '--apply', stdout=StringIO())
        self.assertEqual(list(LockoutEvent.objects.values_list('realm', flat=True)), ['other'])

    def test_lookup_reads_local_file_only_and_requires_opt_in_for_raw_source(self):
        event = ad_event(record_id=173, source='Fixture-Workstation')
        self.input.write_text(json.dumps([event]), encoding='utf-8')
        [parsed] = parse_json(event, realm='staff')
        args = ('lookup_lockout', str(self.input), '--realm', 'staff', '--account', parsed.account_key[:16])
        output = StringIO()
        with self.assertNumQueries(0):
            call_command(*args, stdout=output)
        row = json.loads(output.getvalue())
        self.assertEqual(row['file_index'], 1)
        self.assertEqual(row['source'], parsed.source_key[:16])
        self.assertNotIn('caller', row)
        self.assertNotIn('record_id', row)

        output = StringIO()
        with self.assertLogs('audit') as log, self.assertNumQueries(0):
            call_command(*args, '--show-raw', stdout=output)
        row = json.loads(output.getvalue())
        self.assertEqual(row['record_id'], 173)
        self.assertEqual(row['caller'], 'Fixture-Workstation')
        self.assertNotIn('Fixture-Workstation', '\n'.join(log.output))
        self.assertNotIn(str(self.input), '\n'.join(log.output))

    def test_raw_lookup_rejects_control_characters_before_any_output(self):
        event = ad_event(source='prefix\x1b[2Jsuffix')
        self.input.write_text(json.dumps([event]), encoding='utf-8')
        output = StringIO()
        with self.assertRaises(CommandError) as caught:
            call_command(
                'lookup_lockout', str(self.input), '--realm', 'staff', '--source', '1' * 16,
                '--show-raw', stdout=output,
            )
        self.assertEqual(output.getvalue(), '')
        self.assertNotIn('prefix', str(caught.exception))

    def test_console_analyst_reads_only_masked_events_for_their_realm(self):
        self.login_console('analyst')
        self.import_file(ad_event(record_id=1), ad_event(record_id=2, source=''))
        self.import_file(ad_event(record_id=3), realm='other')
        result = self.client.get(self.url, {'realm': 'other'})
        self.assertContains(result, '2 条事件，1 条缺少来源')
        self.assertContains(result, '重复锁定')
        self.assertContains(result, '来源缺失')
        self.assertNotContains(result, ACCOUNT)
        self.assertNotContains(result, SOURCE)
        self.assertNotContains(result, RECORDING_SERVER)
        self.assertIn('no-store', result['Cache-Control'])
        self.assertEqual([event.realm for event in result.context['page']], ['staff', 'staff'])
        self.assertEqual(list(result.context['repeated'])[0]['total'], 2)
        self.assertEqual(self.client.post(self.url).status_code, 405)
        known = LockoutEvent.objects.exclude(source_key='').get(realm='staff')
        result = self.client.get(self.url, {'source': known.source_key[:16], 'availability': 'recorded'})
        self.assertContains(result, '1 条事件，0 条缺少来源')
        self.assertEqual(list(result.context['page']), [known])
        result = self.client.get(self.url, {'source': 'invalid'})
        self.assertContains(result, '0 条事件，0 条缺少来源')
        self.assertEqual(list(result.context['page']), [])

    def test_summary_pages_keep_other_tables_and_safe_filters_independent(self):
        self.login_console('analyst')
        now = timezone.now()
        source = 'f' * 64
        LockoutEvent.objects.bulk_create([
            LockoutEvent(realm='staff', kind='ad', occurred_at=now - timedelta(days=index),
                         fingerprint=f'{index + 1:064x}', account_key=f'{index % 22:064x}', source_key=source)
            for index in range(44)
        ])
        response = self.client.get(self.url, {
            'days': 90, 'availability': 'recorded', 'source': source[:16], 'page': 2,
            'per_page': 25, 'repeated_page': 2, 'password': 'query-credential',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page'].number, 2)
        self.assertEqual(response.context['dates'].number, 1)
        self.assertEqual(response.context['repeated'].number, 2)
        self.assertEqual(response.context['repeated'].paginator.count, 20)
        self.assertEqual(response.context['dates'].paginator.count, 44)
        self.assertNotContains(response, 'query-credential')
        next_dates = response.context['dates'].next_url
        second = self.client.get(self.url + next_dates)
        self.assertEqual(second.context['page'].number, 2)
        self.assertEqual(second.context['page'].paginator.per_page, 25)
        self.assertEqual(second.context['dates'].number, 2)
        self.assertEqual(second.context['repeated'].number, 2)
        self.assertEqual(second.context['filters'], {'days': 90, 'availability': 'recorded', 'source': source[:16]})

    def test_table_searches_are_independent_and_use_only_displayed_fields(self):
        self.login_console('analyst')
        now = timezone.now()
        account = 'a' * 16 + 'c' * 48
        other_account = 'b' * 16 + 'd' * 48
        fingerprint = 'e' * 64
        with timezone.override('UTC'):
            first = LockoutEvent.objects.create(realm='staff', kind='ad', occurred_at=now,
                                                fingerprint=fingerprint, account_key=account)
            second = LockoutEvent.objects.create(realm='staff', kind='ad', occurred_at=now - timedelta(days=1),
                                                 fingerprint='1' * 64, account_key=account)
            LockoutEvent.objects.create(realm='staff', kind='openldap', occurred_at=now,
                                        fingerprint='2' * 64, account_key=other_account)
            LockoutEvent.objects.create(realm='other', kind='ad', occurred_at=now,
                                        fingerprint=fingerprint, account_key=account)
            response = self.client.get(self.url, {
                'events_q': 'Active Directory', 'events_kind': 'ad', 'dates_q': now.date().isoformat(),
                'repeated_q': account[:16], 'dates_per_page': 25,
            })
            self.assertEqual(list(response.context['page']), [first, second])
            self.assertEqual(list(response.context['dates']), [{'day': now.date(), 'total': 2}])
            self.assertEqual(list(response.context['repeated']), [{'account_key': account, 'total': 2}])
            self.assertIn('dates_q=', response.context['page'].table_clear_url)
            self.assertIn('repeated_q=', response.context['page'].table_clear_url)
            self.assertNotIn('events_q=', response.context['page'].table_clear_url)
            for term in (fingerprint[:16], account[16:32]):
                self.assertEqual(list(self.client.get(self.url, {'events_q': term}).context['page']), [])

    def test_console_non_analyst_and_disabled_console_cannot_read_events(self):
        self.assertRedirects(self.client.get(self.url), reverse('console_login'), fetch_redirect_response=False)
        self.login_console('auditor')
        self.assertEqual(self.client.get(self.url).status_code, 403)
        with self.settings(CONTROL_ENABLED=False):
            self.assertEqual(self.client.get(self.url).status_code, 404)
            with self.assertRaises(CommandError):
                self.import_file(ad_event())
