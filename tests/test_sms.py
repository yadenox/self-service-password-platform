import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase
from django.utils.crypto import constant_time_compare

from apps.password_manager import views
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.ldap.factory import LDAPFactory
from utils.sms import SMSCodeManager, SMSFactory
from utils.sms.providers.huawei_provider import HuaweiSMSProvider
from utils.sms.providers.mock_provider import MockSMSProvider


class SMSVerificationTests(SimpleTestCase):
    username = 'offline-employee'
    mobile = '13800138000'
    stable_id = 'employee-directory-object'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.factory = RequestFactory()
        self.sms_config = get_config().get('sms')
        self.enterContext(patch.dict(self.sms_config, {'enabled': True}))
        self.enterContext(patch.dict(self.sms_config['mobile_mapping'], {
            'sources': [{'type': 'oauth', 'field': 'contact.mobile'}],
        }))
        provider = self.enterContext(patch.object(SMSFactory, 'get_current_provider')).return_value
        self.deliver = provider.send_verification_code
        self.deliver.return_value = (True, 'offline-provider-response')
        self.browser = self.authorize()

    def authorize(self, user=None, stable_id=None, mobile=None, session=None):
        request = self.factory.get('/')
        request.session = session if session is not None else SessionStore()
        SessionManager.bind_oauth_identity(
            request,
            user or self.username,
            stable_id or self.stable_id,
            'offline-employee-oauth-id',
            {'contact': {'mobile': mobile or self.mobile}},
        )
        request.session.save()
        return request.session

    def call(self, view, session, data):
        request = self.factory.post('/', data)
        request.session = session
        return json.loads(view(request).content)

    def grant(self, session=None):
        session = self.browser if session is None else session
        request = self.factory.get('/')
        request.session = session
        return {'username': self.username, 'code': SessionManager.get_authorization(request)['code']}

    def send(self):
        result = self.call(views.send_sms_code, self.browser, self.grant())
        self.assertTrue(result['success'], result)
        return self.deliver.call_args.kwargs['code']

    def verify(self, otp, session=None, data=None):
        session = self.browser if session is None else session
        data = self.grant(session) if data is None else data
        return self.call(views.verify_sms_code, session, {**data, 'sms_code': otp})

    def expire_cooldown(self):
        manager = SMSCodeManager()
        phone_key = 'sms:phone:' + manager._digest('phone', self.mobile)
        cache.delete(f'{phone_key}:cooldown')

    def test_disabled_sms_rejects_send_and_verify(self):
        self.sms_config['enabled'] = False
        send = self.call(views.send_sms_code, self.browser, self.grant())
        verify = self.verify('123456')
        self.assertEqual(send['error_code'], 'SMS_DISABLED')
        self.assertEqual(verify['error_code'], 'SMS_DISABLED')
        self.deliver.assert_not_called()

    def test_requests_require_own_unexpired_oauth_grant(self):
        grant = self.grant()
        requests = (
            (SessionStore(), grant),
            (self.browser, {'username': self.username}),
            (self.browser, {**grant, 'username': 'another-employee'}),
            (self.browser, {**grant, 'code': 'other-authorization'}),
        )
        for session, data in requests:
            with self.subTest(data=data):
                send = self.call(views.send_sms_code, session, data)
                verify = self.verify('123456', session, data)
                self.assertEqual(send['error_code'], 'AUTH_EXPIRED')
                self.assertEqual(verify['error_code'], 'AUTH_EXPIRED')
        self.browser[SessionManager.OAUTH_AUTH_SESSION_KEY]['expires_at'] = time.time() - 1
        expired = self.call(views.send_sms_code, self.browser, grant)
        self.assertEqual(expired['error_code'], 'AUTH_EXPIRED')
        self.deliver.assert_not_called()

    def test_phone_from_oauth_normalizes_and_ignores_posted_phone(self):
        self.browser = self.authorize(mobile='+86 138-0013-8000')
        grant = {**self.grant(), 'mobile': '13900139000'}
        result = self.call(views.send_sms_code, self.browser, grant)
        self.assertTrue(result['success'], result)
        self.assertEqual(result['data']['mobile'], '138****8000')
        self.assertEqual(self.deliver.call_args.kwargs['mobile'], self.mobile)
        otp = self.deliver.call_args.kwargs['code']
        self.assertTrue(self.verify(otp, data=grant)['success'])
        self.assertFalse(self.verify(otp, data=grant)['success'])

    def test_mismatched_directory_identity_blocks_sms_and_oauth_fallback(self):
        self.sms_config['mobile_mapping']['sources'].insert(0, {'type': 'ldap', 'field': 'mobile'})
        adapter = MagicMock()
        adapter.__enter__.return_value = adapter
        adapter.resolve_identity.return_value = {'username': self.username, 'stable_id': 'other-object'}
        with patch.object(LDAPFactory, 'create_adapter', return_value=adapter):
            result = self.call(views.send_sms_code, self.browser, self.grant())
        self.assertEqual(result['error_code'], 'SMS_BINDING_FAILED')
        adapter.search_user.assert_not_called()
        adapter.__exit__.assert_called_once()
        self.deliver.assert_not_called()

    def test_resend_and_new_authorization_do_not_accept_previous_code(self):
        with patch.object(SMSCodeManager, 'generate_code', side_effect=['124633', '843762']):
            first_code = self.send()
            self.expire_cooldown()
            latest_code = self.send()
        self.assertFalse(self.verify(first_code)['success'])

        old_grant = self.grant()
        self.browser = self.authorize(session=self.browser)
        self.assertEqual(self.verify(latest_code, data=old_grant)['error_code'], 'AUTH_EXPIRED')
        self.assertEqual(self.verify(latest_code)['error_code'], 'SMS_CODE_NOT_FOUND')

    def test_expiration_and_failed_attempt_cap(self):
        self.enterContext(patch.dict(self.sms_config['rate_limiting'], {'verify_max_attempts': 2}))
        self.enterContext(patch.dict(self.sms_config['code'], {'expire_seconds': 15}))
        otp = self.send()
        invalid = '0' * len(otp) if otp[0] != '0' else '1' * len(otp)
        self.assertEqual(self.verify(invalid)['error_code'], 'SMS_CODE_INVALID')
        self.assertEqual(self.verify(invalid)['error_code'], 'SMS_CODE_INVALID')
        self.assertEqual(self.verify(otp)['error_code'], 'SMS_TOO_MANY_ATTEMPTS')

        self.expire_cooldown()
        otp = self.send()
        future = time.time() + 16
        with patch('utils.sms.code_manager.time', SimpleNamespace(time=lambda: future)):
            self.assertEqual(self.verify(otp)['error_code'], 'SMS_CODE_NOT_FOUND')

    def test_concurrent_verification_consumes_code_once(self):
        otp = self.send()
        barrier = Barrier(2, timeout=5)
        session_key = self.browser.session_key

        def compare(actual, expected):
            barrier.wait()
            return constant_time_compare(actual, expected)

        def verify():
            return self.verify(otp, SessionStore(session_key))

        with patch('utils.sms.code_manager.constant_time_compare', side_effect=compare):
            with ThreadPoolExecutor(max_workers=2) as workers:
                results = list(workers.map(lambda _: verify(), range(2)))
        self.assertEqual(sum(result['success'] for result in results), 1, results)

    def test_failed_dispatch_counts_against_rate_limit(self):
        self.enterContext(patch.dict(self.sms_config['rate_limiting'], {'same_mobile_daily_limit': 1}))
        self.deliver.return_value = (False, 'untrusted provider detail')
        grant = self.grant()
        failed = self.call(views.send_sms_code, self.browser, grant)
        self.assertEqual(failed['error_code'], 'SMS_SEND_FAILED')
        self.assertNotIn('untrusted provider detail', str(failed))
        otp = self.deliver.call_args.kwargs['code']
        self.assertFalse(self.verify(otp)['success'])

        limited = self.call(views.send_sms_code, self.browser, grant)
        self.assertEqual(limited['error_code'], 'SMS_RATE_LIMITED')
        self.assertGreater(limited['data']['wait_seconds'], 0)
        self.expire_cooldown()
        daily_limit = self.call(views.send_sms_code, self.browser, grant)
        self.assertEqual(daily_limit['error_code'], 'SMS_DAILY_LIMIT')
        self.deliver.assert_called_once()

    def test_concurrent_send_reserves_one_dispatch(self):
        barrier = Barrier(2, timeout=5)
        session_key = self.browser.session_key
        reserve_send = SMSCodeManager.reserve_send
        grant = self.grant()

        def synchronized_reservation(manager, mobile):
            barrier.wait()
            return reserve_send(manager, mobile)

        def send(_):
            return self.call(views.send_sms_code, SessionStore(session_key), grant)

        with patch.object(SMSCodeManager, 'reserve_send', synchronized_reservation):
            with ThreadPoolExecutor(max_workers=2) as workers:
                results = list(workers.map(send, range(2)))
        self.assertEqual(sum(result['success'] for result in results), 1, results)
        self.assertIn('SMS_RATE_LIMITED', [result.get('error_code') for result in results])
        self.deliver.assert_called_once()

    def test_huawei_sms_uses_form_encoded_request(self):
        huawei = get_config().get('sms.huawei')
        with (
            patch.dict(huawei, app_key='fixture-key', app_secret='fixture-secret',
                       sender='fixture-sender', template_id='fixture-template'),
            patch('utils.sms.providers.huawei_provider.requests.post') as post,
        ):
            post.return_value.status_code = 200
            post.return_value.json.return_value = {'code': '000000', 'result': [{'status': '000000'}]}
            sent, _ = HuaweiSMSProvider().send_verification_code(self.mobile, 'K8Q3X2')

        self.assertTrue(sent)
        request = post.call_args.kwargs
        self.assertEqual(request['headers']['Content-Type'], 'application/x-www-form-urlencoded')
        self.assertEqual(request['data']['to'], f'+86{self.mobile}')
        self.assertEqual(json.loads(request['data']['templateParas']), ['K8Q3X2'])
        self.assertIsNot(request.get('verify'), False)
        post.return_value.raise_for_status.assert_called_once()

    def test_mock_logs_neither_phone_nor_verification_code(self):
        with self.assertLogs('utils.sms', 'DEBUG') as logs:
            sent, _ = MockSMSProvider().send_verification_code(self.mobile, 'K8Q3X2')
        self.assertTrue(sent)
        output = '\n'.join(logs.output)
        self.assertNotIn(self.mobile, output)
        self.assertNotIn('K8Q3X2', output)
