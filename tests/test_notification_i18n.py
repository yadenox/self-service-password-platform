from datetime import datetime, timezone
from unittest.mock import patch

from django.core import mail
from django.test import SimpleTestCase, override_settings
from django.utils.translation import override as language_override

from apps.control.notice_views import _configuration_summary
from apps.password_manager.contacts import _send_notice
from apps.password_manager.expiry_reminders import read_reminder_candidate
from apps.password_manager.expiry_scheduler import schedule_config
from apps.password_manager.notifications import Recipient, deliver_expiry_reminder, deliver_notification_test, notify_operation
from apps.password_manager.security_notifications import _deliver
from tests.test_notifications import USER_DN, directory_adapter
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.django_runtime import build_runtime_settings
from utils.config.realms import current_realm


class DeploymentLocaleTests(SimpleTestCase):
    def test_optional_environment_settings_validate_before_use(self):
        config = get_config()
        defaults = build_runtime_settings(config, {'APP_ENV': 'dev'})
        self.assertEqual(defaults['SSPP_NOTIFICATION_LANGUAGE'], 'zh-hans')
        self.assertEqual(defaults['TIME_ZONE'], 'Asia/Shanghai')

        runtime = build_runtime_settings(config, {
            'APP_ENV': 'dev',
            'SSPP_NOTIFICATION_LANGUAGE': 'en',
            'SSPP_TIME_ZONE': 'America/New_York',
        })
        self.assertEqual(runtime['SSPP_NOTIFICATION_LANGUAGE'], 'en')
        self.assertEqual(runtime['TIME_ZONE'], 'America/New_York')

        for key, invalid in (
            ('SSPP_NOTIFICATION_LANGUAGE', 'fr'),
            ('SSPP_TIME_ZONE', 'Not/A/Zone'),
            ('SSPP_TIME_ZONE', '/usr/share/zoneinfo/UTC'),
        ):
            with self.subTest(key=key, invalid=invalid), self.assertRaises(ConfigurationError) as error:
                build_runtime_settings(config, {'APP_ENV': 'dev', key: invalid})
            self.assertEqual(error.exception.field, key)

    @override_settings(TIME_ZONE='America/New_York')
    def test_scheduler_zone_is_independent(self):
        config = get_config()
        with patch.dict(config._config, {'notifications': {'expiry': {'schedule': {'timezone': 'Europe/London'}}}}):
            self.assertEqual(schedule_config(config).zone.key, 'Europe/London')


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=True,
    SSPP_NOTIFICATION_LANGUAGE='en',
    TIME_ZONE='America/New_York',
    PUBLIC_ORIGIN='https://password.example.invalid',
)
class NotificationLanguageTests(SimpleTestCase):
    def setUp(self):
        self.adapter = directory_adapter()
        self.enterContext(patch('utils.ldap.factory.LDAPFactory.create_adapter', return_value=self.adapter))

    def test_operation_and_security_notices_use_deployment_language(self):
        with language_override('zh-hans'), patch.dict(
            get_config()._config, {'notifications': {'security': {'enabled': True}}},
        ):
            for operation in ('change', 'reset', 'unlock'):
                self.assertTrue(notify_operation('staff1', operation, stable_id='entry-1'))
            _deliver(current_realm(), 'staff1', 'entry-1', 'passkey_added')

        self.assertEqual([item.subject for item in mail.outbox], [
            'Password changed', 'Password reset', 'Account unlocked', 'Verification method changed',
        ])
        self.assertIn('A passkey was added', mail.outbox[-1].body)
        self.assertTrue(all('contact the IT service desk' in item.body for item in mail.outbox))

    @override_settings(SSPP_NOTIFICATION_LANGUAGE='zh-hans')
    def test_chinese_delivery_ignores_english_ui_language(self):
        with language_override('en'):
            self.assertTrue(notify_operation('staff1', 'reset', stable_id='entry-1'))
        message, = mail.outbox
        self.assertEqual(message.subject, '密码重置通知')
        self.assertEqual(message.body, '您的企业账号密码已重置。\n\n如非本人操作，请联系 IT 服务台。')

    def test_expiry_uses_deployment_time_zone_and_localized_copy(self):
        now = datetime(2026, 6, 20, 2, tzinfo=timezone.utc)
        expiry = datetime(2026, 6, 20, 5, 30, tzinfo=timezone.utc)
        self.adapter.get_account_status.return_value[1]['password_expires_at'] = expiry
        recipient = Recipient('employee@example.invalid')
        with language_override('zh-hans'), patch('django.utils.timezone.now', return_value=now) as clock:
            candidate = read_reminder_candidate(
                'staff1', USER_DN, 'entry-1', (1,), (), True, (), False, read_only=True,
            )
            self.assertEqual(candidate.reminder_day, 1)
            self.assertEqual(deliver_expiry_reminder(recipient, expiry), ('accepted', ''))
            clock.return_value = expiry
            self.assertEqual(deliver_expiry_reminder(recipient, expiry, expired=True), ('accepted', ''))
            self.assertEqual(deliver_notification_test(recipient), 'accepted')

        upcoming, expired, test = mail.outbox
        self.assertEqual(upcoming.subject, 'Password expiry reminder')
        self.assertEqual(expired.subject, 'Password expired')
        self.assertEqual(test.subject, 'Self-Service Password Platform notification test')
        for message in (upcoming, expired):
            self.assertIn('2026-06-20 01:30-04:00', message.body)
        for message in mail.outbox:
            self.assertIn('Open the self-service portal https://password.example.invalid/', message.body)

    def test_configured_copy_and_expiry_placeholder_are_preserved(self):
        expiry = datetime(2026, 6, 20, 5, 30, tzinfo=timezone.utc)
        now = datetime(2026, 6, 20, 2, tzinfo=timezone.utc)
        custom = {'templates': {'expiry': {'subject': '自定义提醒', 'body': '到期时间 {expires_at}'}}}
        with patch.dict(get_config()._config, {'notifications': custom}):
            templates = _configuration_summary(current_realm())['templates']
            self.assertEqual(templates[0]['subject'], 'Password changed')
            self.assertIn({'subject': '自定义提醒', 'body': '到期时间 {expires_at}'}, templates)
            with patch('django.utils.timezone.now', return_value=now):
                self.assertEqual(deliver_expiry_reminder(Recipient('employee@example.invalid'), expiry), ('accepted', ''))
        message, = mail.outbox
        self.assertEqual(message.subject, '自定义提醒')
        self.assertTrue(message.body.startswith('到期时间 2026-06-20 01:30-04:00\n\n'))

    def test_previous_backup_email_is_localized(self):
        with language_override('zh-hans'), patch('apps.password_manager.contacts._audit'):
            _send_notice({}, 'email', 'previous@example.invalid', 'contact_delete')
        message, = mail.outbox
        self.assertEqual(message.to, ['previous@example.invalid'])
        self.assertEqual(message.subject, 'Backup contact method changed')
        self.assertIn('Your backup email address has been removed.', message.body)
