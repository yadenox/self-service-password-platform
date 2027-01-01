# Microsoft Graph 邮件

**简体中文** · [English](en/graph-mail.md) · [文档首页](README.md)

Microsoft 365 公有云部署可以使用 Microsoft Graph 发信。配置后，找回与解锁验证码、操作验证邮件、通知中心试发、账号操作及密码到期提醒共用一个 Exchange Online 发件邮箱。各目录域继续使用自己的收件人策略。SMTP 仍是默认发信方式。[恢复策略](recovery.md) · [通知和提醒](notifications.md)

## 1. 限定应用可用邮箱

1. 在 Microsoft Entra ID 创建专用的单租户应用，记录目录（租户）ID、应用（客户端）ID，以及**企业应用**中的服务主体对象 ID。为此应用生成客户端密码，保存其值。准备一个启用 Exchange Online 的发件邮箱，并记录邮箱的用户主体名称（UPN）。应用凭据流程不需要员工交互登录。[Microsoft Graph 应用身份认证](https://learn.microsoft.com/en-us/graph/auth-v2-service)
2. 在 Exchange Online 准备一个启用邮件的安全组，直接成员只包含这个邮箱。使用 Exchange Online PowerShell，将 `Application Mail.Send` 分配给该服务主体，并将范围限定为这个组。按实际名称替换示例，若已登记 Exchange 服务主体，直接使用已有记录。[Exchange Online 应用 RBAC](https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac)

   ```powershell
   # 在已连接 Exchange Online 的管理终端填入专用应用和发件组。
   $appId = '<应用客户端 ID>'
   $principalId = '<企业应用服务主体对象 ID>'
   $groupDn = (Get-Group -Identity 'SSPP Graph Senders').DistinguishedName

   # 将应用发信权限限定为组的直接成员。
   New-ManagementScope -Name 'SSPP Graph Mailbox' -RecipientRestrictionFilter "MemberOfGroup -eq '$groupDn'"
   New-ServicePrincipal -AppId $appId -ObjectId $principalId -DisplayName 'SSPP Graph Mail'
   New-ManagementRoleAssignment -App $principalId -Role 'Application Mail.Send' -CustomResourceScope 'SSPP Graph Mailbox'

   # 核对发件邮箱在授权范围内，另一个普通员工邮箱在范围外。
   Test-ServicePrincipalAuthorization -Identity $principalId -Resource 'passwords@example.com'
   Test-ServicePrincipalAuthorization -Identity $principalId -Resource 'other-employee@example.com'
   ```

3. 在 Entra 中确认该应用没有覆盖全租户的 `Mail.Send` 应用授权。Entra 的授权和 Exchange 应用 RBAC 会叠加，前者可能使单邮箱范围失效。Exchange 测试命令核对的是 RBAC 范围，需在 Entra 单独核对应用授权。[权限叠加规则](https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac#faq)

## 2. 配置应用与通知任务

在应用和通知任务共用的受限部署环境文件中填入以下变量。源码 Compose 使用项目根目录 `.env`，Linux 安装包使用安装目录下的 `config/.env`。直接通过 systemd 运行时，使用服务读取的环境文件。将客户端密码注入 `SSPP_GRAPH_CLIENT_SECRET`，并限制环境文件的读取权限。[Docker Compose 部署](deployment.md) · [Linux 安装包](linux-install.md)

```dotenv
SSPP_EMAIL_BACKEND=graph
SSPP_GRAPH_TENANT_ID=<目录租户 GUID>
SSPP_GRAPH_CLIENT_ID=<应用客户端 GUID>
SSPP_GRAPH_SENDER=passwords@example.com
SSPP_GRAPH_CLIENT_SECRET=
```

`SSPP_GRAPH_SENDER` 填写单个邮箱 UPN，使用主 SMTP 地址与 UPN 相同的专用邮箱。Graph 会在该邮箱保存已发送邮件。应用经 HTTPS 访问 `login.microsoftonline.com` 和 `graph.microsoft.com`，部署网络需允许这两个主机的 TCP 443 出站。Graph 只在关闭 `app.debug` 和 `mock.enabled` 的生产部署启用。在控制台的 SMTP 设置中改动服务器或发件地址，仅影响切回 SMTP 后的发信，从受限环境文件维护 Graph 凭据和固定邮箱。[Microsoft Graph sendMail](https://learn.microsoft.com/en-us/graph/api/user-sendmail?view=graph-rest-1.0)

要启用邮件找回，在应用 YAML 的 `recovery.reset` 或 `recovery.unlock` 配置 `email`，并为 `recovery.directory.email_attribute` 指定受控目录属性。切换发信方式无需重配通知、到期任务或目录收件人。按部署方式重建 Compose 应用和调度器容器，或重启对应的 systemd 服务，使进程使用新环境。切回 SMTP 时，将 `SSPP_EMAIL_BACKEND` 设为 `smtp` 或移除该变量，核对 `notifications.email` 后同样重启。[找回与解锁策略](recovery.md) · [邮件通知设置](notifications.md#邮件)

## 3. 预检与试发

先在应用部署环境运行 `python manage.py doctor` 做离线配置校验。用通知中心登记的测试账号核对目录域和脱敏收件人，确认后试发一封。打开测试邮箱核对发件人和内容，再测试一遍找回验证码。如果启用了到期提醒，正式调度前先预演，检查扫描范围。更换客户端密码或发件邮箱后重新做同样的验证。[部署预检](doctor.md) · [通知中心试发与调度](notifications.md)

Graph 返回 `202 Accepted` 表示提交已受理，实际送达请查收件箱或 Exchange 邮件跟踪。对很短的限流等待，应用按 `Retry-After` 再试一次，等待时间较长时会结束本次尝试。若提交超时或结果不明确，应用不会立即重发同一封邮件，先核对邮件跟踪再决定是否重试。[sendMail 响应](https://learn.microsoft.com/en-us/graph/api/user-sendmail?view=graph-rest-1.0#response) · [Graph 限流](https://learn.microsoft.com/en-us/graph/throttling)
