# HTTP 短信网关

**简体中文** · [English](en/http-sms.md) · [文档首页](README.md)

用 `http` 接入企业已有的 HTTPS 短信网关。它支持验证码、独立找回、密码到期与过期提醒、备用手机号变更通知。网关接收短信正文，应用按用途生成文案。目录和个人联系方式中的号码使用带国家码的 E.164 格式，例如 `+16505550101`。[短信提供商](providers.md#短信提供商) · [密码找回与解锁](recovery.md) · [到期提醒](notifications.md)

## 配置部署环境

把完整的 HTTPS 发送地址写入应用和调度任务共用的部署环境。地址只包含主机、可选端口和发送路径，认证信息使用单独的部署变量。下例使用 Bearer 认证，并将令牌限定在指定的发送地址。

```dotenv
SSPP_SMS_HTTP_ENDPOINT=https://sms.example.com/v1/messages
SSPP_SMS_HTTP_AUTH_MODE=bearer
SSPP_SMS_HTTP_AUTH_ENDPOINT=https://sms.example.com/v1/messages
SSPP_SMS_HTTP_AUTH_SECRET=replace-with-gateway-token
```

| `SSPP_SMS_HTTP_AUTH_MODE` | 凭据 |
| --- | --- |
| `none`（默认） | 适用于通过专用网络等方式控制访问的网关。 |
| `bearer` | 将令牌写入 `SSPP_SMS_HTTP_AUTH_SECRET`。 |
| `basic` | 将用户名和密码分别写入 `SSPP_SMS_HTTP_AUTH_USERNAME` 与 `SSPP_SMS_HTTP_AUTH_SECRET`。 |
| `api_key` | 将密钥写入 `SSPP_SMS_HTTP_AUTH_SECRET`，应用通过 `X-API-Key` 发送。 |

启用认证时，将 `SSPP_SMS_HTTP_AUTH_ENDPOINT` 设为完整发送地址。迁移网关时，为新地址分配凭据，同时更新发送地址、认证地址和部署密钥。变更部署环境后重建应用和已启用的调度容器。

使用私有网关时，在部署环境设置 `SSPP_SMS_HTTP_ALLOW_PRIVATE=true`，并在 YAML 设置 `sms.http.allow_private: true`。私网范围限于 RFC 1918 和 IPv6 ULA，网关证书必须由运行应用的环境信任。应用核对连接地址并使用配置中的主机名校验证书。DNS 结果包含回环、链路本地或受阻的云基础设施地址时，发送会被拒绝。网关收到的是单次 HTTPS POST，应用直接处理其响应。

## 配置请求与响应

安装 HTTP 短信插件后，可从源码树或 Linux 安装包根目录打开 `plugins/sms/http/config.yaml.example`，将示例中的 `sms` 配置合并到应用 YAML。示例只随该插件提供。保留部署变量引用，并让字段名、编码格式和成功条件匹配实际网关。

```yaml
sms:
  provider: http
  http:
    endpoint: '${SSPP_SMS_HTTP_ENDPOINT}'
    auth_mode: '${SSPP_SMS_HTTP_AUTH_MODE:none}'
    auth_endpoint: '${SSPP_SMS_HTTP_AUTH_ENDPOINT:}'
    auth_username: '${SSPP_SMS_HTTP_AUTH_USERNAME:}'
    auth_secret: '${SSPP_SMS_HTTP_AUTH_SECRET:}'
    format: json
    recipient_field: to
    message_field: message
    static_fields:
      source: sspp
    success_status: 200
    success_field: accepted
    success_value: 'true'
```

- `format: json` 发送 JSON 对象，`format: form` 发送 URL 编码表单。两种格式都使用 UTF-8。
- `recipient_field` 和 `message_field` 分别填入收件号码和正文的目标字段。可再用 `code_field` 发送验证码、`kind_field` 发送用途、`expires_at_field` 发送密码到期时间、`operation_field` 发送联系方式操作。仅相关用途携带这些值。用途分别为 `verification`、`upcoming`、`expired`、`test` 和 `contact_notice`，联系方式操作为 `update` 或 `delete`。
- `static_fields` 可提供网关固定要求的非敏感字段，值可为字符串、整数或布尔值。固定字段与各用途映射使用不同键。
- `success_status` 指定网关受理时返回的 2xx 状态码。默认还要求响应 JSON 中的 `accepted` 为布尔值 `true`。可用 `result.code` 一类点分路径匹配嵌套字段。`success_value` 是 JSON 标量的字符串表示，例如 `'0'` 匹配数字 0，`'"OK"'` 匹配字符串 OK。网关仅用固定状态码表示受理时，可将 `success_field` 设为空字符串。

短信网关受理表示请求已进入网关流程，实际送达可在网关侧确认。到期提醒遇到超时或响应无法确认受理时，投递记录保留结果未知。

## 启用短信与核对配置

完成部署配置后运行 `doctor`。需要原有认证流程的短信验证时启用 `sms.enabled`，独立找回按 `recovery.reset` 和 `recovery.unlock` 设置，密码到期短信按 `notifications.expiry.sms` 设置。到期提醒与备用手机号变更通知使用内置文案，无须填入供应商模板 ID。验证码使用发起验证时的界面语言，其他短信使用部署的通知语言 `SSPP_NOTIFICATION_LANGUAGE`。

用首次安装向导配置短信找回时，设置 `SSPP_SMS_PROVIDER=http` 和 `SSPP_RECOVERY_SMS_ATTRIBUTE`，并提供部署变量。网关使用不同的请求字段和成功条件时，可同时设置 `SSPP_SMS_HTTP_FORMAT`、`SSPP_SMS_HTTP_RECIPIENT_FIELD`、`SSPP_SMS_HTTP_MESSAGE_FIELD`、`SSPP_SMS_HTTP_SUCCESS_STATUS`、`SSPP_SMS_HTTP_SUCCESS_FIELD` 和 `SSPP_SMS_HTTP_SUCCESS_VALUE` 等对应标量。需要固定请求字段时，在导出的应用 YAML 中补齐 `static_fields`，再做部署预检。[首次安装向导](setup.md) · [部署预检](doctor.md)
