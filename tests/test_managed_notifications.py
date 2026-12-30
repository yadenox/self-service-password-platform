import json
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import patch

from django.core import mail
from django.test import SimpleTestCase, override_settings

from apps.password_manager.notifications import Recipient, notify_operation, send_expiry_reminder
from tests.test_notifications import directory_adapter
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.managed import describe_managed_fields, merge_overrides, safe_diff, validate_overrides
from utils.config.managed_notifications import (
    notification_fields,
    notification_message,
    validate_managed_notifications,
)
from utils.sms.code_manager import SMSCodeManager


def _config(**data):
    config = ConfigManager()
    config._config = data
    return config


class ManagedNotificationFieldsTests(SimpleTestCase):
    def setUp(self):
        self.fields = {field.path: field for field in notification_fields(_config())}

    def test_transport_fields_editable_without_opening_mock_or_webhooks(self):
        for path in ('notifications.email.host', 'notifications.email.port', 'notifications.email.use_tls', 'notifications.email.use_ssl',
                     'sms.enabled', 'notifications.expiry.schedule.realms', 'notifications.expiry.base_dn',
                     'sms.aliyun.region_id', 'sms.tencent.region', 'sms.huawei.api_url'):
            self.assertFalse(self.fields[path].read_only)
        for path in (
            'notifications.webhooks.subscriptions',
            'notifications.office.wework.recipient_attribute', 'mock.enabled', 'sms.mock.auto_pass',
        ):
            self.assertNotIn(path, self.fields)
        self.assertFalse(self.fields['notifications.email.timeout'].read_only)
        self.assertEqual(
            {value for value, _ in self.fields['sms.provider'].choices}, {'aliyun', 'tencent', 'huawei'},
        )
        for path, value in (
            ('sms.mock.auto_pass', True), ('notifications.webhooks.subscriptions', []),
        ):
            with self.assertRaisesMessage(ConfigurationError, '提交包含未开放编辑的配置项'):
                merge_overrides(_config(), {path: value})

    def test_sms_connection_fields_validate_endpoints_and_regions(self):
        for field, good, bad in (
            ('sms.aliyun.region_id', 'cn-hangzhou', 'region:123'),
            ('sms.tencent.region', 'ap-guangzhou', '../other'),
            ('sms.huawei.api_url', 'https://sms.example.invalid:443', 'http://sms.invalid'),
            ('sms.huawei.api_url', 'https://sms.example.invalid', 'https://name:password@sms.invalid'),
        ):
            self.assertEqual(merge_overrides(_config(), {field: good}).get(field), good)
            with self.assertRaises(ConfigurationError):
                merge_overrides(_config(), {field: bad})

    def test_managed_sms_limits_are_used_by_the_authenticated_sms_flow(self):
        overrides = {
            'sms.code.length': 8, 'sms.code.expire_seconds': 180, 'sms.code.code_type': 'alphanumeric',
            'sms.rate_limiting.same_mobile_interval': 90, 'sms.rate_limiting.same_mobile_daily_limit': 7,
            'sms.rate_limiting.verify_max_attempts': 4,
        }
        effective = merge_overrides(get_config(), overrides)
        with patch.object(get_config(), '_config', effective.to_dict()):
            code_manager = SMSCodeManager()
        self.assertEqual(
            (code_manager.code_length, code_manager.code_expire_seconds, code_manager.code_type,
             code_manager.send_interval, code_manager.daily_limit, code_manager.verify_max_attempts),
            (8, 180, 'alphanumeric', 90, 7, 4),
        )
        for path, value in (
            ('sms.code.length', 1), ('sms.code.expire_seconds', None),
            ('sms.rate_limiting.same_mobile_interval', 0), ('sms.rate_limiting.same_mobile_daily_limit', True),
            ('sms.rate_limiting.verify_max_attempts', 999),
        ):
            with self.assertRaises(ConfigurationError):
                merge_overrides(get_config(), {path: value})

    def test_sms_credentials_use_declared_destinations_excluding_the_field_itself(self):
        from utils.config.sms_provider_contracts import sms_provider_extensions

        for name, extension in sms_provider_extensions().items():
            prefix = f'sms.{name}.'
            for key, _ in getattr(extension, 'secret_labels', ()):
                with self.subTest(name=name, key=key):
                    self.assertEqual(self.fields[prefix + key].credential_targets,
                                     tuple(prefix + t for t in extension.credential_targets if t != key))

    def test_smtp_and_vendor_credentials_only_accept_write_only_replacements(self):
        expected = {
            'notifications.email.host_password', 'sms.aliyun.access_key_id', 'sms.aliyun.access_key_secret',
            'sms.tencent.secret_id', 'sms.tencent.secret_key', 'sms.huawei.app_key', 'sms.huawei.app_secret',
        }
        actual = {path for path, field in self.fields.items() if field.secret}
        self.assertEqual(actual, expected)
        for path in expected:
            with self.subTest(path=path):
                self.assertIsNone(self.fields[path].default)
                self.assertTrue(self.fields[path].validator('demo credential'))
                self.assertFalse(self.fields[path].validator(''))
                self.assertFalse(self.fields[path].validator('demo\r\ncredential'))

    def test_requires_single_from_address_and_known_template_id_shape(self):
        mailbox = self.fields['notifications.email.from_email'].validator
        self.assertTrue(mailbox('portal@example.invalid'))
        for malformed in ('portal@example.invalid\nBcc: outsider@example.invalid', 'x@example.invalid,y@example.invalid'):
            self.assertFalse(mailbox(malformed))
        template = self.fields['sms.aliyun.template_code'].validator
        self.assertTrue(template('SMS_123'))
        self.assertFalse(template('https://external.example.invalid/template'))

    def test_validates_bounded_reminder_days_and_plain_text_templates(self):
        days = self.fields['notifications.expiry.days'].validator
        self.assertTrue(days([7, 3, 0]))
        self.assertFalse(days([366]))
        self.assertFalse(days([True]))
        subject = self.fields['notifications.templates.change.subject'].validator
        self.assertTrue(subject('密码修改通知'))
        self.assertFalse(subject('主题\n抄送'))
        operation = self.fields['notifications.templates.unlock.body'].validator
        self.assertTrue(operation('您的账号已解锁。\n请检查登录状态。'))
        for unsafe in ('{{ request }}', '{stable_id}', '<a href="https://unsafe.invalid">链接</a>', '\0正文'):
            self.assertFalse(operation(unsafe))
        expiry = self.fields['notifications.templates.expiry.body'].validator
        self.assertTrue(expiry('密码将于 {expires_at} 到期。'))
        self.assertFalse(expiry('即将到期。'))
        self.assertFalse(expiry('密码将于 {expires_at} 到期。{expires_at.__class__}'))

    def test_switching_sms_provider_and_replacing_smtp_auth_never_use_network(self):
        incomplete = _config(sms={'provider': 'huawei', 'huawei': {'app_key': 'demo-key'}})
        with patch('socket.create_connection') as connect:
            with self.assertRaisesMessage(ConfigurationError, 'sms.huawei.app_secret'):
                validate_managed_notifications(incomplete, {'sms.provider'})
            with self.assertRaisesMessage(ConfigurationError, 'sms.provider'):
                validate_managed_notifications(_config(sms={'provider': 'mock'}), {'sms.provider'})
            with self.assertRaisesMessage(ConfigurationError, 'notifications.email.host_user'):
                validate_managed_notifications(
                    _config(notifications={'email': {'host_password': 'new-password'}}),
                    {'notifications.email.host_password'},
                )
            valid = _config(
                sms={'provider': 'huawei', 'huawei': {
                    'app_key': 'demo-key', 'app_secret': 'demo-credential', 'sender': 'demo-sender', 'template_id': 'SMS_123',
                }}, notifications={'email': {'host_user': 'portal', 'host_password': 'new-password'}},
            )
            validate_managed_notifications(valid, {'sms.provider', 'notifications.email.host_password'})
        connect.assert_not_called()

    def test_full_validation_and_public_descriptions_keep_transport_and_secrets_separate(self):
        baseline = _config(**deepcopy(get_config().to_dict()))
        baseline._config['notifications']['email'].update(
            host='preset-smtp.example.invalid', port=465, use_ssl=True, use_tls=False,
        )
        changes = {
            'notifications.email.host_user': 'portal', 'notifications.email.host_password': 'secret-mail-credential',
            'sms.provider': 'aliyun', 'sms.aliyun.access_key_id': 'secret-vendor-id',
            'sms.aliyun.access_key_secret': 'secret-vendor-credential',
            'sms.aliyun.sign_name': '目录密码服务', 'sms.aliyun.template_code': 'SMS_123',
        }
        with patch('socket.create_connection') as connect:
            _, runtime = validate_overrides(baseline, changes, {'APP_ENV': 'dev'})
            public = {row['path']: row for row in describe_managed_fields(baseline, changes)}
            diff = safe_diff(baseline, {}, changes)
        connect.assert_not_called()

        self.assertEqual((runtime['EMAIL_HOST'], runtime['EMAIL_PORT'], runtime['EMAIL_USE_SSL']),
                         ('preset-smtp.example.invalid', 465, True))
        self.assertEqual(runtime['EMAIL_HOST_PASSWORD'], changes['notifications.email.host_password'])
        self.assertEqual(public['notifications.email.host']['value'], 'preset-smtp.example.invalid')
        self.assertIsNone(public['notifications.email.host_password']['value'])
        self.assertTrue(public['notifications.email.host_password']['configured'])
        serialized = json.dumps([public, diff], ensure_ascii=False)
        for secret in ('secret-mail-credential', 'secret-vendor-id', 'secret-vendor-credential'):
            self.assertNotIn(secret, serialized)


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=True,
    TIME_ZONE='Asia/Shanghai',
)
class ManagedNotificationTemplateTests(SimpleTestCase):
    def test_invalid_configuration_uses_the_safe_static_text(self):
        config = _config(notifications={'templates': {
            'expiry': {'subject': 'Unsafe header\r\nBcc: account@invalid', 'body': '{expires_at.__class__}'},
        }})
        self.assertEqual(
            notification_message('expiry', '默认主题', '默认正文', expires_at='2026-02-01', config=config),
            ('默认主题', '默认正文'),
        )

    def test_operation_and_expiry_delivery_use_configured_text_without_an_external_transport(self):
        overrides = {'templates': {
            'change': {'subject': '密码修改确认', 'body': '目录口令已更新。'},
            'expiry': {'subject': '到期提醒', 'body': '您的口令将在 {expires_at} 到期。'},
        }}
        with patch.dict(get_config()._config, {'notifications': overrides}):
            with patch('apps.password_manager.notifications.LDAPFactory.create_adapter', return_value=directory_adapter()):
                self.assertTrue(notify_operation('staff1', 'change', stable_id='entry-1'))
            expires = datetime(2026, 2, 1, 1, 30, tzinfo=timezone.utc)
            self.assertTrue(send_expiry_reminder(Recipient('employee@example.invalid'), expires))

        operation, expiry = mail.outbox
        self.assertEqual(operation.subject, '密码修改确认')
        self.assertIn('目录口令已更新。', operation.body)
        self.assertIn('请联系 IT 服务台。', operation.body)
        self.assertEqual(expiry.subject, '到期提醒')
        self.assertEqual(expiry.body, '您的口令将在 2026-02-01 09:30+08:00 到期。')
