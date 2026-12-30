import base64
import builtins
import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase
from requests import Response
from requests.exceptions import ReadTimeout

from utils.config import get_config
from utils.sms import SMSFactory
from utils.sms.errors import SMSException, SMSErrorCode


class SMSProviderContractTests(SimpleTestCase):
    mobile = '13800138000'
    code = '006842'
    reply_text = 'fixture response contains sensitive values'
    huawei_secret = 'synthetic-huawei-app-secret'

    def setUp(self):
        sms_config = get_config().get_dict('sms')
        self.enterContext(patch.dict(sms_config, {
            'aliyun': {
                'access_key_id': 'synthetic-aliyun-key',
                'access_key_secret': 'synthetic-aliyun-secret',
                'sign_name': 'Fixture',
                'template_code': 'SMS_FIXTURE_DEFAULT',
                'region_id': 'cn-hangzhou',
            },
            'tencent': {
                'secret_id': 'synthetic-tencent-id',
                'secret_key': 'synthetic-tencent-key',
                'sdk_app_id': 1400000000,
                'template_id': 123456,
                'sign_name': 'Fixture',
                'region': 'ap-guangzhou',
            },
            'huawei': {
                'app_key': 'synthetic-huawei-app-key',
                'app_secret': self.huawei_secret,
                'sender': '106900000000000',
                'template_id': 'fixture-default-template',
                'signature': 'Fixture',
                'api_url': 'https://huawei-sms.invalid:443/',
            },
        }))
        self.vendor_config = sms_config
        sdk_logger = logging.getLogger('tencentcloud_sdk_common')
        self.addCleanup(sdk_logger.setLevel, sdk_logger.level)
        self.enterContext(patch.dict(os.environ, DEBUG=''))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected TCP connection')))
        self.send = self.enterContext(patch(
            'requests.sessions.Session.send', side_effect=AssertionError('Unconfigured SMS transport mock'),
        ))

    def reply(self, body, status=200, headers=None):
        response = Response()
        response.status_code = status
        response._content = json.dumps(body).encode()
        response._content_consumed = True
        if headers:
            response.headers.update(headers)
        self.send.reset_mock()
        self.send.side_effect = None
        self.send.return_value = response

    def assert_dispatched(self):
        self.send.assert_called_once()
        request = self.send.call_args.args[0]
        network = self.send.call_args.kwargs
        self.assertEqual(request.method, 'POST')
        self.assertEqual(urlsplit(request.url).scheme, 'https')
        self.assertTrue(network['verify'])
        return request, network

    def test_aliyun_sdk_serializes_and_sends_one_signed_request(self):
        self.reply({'Code': 'OK', 'Message': 'OK', 'BizId': 'receipt', 'RequestId': 'request'})
        provider = SMSFactory.create_provider('aliyun')
        accepted, _ = provider.send_verification_code(
            self.mobile, self.code, template_id='SMS_FIXTURE_OVERRIDE',
            template_params={'expire': '5', 'code': 'must-not-replace-code'},
        )
        self.assertTrue(accepted)
        request, network = self.assert_dispatched()
        target = urlsplit(request.url)
        self.assertEqual(target.hostname, 'dysmsapi.aliyuncs.com')
        self.assertEqual(request.headers['x-acs-action'], 'SendSms')
        self.assertIn('Authorization', request.headers)
        fields = parse_qs(target.query)
        self.assertEqual(fields['PhoneNumbers'], [self.mobile])
        self.assertEqual(fields['SignName'], ['Fixture'])
        self.assertEqual(fields['TemplateCode'], ['SMS_FIXTURE_OVERRIDE'])
        self.assertEqual(json.loads(fields['TemplateParam'][0]), {'code': self.code, 'expire': '5'})
        self.assertEqual(network['timeout'], (5, 10))

    def test_tencent_sdk_serializes_and_sends_one_signed_request(self):
        self.reply({'Response': {'SendStatusSet': [{'Code': 'Ok', 'SerialNo': 'receipt'}], 'RequestId': 'request'}})
        sdk_logger = logging.getLogger('tencentcloud_sdk_common')
        sdk_logger.setLevel(logging.DEBUG)
        provider = SMSFactory.create_provider('tencent')
        self.assertFalse(sdk_logger.isEnabledFor(logging.DEBUG))
        accepted, _ = provider.send_verification_code(
            f'+86 {self.mobile}', self.code, template_id='654321', template_params={'expire': 5},
        )
        self.assertTrue(accepted)
        request, network = self.assert_dispatched()
        self.assertEqual(urlsplit(request.url).hostname, 'sms.tencentcloudapi.com')
        self.assertEqual(request.headers['X-TC-Action'], 'SendSms')
        self.assertIn('Authorization', request.headers)
        self.assertEqual(json.loads(request.body), {
            'PhoneNumberSet': [f'+86{self.mobile}'],
            'SignName': 'Fixture',
            'SmsSdkAppId': '1400000000',
            'TemplateId': '654321',
            'TemplateParamSet': [self.code, '5'],
        })
        self.assertEqual(network['timeout'], 10)

    def test_huawei_form_encoder_and_wsse_digest(self):
        self.reply({'code': '000000', 'result': [{'status': '000000', 'smsMsgId': 'receipt'}]})
        provider = SMSFactory.create_provider('huawei')
        nonce = '0123456789abcdef0123456789abcdef'
        timestamp = '2026-01-02T03:04:05Z'
        with (
            patch('utils.sms.providers.huawei_provider.secrets.token_hex', return_value=nonce),
            patch('utils.sms.providers.huawei_provider.datetime') as clock,
        ):
            clock.now.return_value = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
            accepted, _ = provider.send_verification_code(
                f'+86 {self.mobile}', self.code, template_id='fixture-override',
                template_params={'expire': 5},
            )
        self.assertTrue(accepted)
        request, network = self.assert_dispatched()
        self.assertEqual(request.url, 'https://huawei-sms.invalid:443/sms/batchSendSms/v1')
        self.assertEqual(request.headers['Content-Type'], 'application/x-www-form-urlencoded')
        self.assertEqual(request.headers['Authorization'], 'WSSE realm="SDP",profile="UsernameToken",type="Appkey"')
        wsse = dict(re.findall(r'(\w+)="([^"]+)"', request.headers['X-WSSE']))
        self.assertEqual(wsse['Username'], 'synthetic-huawei-app-key')
        self.assertEqual(wsse['Nonce'], nonce)
        self.assertEqual(wsse['Created'], timestamp)
        expected = hashlib.sha256((nonce + timestamp + self.huawei_secret).encode()).hexdigest()
        self.assertEqual(base64.b64decode(wsse['PasswordDigest']).decode('ascii'), expected)
        self.assertNotIn(self.huawei_secret, request.headers['X-WSSE'])
        params = parse_qs(request.body)
        self.assertEqual(params['to'], [f'+86{self.mobile}'])
        self.assertEqual(params['from'], ['106900000000000'])
        self.assertEqual(params['templateId'], ['fixture-override'])
        self.assertEqual(params['signature'], ['Fixture'])
        self.assertEqual(json.loads(params['templateParas'][0]), [self.code, '5'])
        self.assertEqual(network['timeout'], 10)
        self.assertFalse(network['allow_redirects'])

    def test_business_rejections_never_return_vendor_payload(self):
        detail = f'{self.reply_text} {self.mobile} {self.code}'
        responses = [
            ('aliyun', {'Code': 'isv.BUSINESS_LIMIT_CONTROL', 'Message': detail}),
            ('tencent', {'Response': {'SendStatusSet': [{
                'Code': 'FailedOperation.TemplateParamSetNotMatchApprovedTemplate', 'Message': detail,
            }]}}),
            ('tencent', {'Response': {'Error': {'Code': 'AuthFailure.SignatureFailure', 'Message': detail}}}),
            ('huawei', {'code': '000000', 'result': [{'status': 'E200028', 'description': detail}]}),
            ('huawei', {'code': 'E000001', 'result': [{'status': '000000'}], 'description': detail}),
        ]
        for name, payload in responses:
            with self.subTest(provider=name, payload_type=tuple(payload)):
                self.reply(payload)
                provider = SMSFactory.create_provider(name)
                with self.assertLogs('utils.sms', 'WARNING') as logs, self.assertRaises(SMSException) as error:
                    provider.send_verification_code(self.mobile, self.code)
                self.assertEqual(error.exception.error_code, SMSErrorCode.SEND_FAILED)
                output = '\n'.join([*logs.output, str(error.exception), error.exception.get_user_message()])
                for value in (self.reply_text, self.mobile, self.code):
                    self.assertNotIn(value, output)
                self.send.assert_called_once()

    def test_transport_timeout_does_not_retry_or_advertise_success(self):
        for name in ('aliyun', 'tencent', 'huawei'):
            with self.subTest(provider=name):
                self.send.reset_mock(side_effect=True)
                self.send.side_effect = ReadTimeout(f'{self.reply_text} {self.mobile} {self.code}')
                provider = SMSFactory.create_provider(name)
                with self.assertLogs('utils.sms', 'WARNING') as logs, self.assertRaises(SMSException) as error:
                    provider.send_verification_code(self.mobile, self.code)
                self.assertEqual(error.exception.error_code, SMSErrorCode.NETWORK_ERROR)
                self.assertNotIn(self.reply_text, '\n'.join([*logs.output, str(error.exception)]))
                self.send.assert_called_once()

    def test_incomplete_receipt_does_not_confirm_send(self):
        responses = [('aliyun', {}), ('tencent', {'Response': {}}), ('huawei', {'code': '000000'})]
        for name, payload in responses:
            with self.subTest(provider=name):
                self.reply(payload)
                provider = SMSFactory.create_provider(name)
                with self.assertRaises(SMSException) as error:
                    provider.send_verification_code(self.mobile, self.code)
                self.assertEqual(error.exception.error_code, SMSErrorCode.SEND_FAILED)
                self.send.assert_called_once()

    def test_huawei_does_not_follow_redirect_or_accept_misleading_body(self):
        self.reply({'code': '000000', 'result': [{'status': '000000'}]}, status=307, headers={
            'Location': 'https://untrusted.invalid/redirect',
        })
        provider = SMSFactory.create_provider('huawei')
        with self.assertRaises(SMSException) as error:
            provider.send_verification_code(self.mobile, self.code)
        self.assertEqual(error.exception.error_code, SMSErrorCode.SEND_FAILED)
        _, network = self.assert_dispatched()
        self.assertFalse(network['allow_redirects'])

    def test_required_config_is_checked_before_constructing_client(self):
        cases = [('aliyun', 'access_key_id'), ('tencent', 'secret_key'), ('huawei', 'app_secret')]
        for name, field in cases:
            with self.subTest(provider=name), patch.dict(self.vendor_config[name], {field: ' '}):
                with self.assertRaises(SMSException) as error:
                    SMSFactory.create_provider(name)
                self.assertEqual(error.exception.error_code, SMSErrorCode.CONFIG_MISSING_REQUIRED)
        self.send.assert_not_called()

    def test_missing_sdk_is_identified_from_factory_entry_point(self):
        import_module = builtins.__import__
        cases = [
            ('aliyun', 'alibabacloud_dysmsapi20170525'),
            ('aliyun', 'alibabacloud_tea_openapi'),
            ('tencent', 'tencentcloud.common'),
            ('tencent', 'tencentcloud.sms'),
        ]
        for provider, unavailable in cases:
            def blocked_import(name, *args, **kwargs):
                if name == unavailable or name.startswith(unavailable + '.'):
                    raise ModuleNotFoundError(name)
                return import_module(name, *args, **kwargs)

            with (
                self.subTest(provider=provider, unavailable=unavailable),
                patch('builtins.__import__', side_effect=blocked_import),
                self.assertLogs('utils.sms', 'ERROR') as logs,
                self.assertRaises(SMSException) as error,
            ):
                SMSFactory.create_provider(provider)
            self.assertEqual(error.exception.error_code, SMSErrorCode.SDK_NOT_INSTALLED)
            self.assertIn('requirements.txt', '\n'.join(logs.output))
        self.send.assert_not_called()

    def test_aliyun_rejects_sdk_payload_tracing_before_send(self):
        provider = SMSFactory.create_provider('aliyun')
        with patch.dict(os.environ, DEBUG='sdk'), self.assertRaises(SMSException) as error:
            provider.send_verification_code(self.mobile, self.code)
        self.assertEqual(error.exception.error_code, SMSErrorCode.CONFIGURATION_ERROR)
        self.send.assert_not_called()
