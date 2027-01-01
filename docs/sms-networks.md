# 接入国际短信服务

**简体中文** · [English](en/sms-networks.md) · [文档首页](README.md)

Vonage、Infobip、Sinch 和 Bird 可用于发送短信验证码、独立账号找回、密码到期与过期提醒，以及原备用手机号的变更通知。部署在 `sms.provider` 选择一家服务商，收件号码使用带国家或地区码的 E.164 格式，例如 `+442079460123`。

## 配置服务商

在服务商后台取得可用于实际收件地区的发送号码或已获准使用的发送者标识。将对应的 YAML 片段合并到部署配置，把密钥写入受保护的部署环境文件。配置示例仅随已安装的插件提供，以下路径相对于源码树或 Linux 安装包根目录。

- Vonage `plugins/sms/vonage/config.yaml.example`
- Infobip `plugins/sms/infobip/config.yaml.example`
- Sinch `plugins/sms/sinch/config.yaml.example`
- Bird `plugins/sms/bird/config.yaml.example`

| `sms.provider` | 在对应的 `sms.<服务商>` 段填写 | 发送接口 |
| --- | --- | --- |
| `vonage` | `sender`、`api_key`、`api_secret`。可选 `region` 为 `global`（默认）、`eu`、`us` 或 `ap`。 | [Vonage Messages API](https://developer.vonage.com/en/api/messages) |
| `infobip` | `sender`、`api_key`、`api_host`。`api_host` 使用控制台分配的主机名，例如 `example.api.infobip.com` 或 `example.api-us.infobip.com`。只填写主机名。API Key 须有短信发送权限。 | [Infobip 短信快速入门](https://www.infobip.com/docs/developer-resources/quickstart) |
| `sinch` | `project_id`、`app_id`、`sender`、`key_id`、`key_secret`。Conversation API 应用须启用 SMS 渠道。该应用及渠道须与 `region` 一致，可选 `us`（默认）、`eu` 或 `br`。应用先交换访问令牌，再通过 SMS 渠道发送。 | [Sinch Conversation API 短信入门](https://developers.sinch.com/docs/conversation/getting-started) |
| `bird` | `sender`、`api_key`。使用有 SMS 写权限的 `bk_us1_` 或 `bk_eu1_` API Key，`region` 相应填写 `us1`（默认）或 `eu1`。 | [Bird 短信发送](https://bird.com/docs/guides/sms/sending-sms) |

以下示例选择 Vonage。将 `sender` 换成实际获准发送的标识。此处开启原有认证流程的短信验证。

```yaml
sms:
  provider: vonage
  enabled: true
  vonage:
    sender: 'ITService'
    api_key: '${SSPP_SMS_VONAGE_API_KEY}'
    api_secret: '${SSPP_SMS_VONAGE_API_SECRET}'
```

## 启用业务并验收

1. 原有认证流程按 `sms.mobile_mapping` 取号。启用独立找回时，在所用的找回策略加入 `sms`，并配置 `recovery.directory.sms_attribute` 或使用已验证的个人联系方式。[独立找回](recovery.md)
2. 发送密码到期提醒时，配置 `notifications.expiry.base_dn`，开启 `notifications.expiry.sms.enabled`，设置由目录管理员维护的 `notifications.expiry.sms.mobile_attribute`。应用提供到期、过期、试发和原备用手机号变更的文案。这四家适配器可省略对应的供应商模板 ID。验证码随当前请求语言，通知语言由 `SSPP_NOTIFICATION_LANGUAGE` 控制。[到期提醒与试发](notifications.md)
3. 重建使用新环境的应用和调度进程。先用登记的测试账号完成验证码或找回流程。启用到期提醒后，逐域预演并核对候选数量，再从通知中心试发到登记的测试账号。应用记录渠道受理结果，实际送达可到服务商后台核对。
