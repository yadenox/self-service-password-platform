# 部署 Microsoft Teams 员工应用

**简体中文** · [English](en/teams-app.md) · [文档首页](README.md)

Teams 个人标签页提供员工服务中心入口。员工点「在浏览器中打开」后，通过 Microsoft Entra ID 完成登录，随后在浏览器中办理账号操作。浏览器或 Microsoft Entra ID 可能复用已有登录会话，实际是否需要重新验证取决于组织策略。Teams 内的页面只提供入口，登录和密码操作都在顶层浏览器中运行。[Teams 标签页要求](https://learn.microsoft.com/en-us/microsoftteams/platform/tabs/how-to/tab-requirements)

## 准备入口

1. 按 [Microsoft Entra ID 接入](oidc.md#microsoft-entra-id) 配置 `entra` 员工入口，登记完整 HTTPS 回调，并给获准员工绑定专用目录属性。先在普通浏览器完成一次登录。
2. 从拟使用 Teams 的网络打开 `https://pwd.example.com/integrations/teams/`。多目录域时加 `?realm=employees`，其中 `employees` 是启用了 `entra` 的目录域键名。确认链接可打开 Entra 登录。Teams 客户端也须能访问入口地址，并信任该站点的 HTTPS 证书。
3. 确认反向代理只对启动页保留应用返回的 `Content-Security-Policy`。如代理为所有页面统一添加了 `X-Frame-Options: DENY` 或更严格的 `frame-ancestors`，仅对 `/integrations/teams/` 调整额外的响应头。登录、回调、管理台及其他业务路径继续使用原有防护。[Teams 标签页内容页](https://learn.microsoft.com/en-us/microsoftteams/platform/tabs/how-to/create-tab-pages/content-page?tabs=teamsjs-v2)

## 生成并安装应用包

在项目或 Linux 安装包根目录生成 ZIP。为同一个 Teams 应用保留 `--app-id`，更新时增加 `--version` 并使用新的输出文件。将示例域名、开发者名称和政策链接替换为本组织的信息。

```bash
# 生成组织应用目录可上传的 Teams 个人应用包。
python3 deploy/teams/build_app.py \
  --origin https://pwd.example.com \
  --app-id 11111111-1111-4111-8111-111111111111 \
  --developer-name 'Example IT' \
  --privacy-url https://example.com/privacy \
  --terms-url https://example.com/terms \
  --output ./sspp-teams.zip
```

多目录域加 `--realm employees`。默认应用目录文案为英文，中文应用包可加 `--language zh-hans`。ZIP 内含 `manifest.json`、彩色图标及轮廓图标，授权回调和应用密钥仍由服务端配置。把 ZIP 上传到组织 Teams 应用目录，先向测试人员分配个人安装权限。允许自定义应用上传的测试账号也可从 **Apps → Manage your apps → Upload an app** 上传验证。[Teams 应用包](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/build-and-test/apps-package) · [上传自定义应用](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/deploy-and-publish/apps-upload)

## 添加个人通知或审批入口

已配置 `teams` 通知渠道时，在生成命令加 `--bot-id <Bot App ID>`，使用通知渠道所配置的 Azure Bot 的 Microsoft App ID。员工需要在个人范围安装这个包含通知机器人的应用，才能接收个人消息。员工登录使用的 Entra Web 客户端和通知机器人凭据分别配置。[Teams 通知渠道](global-channels.md#microsoft-teams) · [主动消息安装条件](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/bots/bot-conversations/bots-conv-proactive)

审批提醒中的链接打开本服务的管理控制台。用户仍需具备相应目录域的审批权限，并完成管理台登录和多因素验证。首次打开链接若跳到登录页，完成登录并切换到正确目录域后，再打开卡片中的同一链接。审批操作在管理控制台完成。[审批](approvals.md)

## 验收

1. 用获准测试员工在 Teams 打开个人应用。确认标签页只显示入口，点击后由浏览器打开本站，并进入组织的 Entra 登录。如果应用内按钮受 Teams 策略限制，使用标签页的浏览器打开功能。[Teams 外部链接权限](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/device-capabilities/native-device-permissions)
2. 登录后确认进入所选目录域的服务中心，显示预期账号。用未获准或未绑定的测试账号核对登录拒绝。保持 Teams 与应用浏览器会话的身份设置由组织 Entra 策略管理。
3. 若启用了个人机器人，用获准账号验证一条测试消息。若启用了审批提醒，核对卡片链接及授权结果，再扩大安装范围。[通知中心](notifications.md)
