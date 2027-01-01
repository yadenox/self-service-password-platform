# 接入 LINE WORKS、Mattermost、Webex 与 WhatsApp 通知

**简体中文** · [English](en/regional-messaging.md) · [文档首页](README.md)

LINE WORKS、Mattermost、Webex 和 WhatsApp Business 可为员工发送账号操作通知和密码到期提醒。办公消息只发给单个收件人。密码、验证码、备用恢复码和应用凭据仍通过各自的安全流程处理。

## LINE WORKS

1. 在 LINE WORKS 开发者控制台创建客户端应用，开通 `bot` 和 `user.read` 权限。创建应用的服务账号并下载 RSA 私钥，将客户端密钥和私钥存入部署环境的凭据存储。将下载的 PEM 编码为单行 Base64，再填入 `private_key_b64`。[服务账号认证](https://developers.worksmobile.com/en/docs/auth-jwt)
2. 注册机器人，在 LINE WORKS 管理后台将机器人开放给收件员工。记录机器人 ID 和企业域 ID，配置时填写整数。如果机器人只允许指定成员使用，请把受控测试账号加入该范围。[机器人概览](https://developers.worksmobile.com/en/docs/bot) · [机器人关联域](https://developers.worksmobile.com/en/docs/bot-domain-list)
3. 将员工的 LINE WORKS `userId` 写入目录专用属性。可从成员接口取得该标识。应用核对员工所属域、账号状态和机器人在该域的注册情况，再调用按用户投递的接口。[查询成员](https://developers.worksmobile.com/en/docs/user-get) · [向用户发送消息](https://developers.worksmobile.com/en/docs/bot-user-message-send)

令牌请求发送到 `auth.worksmobile.com`，成员核验和消息请求发送到 `www.worksapis.com`。

## Mattermost

1. 在受信任的 Mattermost 服务器启用机器人账号，创建专用机器人并授予成员角色。将机器人加入收件人所在的团队。记录该机器人的用户 ID、访问令牌和团队 ID。[机器人账号](https://docs.mattermost.com/developer/bot-accounts) · [查询团队成员](https://docs.mattermost.com/api/reference/get-team-member)
2. 填写服务器的固定 HTTPS 站点地址，确保应用运行环境信任该地址的证书链。Mattermost 部署在子路径时，可在地址中填写子路径。应用校验证书和主机名，令牌只发往已配置的站点。[Mattermost API](https://docs.mattermost.com/api/reference/mattermost-api)
3. 将员工在该站点的 Mattermost 用户 ID 写入目录。应用核对机器人和员工的团队成员资格，确认单聊内只有这两个账号后才投递。[创建单聊](https://docs.mattermost.com/api/reference/create-direct-channel) · [单聊说明](https://docs.mattermost.com/collaborate/channel-types#direct-message-channels)

## Webex

1. 创建专用 Webex 机器人，记录其令牌和 Person ID。机器人可通过 `webexapis.com` 的 `GET /v1/people/me` 查询自己的身份。从目标组织的员工账号取得 `orgId`。[Webex 机器人](https://developer.webex.com/messaging/docs/bots) · [Webex People API](https://developer.webex.com/messaging/docs/api/v1/people)
2. 将员工的 Webex Person ID 写入目录。成员查询结果必须是该组织内的员工账号。应用通过 `toPersonId` 投递到机器人与该员工的单聊。[查询个人信息](https://developer.webex.com/messaging/docs/api/v1/people/get-person-details) · [创建消息](https://developer.webex.com/messaging/docs/api/v1/messages/create-a-message)

## WhatsApp Business

1. 在 WhatsApp Business Account（WABA）下注册发送号码。为该账号分配专用系统用户，签发带 `whatsapp_business_management` 和 `whatsapp_business_messaging` 权限的令牌。从 WhatsApp Manager 分别取得 WABA ID 和发送号码的 Phone Number ID。配置该账号支持的 API 版本。[WhatsApp Business 平台](https://developers.facebook.com/documentation/business-messaging/whatsapp/overview) · [WhatsApp Business Management API](https://developers.facebook.com/docs/whatsapp/business-management-api/guides)
2. 征得员工同意后，在目录专用属性中填写该员工的 WhatsApp 号码，使用 E.164 格式，例如 `+12025550123`。启用前核对号码与本人一一对应，员工撤回同意时清空属性。[WhatsApp Business 消息政策](https://business.whatsapp.com/policy)
3. 在 WhatsApp Manager 中按通知场景申请 Utility 模板。填写已获批的模板名和语言代码。模板使用静态正文，可附静态文本页眉或页脚。账号操作用 `operation`，验证方式变更用 `security`，即将到期用 `expiry`，已过期用 `expired`，受控试发用 `test`。场景未配置模板时，应用跳过该场景的 WhatsApp 投递。[模板基本要求](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/overview)

应用访问 `graph.facebook.com`，先核对发送号码归属和模板审批状态，再将对应的 Utility 模板发给单个号码。请求只提交模板名和语言。需要提示员工后续操作时，请在模板正文中引导员工前往已知的账号自助服务门户。[模板 API](https://developers.facebook.com/docs/graph-api/reference/whats-app-business-account/message_templates) · [消息 API](https://developers.facebook.com/documentation/business-messaging/whatsapp/reference/whatsapp-business-phone-number/message-api)

## 配置和验证

将需要的渠道并入现有配置，替换示例中的标识。每个渠道使用独立的 LDAP 属性，并限制为目录管理员或受控同步程序可写。应用从员工的目录记录中读取唯一收件值，属性缺失、格式无效或包含多个值时跳过投递。

```yaml
notifications:
  office:
    lineworks:
      recipient_attribute: 'officeLineWorksUserId'
      domain_id: 10000001
      bot_id: 2000001
      client_id: 'example-client'
      service_account: 'notices@example.invalid'
      client_secret: '${SSPP_LINEWORKS_NOTICE_CLIENT_SECRET}'
      private_key_b64: '${SSPP_LINEWORKS_NOTICE_KEY_B64}'
    mattermost:
      recipient_attribute: 'officeMattermostUserId'
      server_url: 'https://mattermost.example.invalid'
      team_id: 'aaaaaaaaaaaaaaaaaaaaaaaaaa'
      bot_user_id: 'bbbbbbbbbbbbbbbbbbbbbbbbbb'
      bot_token: '${SSPP_MATTERMOST_BOT_TOKEN}'
    webex:
      recipient_attribute: 'officeWebexPersonId'
      org_id: 'example-webex-organization-id'
      bot_person_id: 'example-webex-bot-person-id'
      bot_token: '${SSPP_WEBEX_BOT_TOKEN}'
    whatsapp:
      recipient_attribute: 'officeWhatsAppNumber'
      waba_id: '100000000000001'
      phone_number_id: '100000000000002'
      api_version: 'v27.0'
      access_token: '${SSPP_WHATSAPP_NOTICE_ACCESS_TOKEN}'
      templates:
        operation: {name: ssp_account_operation, language: en_US}
        security: {name: ssp_verification_method_changed, language: en_US}
        expiry: {name: ssp_password_expiring, language: en_US}
        expired: {name: ssp_password_expired, language: en_US}
        test: {name: ssp_notification_test, language: en_US}
    operations:
      enabled: true
    expiry:
      enabled: true
```

- 多目录部署将各渠道配置放在 `realms.<域名>.notifications.office`，操作通知与到期提醒的开关仍放在顶层 `notifications.office`。开关对应所有已配置的办公渠道。停用某域内的单个渠道时，清空该渠道的 `recipient_attribute`。
- 通过环境变量或配置中心的凭据编辑器向应用和通知任务进程提供密钥。更换接入地址、组织或应用时，在同一次修改中更新已绑定的凭据，再核对目录中的收件属性。[原文件模式](file-config.md) · [托管配置](managed-config.md)
- 将渠道标识加入 `notifications.testing.accounts` 中获准的账号，再从通知中心发送一条受控测试消息。由测试账号的使用者在自己的单聊中确认收到消息。正式调度前先预演，核对候选员工和渠道。[通知中心与投递记录](notifications.md#通知中心与投递记录)

「渠道已受理」表示平台接受了请求。发送超时、回执不完整或 WhatsApp 暂缓投递时，结果可能仍不明确。再次发送前，先在平台侧确认状态。[通知配置与验证](notifications.md)
