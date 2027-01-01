from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils.html import escape
from django.utils.translation import override

from apps.control.audit_models import AuditEvent
from apps.password_manager.portal import _history_entries
from apps.password_manager.recovery_otp import send_otp
from utils.audit_logger import _identity_digest
from utils.config import get_config


class EmployeeLanguageTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(override('zh-hans'))
        cache.clear()
        self.addCleanup(cache.clear)

    def use_language(self, language):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language

    def test_default_labels_translate_and_configured_names_do_not(self):
        self.use_language('en')
        config = get_config()
        with patch.dict(config.get_dict('auth'), {'directory_login': True}):
            response = self.client.get(reverse('serviceCenter'))
            self.assertContains(response, 'Account Self-Service')
            self.assertEqual(response.context['employee_links']['center']['label'], 'Service center')

            with (
                patch.dict(config._config, {'login': {'labels': {'directory': '员工自定义入口'}}}),
                patch.dict(config.get_dict('app'), {'title': '团队账号服务'}),
            ):
                response = self.client.get(reverse('serviceCenter'))
                self.assertContains(response, '团队账号服务')
                self.assertEqual(response.context['entry_primary']['label'], '员工自定义入口')

    def test_login_rejection_uses_the_current_request_language(self):
        with patch.dict(get_config().get_dict('auth'), {'directory_login': True}):
            for language, message in (
                ('zh-hans', '未能登录，请核对企业账号和密码。'),
                ('en', "We couldn't sign you in. Check your work account and password."),
            ):
                with self.subTest(language=language):
                    self.use_language(language)
                    response = self.client.post(reverse('login'), {'username': 'employee', 'password': ''})
                    self.assertContains(response, escape(message), status_code=401)

    def test_dynamic_password_policy_message_preserves_the_error_code(self):
        data = {'username': 'employee', 'old_password': 'Current!', 'new_password': 'short',
                'confirm_password': 'short'}
        for language, message in (
            ('zh-hans', '密码长度不能少于8个字符'),
            ('en', 'Use at least 8 characters.'),
        ):
            with self.subTest(language=language):
                self.use_language(language)
                response = self.client.post(reverse('api_change_password'), data)
                self.assertEqual(response.json(), {
                    'success': False, 'message': message, 'error_code': 'PASSWORD_VALIDATION_ERROR', 'data': {},
                })

    def test_recovery_lists_multiple_methods_with_localized_labels(self):
        with patch('apps.password_manager.recovery.recovery_groups', return_value=(('email', 'sms'),)):
            for language, methods in (
                ('zh-hans', '邮箱验证码、短信验证码'),
                ('en', 'Email verification code, SMS verification code'),
            ):
                with self.subTest(language=language):
                    self.use_language(language)
                    response = self.client.get(reverse('recover'))
                    self.assertEqual(response.context['groups'], [methods])

    def test_recovery_email_localizes_the_message_without_changing_the_code(self):
        with override('en'):
            self.assertTrue(send_otp('email', 'employee@example.invalid', '104239'))
        self.assertEqual(mail.outbox[-1].subject, 'Account self-service verification code')
        self.assertEqual(mail.outbox[-1].body, 'Your verification code is 104239. Enter it before it expires.')
        self.assertEqual(mail.outbox[-1].to, ['employee@example.invalid'])


class EmployeeHistoryLanguageTests(TestCase):
    def test_display_labels_translate_and_audit_values_are_preserved(self):
        payload = {'operation': 'unlock_account', 'status': 'success'}
        stable_id = 'fixture-directory-object'
        event = AuditEvent.objects.create(
            event_id=uuid4(), realm='default', kind='ldap_operation',
            target_id=_identity_digest('default', 'target', stable_id), data=payload,
        )
        with override('en'):
            entries = _history_entries({'realm': 'default', 'stable_id': stable_id})
            self.assertEqual([(str(entry['action']), str(entry['status'])) for entry in entries], [
                ('Unlock account', 'Succeeded'),
            ])
        event.refresh_from_db()
        self.assertEqual(event.data, payload)
