# 接入国际办公通知渠道

**简体中文** · [English](en/global-channels.md) · [文档首页](README.md)

Microsoft Teams、Slack、Google Chat 和 Lark 国际版可以向员工发送密码操作通知、到期与过期提醒。渠道默认关闭，使用各目录域专用的收件属性。通知中的链接使用本域的员工入口，登录和账号恢复按该域现有设置进行。[通知配置](notifications.md)

## Microsoft Teams

1. 在微软公开云为组织机器人注册单租户 Microsoft Entra 应用，并为 Azure Bot 注册启用 Microsoft Teams 渠道。确认应用和机器人使用同一租户，记录 Entra 租户 ID、应用（客户端）ID 和有效的客户端密钥值。[配置单租户机器人凭据](https://learn.microsoft.com/en-us/azure/bot-service/rest-api/bot-framework-rest-connector-authentication)
2. 在组织的 Teams 应用包中为机器人启用 `personal` 范围。将应用发布到组织应用目录，并为需要接收消息的员工安装到个人范围。已有团队或频道安装不能代替个人安装。[Teams 主动消息与安装要求](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/bots/bot-conversations/bots-conv-proactive)
3. 由目录管理员将员工在该 Entra 租户中的用户对象 ID 写入 LDAP 专用属性。示例使用 `officeTeamsObjectId`，值为单个 GUID。请在 Entra 中核对对象 ID，再确认它与员工目录账号的对应关系。

服务向 `login.microsoftonline.com` 获取 Bot Connector 访问令牌，在 `smba.trafficmanager.net` 为该员工取得单人会话，再以机器人身份发消息。此流程使用 Azure Bot、Teams 渠道和个人安装权限，SSPP 无须获得 Graph 权限。[Bot Connector REST API](https://learn.microsoft.com/en-us/azure/bot-service/rest-api/bot-framework-rest-connector-api-reference)

## Slack

1. 创建用于通知的 Slack 应用，在 **OAuth & Permissions** 添加 Bot Token Scopes `chat:write`、`im:write` 和 `users:read`，在 **App Home** 启用 **Messages Tab**。[App Home](https://docs.slack.dev/surfaces/app-home/)
2. 将应用安装到目标工作区，记录该工作区的 `T…` ID 和 Bot User OAuth Token。如果在外部系统轮换令牌，将新的 bot access token 更新到 SSPP。[工作区身份核验](https://docs.slack.dev/reference/methods/auth.test/) · [令牌轮换](https://docs.slack.dev/authentication/using-token-rotation/)
3. 由目录管理员在员工的 LDAP 专用属性中填写该工作区对应的成员 ID。示例使用 `officeSlackMemberId`，值为单个 `U…` 或 `W…` ID。

服务只访问 `slack.com`。它核对令牌所属工作区和员工的成员信息，再打开员工与应用的单人私信。工作区级安装是凭据前提。成员不属于该工作区时，即使能通过 Slack Connect 查到该成员，应用也会跳过投递。[成员查询](https://docs.slack.dev/reference/methods/users.info/) · [打开单人私信](https://docs.slack.dev/reference/methods/conversations.open/) · [发送私信](https://docs.slack.dev/reference/methods/chat.postMessage/)

## Google Chat

1. 在组织的 Google Cloud 项目启用 Google Chat API 并配置 Chat 应用。应用在 Google Workspace 组织内分发，由管理员安装，或由获得应用可见权限的员工安装并打开单聊。接入前先确认测试账号已与该应用建立单聊。[配置 Chat 应用](https://developers.google.com/workspace/chat/configure-chat-api) · [管理员安装和单聊](https://developers.google.com/workspace/chat/set-up-spaces)
2. 在同一项目创建专用服务账号并下载其 JSON 密钥。填写 `service_account_email` 时使用密钥里的 `client_email`。SSPP 通过 `oauth2.googleapis.com` 请求应用身份访问令牌，仅使用 `https://www.googleapis.com/auth/chat.bot` 权限范围，无须网域级委派。[使用服务账号授权](https://developers.google.com/workspace/chat/authenticate-authorize-chat-app)
3. 由目录管理员将员工的 Google Workspace 数字用户 ID 写入 LDAP 专用属性。示例使用 `officeGoogleChatUserId`，存储 `users/` 后的数字，可从 Google Directory API 的用户 `id` 获取。`workspace_domain_id` 填 Google Chat 返回的组织域标识。应用管理员可使用已安装应用的测试员工，通过 `spaces.findDirectMessage` 找到单聊，再用 `spaces.members.list` 读取 `memberships[].member.domainId`。[确认用户 ID](https://developers.google.com/workspace/chat/identify-reference-users) · [查找单聊](https://developers.google.com/workspace/chat/api/reference/rest/v1/spaces/findDirectMessage) · [查询单聊成员](https://developers.google.com/workspace/chat/api/reference/rest/v1/spaces.members/list)

SSPP 在 `chat.googleapis.com` 查询员工与该应用的现有单聊。只有单聊内存在唯一已加入的人类成员，且成员 ID 和组织域均匹配时，才提交消息。尚未安装应用、没有单聊或无法核对组织域的员工会被跳过。[发送消息](https://developers.google.com/workspace/chat/api/reference/rest/v1/spaces.messages/create)

## Lark 国际版

1. 在 Lark 开发者控制台创建企业自建应用，启用机器人，申请 `im:message:send_as_bot` 和 `tenant:tenant:readonly`。发布版本，并把收件员工纳入应用可用范围。[自建应用](https://open.larksuite.com/document/home/app-types-introduction/overview) · [机器人消息](https://open.larksuite.com/document/ukTMukTMukTM/uYzM3QjL2MzN04iNzcDN/send-message-card/send-messages-using-card-json-data)
2. 从应用凭据页获取 App ID 和 App Secret。使用该应用的 API Explorer 查询企业信息，取 `data.tenant.tenant_key` 作为 `tenant_key`。发送前 SSPP 使用自建应用租户令牌在 `open.larksuite.com` 再核对该租户标识。[租户令牌](https://open.larksuite.com/document/server-docs/getting-started/api-access-token/app-access-token-development-guide) · [查询企业信息](https://open.larksuite.com/document/uAjLw4CM/ukTMukTMukTM/tenant-v2/tenant/query)
3. 由目录管理员将员工在该通知应用中的 Open ID 写入 LDAP 专用属性。示例使用 `officeLarkOpenId`，接受单个 `ou_…` 值。更换应用时，重新获取员工在新应用中的 Open ID。[Open ID 的应用范围](https://open.larksuite.com/document/home/user-identity-introduction)

服务只按 `open_id` 向员工发单聊消息。接收范围由自建应用所属租户及已发布的应用范围限制。Lark 登录和通知各有自己的配置段，可以为通知单独创建应用。[单聊消息限制](https://open.larksuite.com/document/server-docs/im-v1/faq)

## 配置和验证

将所需渠道并入现有配置。替换示例中的属性名和组织标识，确保属性只允许目录管理员或受控同步程序写入。通知使用本域主目录读取的唯一值。属性缺失、含多个值或格式无效时，应用跳过该员工的相应渠道。

```yaml
notifications:
  office:
    teams:
      recipient_attribute: 'officeTeamsObjectId'
      tenant_id: '11111111-1111-1111-1111-111111111111'
      app_id: '22222222-2222-2222-2222-222222222222'
      client_secret: '${SSPP_TEAMS_CLIENT_SECRET}'
    slack:
      recipient_attribute: 'officeSlackMemberId'
      workspace_id: 'T0123456789'
      bot_token: '${SSPP_SLACK_BOT_TOKEN}'
    googlechat:
      recipient_attribute: 'officeGoogleChatUserId'
      workspace_domain_id: 'a01example'
      service_account_email: 'password-notice@workspace-notifications.iam.gserviceaccount.com'
      service_account_key: '${SSPP_GOOGLE_CHAT_SERVICE_ACCOUNT_KEY}'
    larksuite:
      recipient_attribute: 'officeLarkOpenId'
      tenant_key: 'lark-tenant-id'
      app_id: 'cli_0123456789abcdef'
      app_secret: '${SSPP_LARK_NOTICE_APP_SECRET}'
    operations:
      enabled: true
    expiry:
      enabled: true
```

`operations.enabled` 和 `expiry.enabled` 各自控制全部已配置的办公渠道，只开启所需的用途。多目录域将各渠道配置段放到 `realms.<域名>.notifications.office`，两项开关仍放在顶层的 `notifications.office`。停用单个渠道时清空本域的 `recipient_attribute`。

示例使用环境变量为部署 YAML 注入凭据。应用和通知任务进程都需要读取各自使用的运行配置。通过托管配置中心设置时，在「更新凭据」中填写密钥和令牌。Google Chat 服务账号密钥填写下载的 JSON，可压缩为一行，保留 `private_key` 内的 `\n` 转义。切换租户、工作区或通知应用时，请在同一次修改中提供新凭据，并重新核对本域的收件属性。[配置中心](managed-config.md) · [原文件模式](file-config.md)

启用到期提醒时，先配置本域的到期扫描范围，再预演核对候选账号和渠道。用已登记的受控测试账号验证时，将所需渠道 ID（`teams`、`slack`、`googlechat` 或 `larksuite`）加入 `notifications.testing.accounts` 对应账号的 `channels`，再从通知中心选择单个账号和渠道试发。请测试账号的使用者在自己的单人会话中确认消息和链接，再启用正式调度。[预演和发送到期提醒](notifications.md#预演和发送到期提醒) · [通知中心与投递记录](notifications.md#通知中心与投递记录)

投递记录显示「渠道已受理」时，平台已返回消息标识。遇到「明确失败」时，检查组织和凭据是否匹配、机器人是否已安装，以及目录中的收件标识。发送请求超时或回执不完整时，记录可能显示「结果未知」。可在平台侧核对实际接收情况，应用会保留该提醒的去重状态。[投递记录](notifications.md#通知中心与投递记录)
