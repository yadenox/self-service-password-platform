# -*- coding: utf-8 -*-
"""
华为云 SMS 提供商

使用华为云短信服务发送验证码
文档: https://support.huaweicloud.com/devg-msgsms/sms_04_0001.html
"""
import base64
import hashlib
import json
import secrets
from typing import Tuple, Optional
from datetime import datetime, timezone
import requests
from utils.config.sms_provider_contracts import BUILTIN_SMS_EXTENSIONS, valid_huawei_sms_endpoint
from utils.logger_factory import get_logger
from ..base_provider import BaseSMSProvider
from ..errors import SMSException, SMSErrorCode

logger = get_logger(__name__)

_REJECTED = {'E000000', 'E000001', 'E200015', 'E200028', 'E200029',
             'E200030', 'E200031', 'E200033', 'E200041'}


class HuaweiSMSProvider(BaseSMSProvider):
    """
    华为云 SMS 提供商
    
    需要配置：
    - sms.huawei.app_key: APP Key
    - sms.huawei.app_secret: APP Secret
    - sms.huawei.sender: 短信通道号
    - sms.huawei.template_id: 模板ID
    - sms.huawei.signature: 短信签名（可选，某些场景需要）
    - sms.huawei.api_url: API地址（默认https://smsapi.cn-north-4.myhuaweicloud.com:443）
    """

    config_extension = BUILTIN_SMS_EXTENSIONS['huawei']
    
    @property
    def provider_name(self) -> str:
        """提供商显示名称"""
        return "华为云SMS"
    
    @property
    def provider_type(self) -> str:
        """提供商类型标识"""
        return "huawei"
    
    def __init__(self, *, require_verification_template=True):
        """初始化华为云SMS提供商"""
        super().__init__()
        
        # 从配置读取华为云参数
        self.app_key = self.config.get('sms.huawei.app_key', '')
        self.app_secret = self.config.get('sms.huawei.app_secret', '')
        self.sender = self.config.get('sms.huawei.sender', '')
        self.template_id = self.config.get('sms.huawei.template_id', '')
        self.signature = self.config.get('sms.huawei.signature', '')
        self.api_url = self.config.get(
            'sms.huawei.api_url',
            'https://smsapi.cn-north-4.myhuaweicloud.com:443'
        )

        self.validate_config(require_verification_template=require_verification_template)
        logger.info("华为云SMS提供商初始化完成")
    
    def send_verification_code(
        self,
        mobile: str,
        code: str,
        template_id: Optional[str] = None,
        template_params: Optional[dict] = None
    ) -> Tuple[bool, str]:
        """
        发送验证码
        
        Args:
            mobile: 手机号
            code: 验证码
            template_id: 模板ID（可选，默认使用配置的模板）
            template_params: 额外模板参数（可选）
            
        Returns:
            Tuple[成功, 消息]
        """
        # 格式化手机号
        formatted_mobile = self.format_mobile(mobile)
        if not formatted_mobile:
            self._log_send_failure()
            raise SMSException(
                SMSErrorCode.MOBILE_INVALID_FORMAT,
                "手机号格式不正确",
                "send_verification_code"
            )
        
        # 使用指定模板或默认模板
        template_id_to_use = template_id or self.template_id
        
        # 构建模板参数列表（华为云要求JSON数组格式）
        template_param_list = [code]
        if template_params:
            for value in template_params.values():
                template_param_list.append(str(value))
        
        body = self._template_payload(formatted_mobile, template_id_to_use, template_param_list)
        
        # 构建请求头
        headers = self._build_headers()
        
        # 发送请求
        url = f"{self.api_url.rstrip('/')}/sms/batchSendSms/v1"
        
        try:
            response = requests.post(url, data=body, headers=headers, timeout=10, allow_redirects=False)
            response.raise_for_status()
            if response.status_code != 200:
                raise SMSException(SMSErrorCode.SEND_FAILED, "短信发送请求未获确认", "send_verification_code")
            response_data = response.json()
            status_code = response_data.get('code', '')
            if status_code != '000000':
                self._log_send_failure()
                raise SMSException(
                    SMSErrorCode.SEND_FAILED,
                    self._map_error_message(status_code),
                    "send_verification_code",
                )
            
            # 检查结果
            result = response_data.get('result', [])
            if result and len(result) > 0:
                status = result[0]
                status_code = status.get('status', '')
                
                if status_code == '000000':
                    # 发送成功
                    self._log_send_success()
                    
                    return True, "验证码发送成功"
                else:
                    # 发送失败
                    self._log_send_failure()
                    
                    # 映射常见错误
                    user_message = self._map_error_message(status_code)
                    
                    raise SMSException(
                        SMSErrorCode.SEND_FAILED,
                        user_message,
                        "send_verification_code"
                    )
            else:
                logger.error("华为云SMS返回空结果")
                raise SMSException(
                    SMSErrorCode.SEND_FAILED,
                    "短信发送失败，返回空结果",
                    "send_verification_code"
                )
                
        except requests.exceptions.HTTPError:
            self._log_send_failure()
            raise SMSException(
                SMSErrorCode.SEND_FAILED,
                "短信接口拒绝请求",
                "send_verification_code"
            ) from None
        except requests.exceptions.RequestException:
            self._log_send_failure()
            raise SMSException(
                SMSErrorCode.NETWORK_ERROR,
                "短信发送结果暂时无法确认",
                "send_verification_code"
            ) from None
        except SMSException:
            raise
        except Exception:
            self._log_send_failure()
            raise SMSException(
                SMSErrorCode.SEND_FAILED,
                "短信发送失败，请稍后重试",
                "send_verification_code"
            ) from None
    
    def _template_payload(self, mobile, template, parameters):
        payload = {
            "from": self.sender,
            "to": f"+86{mobile}",
            "templateId": template,
            "templateParas": json.dumps(parameters),
        }
        if self.signature:
            payload["signature"] = self.signature
        return payload

    def send_expiry_notice(self, mobile, *, template_id, expires_at):
        mobile = self.format_mobile(mobile)
        if not mobile or not template_id or template_id == self.template_id:
            return 'failed'
        try:
            response = requests.post(
                f"{self.api_url.rstrip('/')}/sms/batchSendSms/v1",
                data=self._template_payload(mobile, template_id, [expires_at]),
                headers=self._build_headers(), timeout=(3, 8), allow_redirects=False,
            )
            if response.status_code in (400, 401, 403, 404, 405, 413, 415, 422, 429):
                return 'failed'
            if response.status_code != 200:
                return 'unknown'
            payload = response.json()
        except Exception:
            return 'unknown'
        if not isinstance(payload, dict):
            return 'unknown'
        code = payload.get('code')
        if code == '000000':
            result = payload.get('result')
            if not (isinstance(result, list) and len(result) == 1 and isinstance(result[0], dict)):
                return 'unknown'
            code = result[0].get('status')
            if code == '000000':
                return 'sent'
        return 'failed' if isinstance(code, str) and code in _REJECTED else 'unknown'

    def query_send_status(self, message_id: str) -> Tuple[bool, str, str]:
        """
        查询发送状态
        
        Args:
            message_id: smsMsgId（发送时返回的消息ID）
            
        Returns:
            Tuple[查询成功, 发送状态, 状态描述]
        """
        # 华为云短信状态查询需要额外的接口，这里简化处理
        logger.warning("华为云SMS状态查询功能未完全实现")
        return True, "unknown", "华为云状态查询需要额外配置"
    
    def validate_config(self, *, require_verification_template=True):
        """验证华为云配置"""
        errors = []
        
        if not isinstance(self.app_key, str) or not self.app_key.strip():
            errors.append("缺少 sms.huawei.app_key")
        
        if not isinstance(self.app_secret, str) or not self.app_secret.strip():
            errors.append("缺少 sms.huawei.app_secret")
        
        if not self.sender:
            errors.append("缺少 sms.huawei.sender")
        
        if require_verification_template and not self.template_id:
            errors.append("缺少 sms.huawei.template_id")
        
        if errors:
            error_message = ", ".join(errors)
            logger.error(f"华为云SMS配置错误: {error_message}")
            raise SMSException(
                SMSErrorCode.CONFIG_MISSING_REQUIRED,
                f"华为云SMS配置不完整: {error_message}",
                "validate_config"
            )

        if not valid_huawei_sms_endpoint(self.api_url):
            raise SMSException(
                SMSErrorCode.CONFIG_INVALID,
                "sms.huawei.api_url 须为短信应用的 HTTPS 接入地址",
                "validate_config"
            )
        logger.debug("华为云SMS配置验证通过")
    
    def format_mobile(self, mobile: str) -> str:
        """
        格式化手机号（华为云需要不带+86的11位号码）
        
        Args:
            mobile: 原始手机号
            
        Returns:
            格式化后的手机号
        """
        # 移除空格和短横线
        mobile = mobile.replace(' ', '').replace('-', '')
        
        # 移除+86前缀
        if mobile.startswith('+86'):
            mobile = mobile[3:]
        elif mobile.startswith('86') and len(mobile) == 13:
            mobile = mobile[2:]
        
        # 验证11位手机号
        if len(mobile) == 11 and mobile.isdigit():
            return mobile
        else:
            return ""
    
    def get_send_params(self, mobile: str, code: str) -> dict:
        """
        获取发送参数
        
        Args:
            mobile: 手机号
            code: 验证码
            
        Returns:
            参数字典
        """
        formatted_mobile = self.format_mobile(mobile)
        return {
            'from': self.sender,
            'to': f"+86{formatted_mobile}",
            'templateId': self.template_id,
            'templateParas': json.dumps([code])
        }
    
    def _build_headers(self) -> dict:
        """构建华为云 API 的 X-WSSE 认证请求头。"""
        now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        nonce = secrets.token_hex(16)
        
        # 华为云 X-WSSE 示例对 SHA-256 的十六进制文本做 Base64 编码。
        digest_str = nonce + now + self.app_secret
        digest = hashlib.sha256(digest_str.encode('utf-8')).hexdigest()
        password_digest = base64.b64encode(digest.encode('ascii')).decode('ascii')
        
        # 构建WSSE头
        wsse_header = (
            f'UsernameToken Username="{self.app_key}", '
            f'PasswordDigest="{password_digest}", '
            f'Nonce="{nonce}", '
            f'Created="{now}"'
        )
        
        headers = {
            'Content-Type': 'application/x-www-form-urlencoded',
            'Authorization': 'WSSE realm="SDP",profile="UsernameToken",type="Appkey"',
            'X-WSSE': wsse_header
        }
        
        return headers
    
    def _map_error_message(self, error_code: str) -> str:
        """将明确的供应商错误映射为固定消息。"""
        error_map = {
            'E000000': '短信请求格式异常',
            'E000001': '短信请求缺少认证信息',
            'E200015': '待发送的短信数量超限',
            'E200028': '短信模板变量校验失败',
            'E200029': '短信模板类型校验失败',
            'E200030': '短信模板未激活',
            'E200031': '短信协议校验失败',
            'E200033': '短信模板类型不正确',
            'E200041': '接收号码重复',
        }
        
        return error_map.get(error_code, '短信发送失败')
