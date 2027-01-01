# 接入 Slack 与 LINE WORKS 登录

**简体中文** · [English](en/workplace-signin.md) · [文档首页](README.md)

Slack 和 LINE WORKS 可作为员工端登录入口。应用先验证提供商签发的身份，再按目录中预先登记的绑定定位员工账号。登录只请求 `openid`。审批消息使用独立的应用凭据和配置。[办公平台审批消息](workplace-approvals.md)

## 准备目录绑定

为计划接入的提供商创建专用 LDAP 属性，例如 `ssppSlackIdentity` 和 `ssppLineWorksIdentity`。由目录管理员根据平台身份记录填写绑定值。目录服务账号需要读取该属性，员工不能自行修改。在同一目录域的搜索范围内，每个绑定值只能出现在一个目录对象上，即使该对象位于员工登录范围之外也需要排查。每个账号的绑定属性只填一个值，保留原始标识的大小写。应用只接受该属性的完全匹配，再按现有 OU、组范围和账号状态规则核对员工。[目录权限](directory.md)

将 `oauth.home_url` 设为员工实际访问的 HTTPS 来源，使用非默认端口时保留端口。在提供商后台登记完整回调 URL。回调在单目录域中也必须包含 `entry`。下表使用默认回调路径。

| 登录入口 | 员工入口 | 回调 URL |
| --- | --- | --- |
| Slack | `https://pwd.example.com/auth?provider=slack&next=serviceCenter` | `https://pwd.example.com/resetPassword?entry=default.slack` |
| LINE WORKS | `https://pwd.example.com/auth?provider=lineworks&next=serviceCenter` | `https://pwd.example.com/resetPassword?entry=default.lineworks` |

多目录域部署在员工入口加 `realm`，如 `/auth?provider=slack&realm=east&next=serviceCenter`，回调使用 `entry=east.slack`。使用 `/unlockAccount` 路径时，在平台后台登记实际回调。新增入口前检查其他已启用提供商的回调变更。[登记可信域名和回调](platform-integration.md#登记可信域名和回调)

## 接入 Slack

为目标工作区创建 Slack 登录应用。在 **OAuth & Permissions** 添加完整的 Redirect URL 和用户权限 `openid`，开启 PKCE。记录 **Basic Information** 中的 Client ID 和 Client Secret，并核对目标工作区的 ID。使用清单创建应用时，PKCE 对应 `oauth_config.pkce_enabled: true`。[Sign in with Slack](https://docs.slack.dev/authentication/sign-in-with-slack/) · [启用 Slack PKCE](https://docs.slack.dev/authentication/using-pkce/)

在目录绑定属性中填写 `slack:<工作区 ID>:<签名 sub>`，例如 `slack:T0123ABCD:U0123ABCD`。由管理员核对成员在目标工作区的标识，使用 Slack 登录 ID Token 的 `sub`。应用校验 RS256 签名、签发者、客户端、令牌时效、会话 nonce 和签名中的 `https://slack.com/team_id`，并用 S256 PKCE 交换授权码。[Slack ID Token 与工作区声明](https://docs.slack.dev/reference/methods/openid.connect.token/) · [Slack 工作区与成员标识](https://docs.slack.dev/enterprise/)

```yaml
auth:
  providers: [slack]

oauth:
  home_url: 'https://pwd.example.com'

oauth_providers:
  slack:
    workspace_id: '${SLACK_SIGNIN_WORKSPACE_ID}'
    client_id: '${SLACK_SIGNIN_CLIENT_ID}'
    client_secret: '${SLACK_SIGNIN_CLIENT_SECRET}'
    directory_attribute: '${SLACK_SIGNIN_DIRECTORY_ATTRIBUTE}'
```

## 接入 LINE WORKS

在目标租户的 LINE WORKS Developer Console 创建用于网页用户认证的机密应用，设置 Redirect URL 和 OAuth Scope `openid`。取得 Client ID、Client Secret，向租户管理员确认 Tenant ID。Tenant ID 用于查询该租户的发现文档和公钥。请为本服务使用一个租户下的独立应用，限制允许登录的成员。[LINE WORKS 用户认证](https://developers.worksmobile.com/en/docs/auth-oauth) · [LINE WORKS 租户与域](https://developers.worksmobile.com/en/docs/appendix)

在目录绑定属性中填写 `lineworks:<租户 ID>:<签名 sub>`，例如 `lineworks:1234567:9012345678`。`sub` 是签名 ID Token 中的 LINE WORKS 成员标识。普通网页授权的公开接口未声明 PKCE 参数。这个入口使用机密客户端授权码流程，只接受令牌端点返回的 ID Token，要求其中的 nonce 与发起认证时的一次性浏览器会话一致。应用用固定租户的签名公钥检查 RS256 签名，同时检查签发者、客户端和令牌时效。访问令牌与刷新令牌不会参与账户匹配。[LINE WORKS ID Token](https://developers.worksmobile.com/en/docs/auth-oidc) · [机密 OIDC 客户端的 nonce 验证](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.5.3.2)

```yaml
auth:
  providers: [lineworks]

oauth:
  home_url: 'https://pwd.example.com'

oauth_providers:
  lineworks:
    tenant_id: '${LINEWORKS_SIGNIN_TENANT_ID}'
    client_id: '${LINEWORKS_SIGNIN_CLIENT_ID}'
    client_secret: '${LINEWORKS_SIGNIN_CLIENT_SECRET}'
    directory_attribute: '${LINEWORKS_SIGNIN_DIRECTORY_ATTRIBUTE}'
```

## 启用与验收

1. 设置示例中的环境变量，并填入目录管理员准备的属性名。已有登录入口时，将 `slack` 或 `lineworks` 追加到启用列表。多目录域在目标域的 `providers` 启用，并在同一域的 `oauth_providers` 配置应用。
2. 原文件模式直接编辑 `config.yaml`。数据库托管模式可在配置中心添加所需配置段，在同一草稿填写应用标识、绑定属性和密钥，核对回调后发布并重启。首次安装向导从部署环境读取示例中的变量。[原文件模式](file-config.md) · [配置中心](managed-config.md) · [首次安装向导](setup.md)
3. 上线前在测试工作区或测试租户登记实际回调，使用获准的测试成员从员工入口发起授权，在同一浏览器会话完成回调。确认服务中心中的账号与目录绑定一致。再验证无绑定、重复绑定和未授权工作区或租户的请求都会被拒绝。当前实现已通过离线流程测试，真实 Slack 工作区和 LINE WORKS 租户仍需完成上述验收。
