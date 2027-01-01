# 在 Teams 和 Slack 接收审批提醒

**简体中文** · [English](en/workplace-approvals.md) · [文档首页](README.md)

员工提交新的密码重置或账号解锁申请后，系统可向指定审批员的 Teams 或 Slack 私聊发送卡片。审批员点击「打开审批请求」，在管理控制台查看申请并作出决定。卡片仅包含提醒和管理台链接，登录、MFA、审批角色和操作校验均由管理控制台执行。[密码操作审批](approvals.md) · [配置审批员](console.md#配置审批员)

## 准备审批员和办公账号

1. 启用需要审批的目录域和操作，配置可访问的 HTTPS 地址 `oauth.home_url`，并确认审批员能完成管理控制台 MFA。
2. 为每位审批员授予该域的 `approver` 角色。目录管理员须完成首次控制台登录。本地审批员须绑定同一域的本人目录账号。填写通知名单时使用审批员的目录登录名。
3. 由目录管理员在各审批员的目录对象上填写专用收件属性。Slack 使用同一工作区里的成员 ID，Teams 使用同一 Entra 租户里的用户对象 ID。每个属性只填写一个值，并在该目录域中保持唯一。限制目录写权限，防止员工修改自己的收件属性。

## 安装 Slack 应用

在 Slack 应用管理页面选择 **Create New App → From a manifest**，选择审批员所在工作区，导入以下 YAML。安装完成后，在 **OAuth & Permissions** 获取 Bot User OAuth Token。将令牌和工作区 ID 配在 `notifications.office.slack`。审批员可从 Slack 的应用列表打开 **Password approvals → Messages** 查看与机器人的私聊。Slack 登录使用独立的 OIDC 配置。[Slack 应用清单](https://docs.slack.dev/reference/app-manifest/) · [Slack 登录](workplace-signin.md#接入-slack)

```yaml
display_information:
  name: Password approvals
  description: Private alerts linking to your password management console
features:
  bot_user:
    display_name: Password approvals
  app_home:
    home_tab_enabled: false
    messages_tab_enabled: true
    messages_tab_read_only_enabled: true
oauth_config:
  scopes:
    bot:
      - chat:write
      - im:write
      - users:read
```

机器人先核对当前工作区和成员，再打开一对一私聊。Slack 卡片使用内置链接打开管理台，应用清单中无需开启事件订阅或 Interactivity。[Slack 私聊接口](https://docs.slack.dev/reference/methods/conversations.open/) · [发送 Slack 消息](https://docs.slack.dev/reference/methods/chat.postMessage/)

## 安装 Teams 应用

创建或选择单租户 Azure Bot，启用 Microsoft Teams 渠道。使用其 Microsoft App ID、租户 ID 和客户端密钥配置 `notifications.office.teams`。生成 Teams 应用包时，用 `--bot-id` 指定该机器人。若自行维护清单，为机器人启用 `personal` 范围和 `isNotificationOnly`，并将 `oauth.home_url` 的主机名加入 `validDomains`。在审批员的 Teams 个人范围内安装应用后，审批员可从应用的聊天入口查看卡片。[生成 Teams 个人应用包](teams-app.md) · [Teams Bot 清单](https://learn.microsoft.com/microsoft-365/extensibility/schema/root-bots) · [Teams 主动消息](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/conversations/send-proactive-messages) · [Teams 卡片操作](https://learn.microsoft.com/en-us/microsoftteams/platform/task-modules-and-cards/cards/cards-actions)

## 启用并核对提醒

在部署 YAML 的相应位置合并以下字段。未配置命名目录域时使用顶层 `notifications`。命名目录域单独在 `realms.<realm>.notifications` 配置渠道、名单和办公凭据。每个域可列出最多三位审批员。渠道可选 Slack、Teams 或两者；将 `channels` 设为空列表即可关闭提醒。

```yaml
notifications:
  approvals:
    channels: [slack, teams]
    reviewers: [helpdesk-reviewer]
  office:
    slack:
      recipient_attribute: officeSlackMemberId
      workspace_id: T0123456789
      bot_token: '${SSPP_SLACK_BOT_TOKEN}'
    teams:
      recipient_attribute: officeTeamsObjectId
      tenant_id: '11111111-1111-1111-1111-111111111111'
      app_id: '22222222-2222-2222-2222-222222222222'
      client_secret: '${SSPP_TEAMS_CLIENT_SECRET}'
```

部署环境中的 `SSPP_NOTIFICATION_LANGUAGE` 控制卡片文案，控制台界面语言可独立切换。此功能不要求开启密码操作通知或到期提醒。

在测试目录域用受控员工账号提交一条申请。确认只有名单中的同域有效审批员收到卡片，消息中没有申请人资料。未登录时先进入管理台并完成 MFA，再打开卡片链接。若管理台当前选中其他目录域，先切换到申请所属域。核对管理台只显示链接对应的申请。审批操作仍从管理台提交。

审批请求保存后才尝试发送。目录身份、角色或个人地址核对失败时会跳过投递。平台不可用、队列已满或申请已结束时，审批员仍可在管理台处理有效申请。提醒不会自动重发，也不会因员工重复提交同一条有效申请而重复发送。
