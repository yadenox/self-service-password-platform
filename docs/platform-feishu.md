# 接入飞书

**简体中文** · [English](en/platform-feishu.md) · [文档首页](README.md)

将员工访问的 HTTPS 来源设为 `oauth.home_url`。本页使用 `https://pwd.example.com` 和默认回调路径 `/resetPassword`。用实际域名和端口替换示例，完整地址可在管理控制台「应用集成」核对。[入口和回调](platform-integration.md#配置入口和回调)

## 配置企业应用

在飞书开发者后台创建企业自建应用，从「凭证与基础信息」取得 App ID 和 App Secret。添加网页应用，并设置以下项目。[飞书开发者后台](https://open.feishu.cn/app)

| 飞书后台项目 | 要求 |
| --- | --- |
| 网页应用主页 | 桌面端和移动端都填写 `https://pwd.example.com/auth/feishu?next=serviceCenter`。多个目录域时，用 `?realm=east&next=serviceCenter` 指定目录域。 |
| 安全设置 → 重定向 URL | 必填，登记应用发起 OAuth 时使用的完整 URL，包含实际端口和固定的 `entry` 参数（如有）。 |
| H5 可信域名 | 仅接入本项目的标准网页重定向时可留空。若需同时登记，填站点来源 `https://pwd.example.com`，省略路径和查询参数。 |
| IP 白名单 | 若组织启用白名单，登记应用服务端请求飞书 API 时的实际出口 IP。经过 NAT 或 HTTP 代理时，使用飞书看到的出口。 |
| 应用可用范围与通讯录权限范围 | 分别覆盖要使用本服务的员工。应用可用范围决定员工能否打开应用，通讯录权限范围决定服务端能否读取该员工。 |

网页登录使用标准 OAuth 重定向，无需配置 H5 JSAPI、事件订阅或机器人。按需变更应用功能、权限和范围后，创建应用版本、提交审核并发布。[飞书网页登录与获取用户信息](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get)

| 部署方式 | 登记的重定向 URL 示例 |
| --- | --- |
| 单目录域只开启飞书 | `https://pwd.example.com/resetPassword` |
| 单目录域同时开启飞书和其他外部认证 | `https://pwd.example.com/resetPassword?entry=default.feishu` |
| 多目录域，飞书接入名为 `east` 的目录域 | `https://pwd.example.com/resetPassword?entry=east.feishu` |

如果当前部署使用 `/unlockAccount` 作为回调，替换示例中的路径。新增平台会使单目录域从单入口切换到多入口，应同步更新已启用平台的回调登记。[多目录域](realms.md)

## 应用权限和员工映射

应用先用网页登录的用户令牌获取 `open_id`，再用自建应用的租户令牌查询同一个通讯录成员。为应用授予通讯录基础只读权限 `contact:contact.base:readonly` 和在职信息只读权限 `contact:user.employee:readonly`。成员状态须明确返回 `is_activated: true`，并且 `is_frozen`、`is_resigned`、`is_exited` 和 `is_unjoin` 均为 `false`。[获取用户信息](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get) · [获取单个通讯录成员](https://open.feishu.cn/document/server-docs/contact-v3/user/get)

用 `oauth.user_identifier_mapping.feishu.primary` 选择匹配字段。默认的 `email` 需要 `contact:user.email:readonly`。飞书企业邮箱从网页登录返回为 `enterprise_email`，在本项目中可配置映射字段 `biz_mail`，需已开通飞书企业邮箱并授予相应在职信息权限。邮箱字段应由组织维护，确保域内唯一。应用按邮箱前缀定位目录登录名，并核对同一账号的完整 `mail`。只有在目录采用组织管理的工号或标识作为登录名时，才考虑映射到 `employee_no` 或 `user_id`，并按实际字段申请读取权限。未验证的联系电话或个人邮箱不适合作为映射依据。[映射规则](platform-integration.md#映射员工账号) · [飞书账户字段与权限](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get)

## 配置本项目

```yaml
auth:
  providers: [feishu]

oauth_providers:
  feishu:
    app_id: '${FEISHU_APP_ID}'
    app_secret: '${FEISHU_APP_SECRET}'

oauth:
  user_identifier_mapping:
    feishu:
      primary: email
      fallback: []
```

同一目录域接入多个平台时，将 `feishu` 追加到已有 `auth.providers`，保留其他平台的凭据和映射。多目录域将应用及映射写入对应的 `realms.<域名>`。使用[原文件模式](file-config.md)时，将上述凭据的环境变量引用直接填入 `config.yaml`。在旧版数据库托管模式下，从配置中心的主配置找到目标目录域的 `oauth_providers.feishu`，填写 App ID，在「更新凭据」填写 App Secret。已有凭据且应用未变时可留空。凭据齐全后启用飞书入口，发布并重启应用。[配置中心](managed-config.md)

## 验证接入

1. 在「应用集成」选中对应目录域，核对工作台主页和完整回调。系统管理员先测试应用能否获取租户令牌。
2. 从飞书工作台用获准的测试成员登录。在同一浏览器会话中完成网页回调，进入服务中心并核对显示的目录账号。
3. 回调地址被拒绝时，核对协议、域名、端口、路径和 `entry`。能获取租户令牌但员工无法登录时，核对已发布版本、应用可用范围、通讯录权限范围和成员状态。使用邮箱时，核对所选字段及 LDAP 完整邮箱。[日常检查](platform-integration.md#日常检查)

「测试连接」返回 `21001` 时，先核对应用所属组织，再到飞书开发者后台查看对应的请求日志。该业务码表示平台策略拒绝了租户令牌请求，具体原因仍需核实。需要联系飞书支持时，提供请求时间和后台日志 ID。

如需发密码到期提醒，另行启用自建应用的机器人能力并配置收件人。[飞书到期通知](notifications.md#飞书到期通知)

## 接入 Lark 国际版

在 Lark 国际版开发者后台创建企业自建应用，添加网页应用，并将应用可用范围和通讯录数据范围限定为需要使用密码自助服务的员工。这个接入使用独立的 `larksuite` 提供商，工作台主页填 `https://pwd.example.com/auth?provider=larksuite&next=serviceCenter`。多目录域时加上 `realm`，例如 `https://pwd.example.com/auth?provider=larksuite&realm=east&next=serviceCenter`。现有 `Lark/` 客户端自动识别仍沿用飞书规则，请通过这里的专用链接发起 Lark 登录。[Lark 开发者后台](https://open.larksuite.com/app) · [Lark 访问凭证指南](https://open.larksuite.com/document/server-docs/getting-started/api-access-token/app-access-token-development-guide)

将 `oauth.home_url` 设为员工实际使用的 HTTPS 来源。在 Lark「安全设置」登记完整的重定向 URL。单目录域使用 `https://pwd.example.com/resetPassword?entry=default.larksuite`。如果 Lark 接入名为 `east` 的目录域，使用 `https://pwd.example.com/resetPassword?entry=east.larksuite`。按实际配置填写端口和回调路径。即使只启用 Lark 一个入口，回调也需要 `entry`。员工须在同一浏览器会话中完成授权和回调。[登记可信域名和回调](platform-integration.md#登记可信域名和回调)

为应用身份开通通讯录基础只读权限 `contact:contact.base:readonly`、在职信息只读权限 `contact:user.employee:readonly` 和读取 User ID 的权限 `contact:user.employee_id:readonly`。网页授权只用于登录，不申请用户业务权限或离线访问权限。应用以授权码和 PKCE `S256` 从 Lark OAuth v3 端点获取用户令牌，核对 UserInfo 的 `tenant_key` 后，以自建应用的租户令牌查询相同 `open_id` 的通讯录成员。成员须已激活，冻结、离职、退出和未加入状态均须明确为否。[Lark 授权码接口](https://open.larksuite.com/document/common-capabilities/sso/api/obtain-oauth-code) · [Lark 通讯录 API](https://open.larksuite.com/document/server-docs/contact-v3/user/get)

使用由企业管理的通讯录 `user_id` 对应目录登录名。请先确认每个允许使用本服务的 `user_id` 与当前目录域的登录名一一对应，再开启 `trust_user_id_mapping`。应用以完整 `user_id` 检索目录，接受 1 至 64 位英文字母、数字、点、下划线和连字符。`tenant_key` 必须是从已知企业获取的租户标识。Lark 登录使用固定的目录映射，不配置邮箱、手机号或其他备用字段。[Lark 用户标识](https://open.larksuite.com/document/home/user-identity-introduction/introduction) · [Lark 租户标识说明](https://open.larksuite.com/document/server-docs/getting-started/terminology)

```yaml
auth:
  providers: [larksuite]

oauth:
  home_url: 'https://pwd.example.com'

oauth_providers:
  larksuite:
    app_id: '${LARKSUITE_APP_ID}'
    app_secret: '${LARKSUITE_APP_SECRET}'
    tenant_key: '${LARKSUITE_TENANT_KEY}'
    trust_user_id_mapping: true
```

保留已有的提供商和映射，只追加 `larksuite`。多目录域在目标域的 `providers` 列表启用，并将应用配置放在该域的 `oauth_providers`。原文件模式直接在 `config.yaml` 中填写凭据的环境变量引用。旧版数据库托管模式可从配置中心添加 Lark 配置段，在同一草稿填写 App ID、租户标识和密钥，核对回调后发布并重启。[原文件模式](file-config.md) · [配置中心](managed-config.md)

首次安装向导需要从部署环境读取示例中的三个变量。确认 User ID 映射后，再设置 `LARKSUITE_TRUST_USER_ID_MAPPING=true` 并选择 Lark。[首次安装向导](setup.md)

上线前，先在测试 Lark 租户发布自建应用，用允许范围内的测试员工从登记的主页完成授权。核对回调地址、服务中心显示的目录账号，并确认其他租户、停用成员和缺少目录映射的成员均无法获得授权。若 Lark 接口返回 `20049`，先暂停启用，核对测试应用的 App ID 和 Secret、完整的 HTTPS 回调地址，以及发起授权和接收回调是否使用同一浏览器会话。保留 PKCE `S256`，登录通过后再启用生产入口。本接入通过了离线流程测试，尚未在真实 Lark 租户中验证。
