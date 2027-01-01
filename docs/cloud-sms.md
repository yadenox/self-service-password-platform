# 接入 AWS 和 Azure 短信

**简体中文** · [English](en/cloud-sms.md) · [文档首页](README.md)

AWS End User Messaging SMS 和 Azure Communication Services SMS 可用于短信追加验证、独立找回、密码到期提醒和备用手机号变更通知。部署选择一个服务商后，再按需启用对应功能。目录和备用联系方式中的国际号码填写 E.164 格式，例如 `+12065550128`。

## AWS End User Messaging SMS

1. 在 AWS 控制台申请或选用已开通短信的发件资源。记录其区域与发件标识。可使用号码、发件人 ID、号码池 ID 或资源 ARN。使用其他账号共享的资源时填写完整 ARN。核对发件资源和目标国家或地区的注册要求，并确认生产发送权限。AWS 沙盒仅允许向已验证的目标号码等受支持的测试号码发送。[AWS 发件入门](https://docs.aws.amazon.com/sms-voice/latest/userguide/getting-started.html)
2. 为发送身份授予 `sms-voice:SendTextMessage`，并按 AWS 的资源授权规则限制到实际发件资源。填写 `region`、`origination_identity` 和 `access_key_id`，将 `secret_access_key` 留在部署环境或配置中心的凭据字段中。使用 `ASIA` 开头的临时访问密钥时，同时提供 `session_token`，过期前一起轮换。此适配器使用 SDK 列出的 AWS 商业区域和 AWS GovCloud (US) 区域，并直连对应的 AWS 短信端点。[IAM 权限](https://docs.aws.amazon.com/sms-voice/latest/userguide/security_iam_service-with-iam.html) · [区域和端点](https://docs.aws.amazon.com/general/latest/gr/end-user-messaging.html)
3. 若目标路线要求按每条消息传入国家或地区专用参数，例如印度 Sender ID 的登记实体和模板 ID，先确认该路线可通过所选发件资源直接发送事务短信。适配器使用 `SendTextMessage` 的通用事务短信参数。[发送接口](https://docs.aws.amazon.com/pinpoint/latest/apireference_smsvoicev2/API_SendTextMessage.html)

```yaml
sms:
  provider: aws
  aws:
    region: 'us-east-1'
    origination_identity: '+12065550129'
    access_key_id: '${SSPP_SMS_AWS_ACCESS_KEY_ID}'
    secret_access_key: '${SSPP_SMS_AWS_SECRET_ACCESS_KEY}'
    session_token: '${SSPP_SMS_AWS_SESSION_TOKEN:}'
```

## Azure Communication Services SMS

1. 在 Azure 公有云准备支持短信的 Communication Services 资源。将已分配的号码、短码或注册的发件人 ID 关联到该资源。核对订阅资格、可发送地区和适用的发件注册要求。[Azure 短信入门](https://learn.microsoft.com/en-us/azure/communication-services/quickstarts/sms/send)
2. `resource_name` 填写资源名称，应用会据此请求 `https://<resource_name>.communication.azure.com`。`sender` 填写已开通的发件标识。`access_key` 只填写资源访问密钥，将它放在部署环境或配置中心的凭据字段中。[Azure Python 短信客户端](https://learn.microsoft.com/en-us/python/api/azure-communication-sms/azure.communication.sms.smsclient)

```yaml
sms:
  provider: azure
  azure:
    resource_name: 'example-password-service'
    sender: '+12065550129'
    access_key: '${SSPP_SMS_AZURE_ACCESS_KEY}'
```

## 启用与验收

1. 用实际发件资源替换示例值，在配置中心选择并验证服务商，或更新部署 YAML 后运行预检。安装向导支持通过对应的 `SSPP_SMS_AWS_*` 或 `SSPP_SMS_AZURE_*` 环境变量填写这些字段。更换发件目标时一起更新绑定的凭据。[首次安装](setup.md) · [配置预检](doctor.md)
2. 按需启用原有认证流程的短信验证、找回或到期提醒，并核对目录映射。应用生成短信正文。员工验证码使用当前界面语言，定时提醒和备用手机号变更通知使用通知语言设置。服务商控制台的发件资格、用量限制和本地合规要求仍适用。[找回](recovery.md) · [通知](notifications.md)
3. 使用受控账号和测试号码验收已启用的流程。收到验证码后完成验证，再检查到期试发和通知记录中的结果。到期提醒记录的 `sent` 表示服务商已受理，最终送达以服务商侧记录为准。遇到 `unknown` 时，请先核对服务商记录再决定是否重发。
