from unittest.mock import patch

from django.db import transaction
from django.test import TestCase, override_settings

from apps.password_manager import notifications, security_notifications
from apps.password_manager.office_notifications import OfficeChannel
from utils.config import get_config
from utils.config.realms import current_realm


@override_settings(PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=True)
class SecurityNotificationTests(TestCase):
    def setUp(self):
        self.security = {'enabled': True}
        self.enterContext(patch.dict(get_config()._config, {'notifications': {'security': self.security}}))
        self.grant = {
            'realm': current_realm(), 'username': 'demo-user', 'stable_id': 'demo-directory-id',
            'code': 'not-for-notification', 'address': 'personal@example.invalid',
        }
        self.factory = self.enterContext(patch.object(security_notifications.LDAPFactory, 'create_adapter'))
        self.adapter = self.factory.return_value.__enter__.return_value
        self.adapter.resolve_identity.return_value = {'username': 'CanonicalUser', 'stable_id': 'demo-directory-id'}
        self.adapter.search_user.return_value = (True, {
            'mail': 'employee@example.invalid', 'extensionAttribute7': 'demo-work-account',
        })
        self.channel = OfficeChannel('wework', 'extensionAttribute7', {})
        self.office = self.enterContext(patch.object(security_notifications, 'office_channels', return_value=[self.channel]))
        self.mail = self.enterContext(patch.object(notifications, 'send_mail', return_value=1))
        self.im = self.enterContext(patch.object(self.channel, 'send', return_value=True))

    def test_delivery_runs_after_commit_and_only_uses_directory_recipients(self):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with transaction.atomic():
                security_notifications.notify_security_change(self.grant, 'contact_update')
                self.factory.assert_not_called()
        self.assertEqual(len(callbacks), 1)
        self.office.assert_called_once_with('operation')
        self.adapter.resolve_identity.assert_called_once_with('demo-user')
        self.adapter.search_user.assert_called_once_with('CanonicalUser', attributes=['mail', 'extensionAttribute7'])
        self.mail.assert_called_once()
        subject, body, _, addresses = self.mail.call_args.args
        self.assertEqual(addresses, ['employee@example.invalid'])
        self.im.assert_called_once_with('demo-work-account', f'{subject}\n\n{body}', notice='security')
        self.assertIn('已更新备用联系方式', body)
        for value in self.grant.values():
            self.assertNotIn(value, f'{subject} {body}')

    def test_default_off_and_rolled_back_mutations_send_nothing(self):
        self.security.clear()
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            security_notifications.notify_security_change(self.grant, 'passkey_added')
        self.assertEqual(callbacks, [])
        self.security['enabled'] = True
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with transaction.atomic():
                security_notifications.notify_security_change(self.grant, 'passkey_added')
                transaction.set_rollback(True)
        self.assertEqual(callbacks, [])
        self.factory.assert_not_called()
        self.mail.assert_not_called()
        self.im.assert_not_called()

    def test_replacement_directory_identity_never_receives_notice(self):
        self.adapter.resolve_identity.return_value['stable_id'] = 'replacement-id'
        with self.captureOnCommitCallbacks(execute=True):
            security_notifications.notify_security_change(self.grant, 'passkey_removed')
        self.adapter.search_user.assert_not_called()
        self.mail.assert_not_called()
        self.im.assert_not_called()

    @override_settings(PASSWORD_OPERATION_NOTIFICATIONS_ENABLED=False)
    def test_without_an_enabled_channel_does_not_query_the_directory(self):
        self.office.return_value = []
        with self.captureOnCommitCallbacks(execute=True):
            security_notifications.notify_security_change(self.grant, 'contact_bind')
        self.factory.assert_not_called()
        self.mail.assert_not_called()
        self.im.assert_not_called()

    def test_transport_failure_keeps_other_channel_and_does_not_log_details(self):
        self.mail.side_effect = OSError('sensitive mailbox and transport credentials')
        with self.assertLogs(notifications.logger, level='WARNING') as records:
            with self.captureOnCommitCallbacks(execute=True):
                security_notifications.notify_security_change(self.grant, 'authenticator_bound')
        self.im.assert_called_once()
        self.assertNotIn('transport credentials', '\n'.join(records.output))

    def test_scheduling_error_is_best_effort(self):
        with patch.object(security_notifications.transaction, 'on_commit', side_effect=RuntimeError('unavailable')):
            with self.assertLogs(security_notifications.logger, level='WARNING'):
                security_notifications.notify_security_change(self.grant, 'recovery_codes_generated')
        self.factory.assert_not_called()
