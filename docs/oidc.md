# 接入 OpenID Connect

**简体中文** · [English](en/oidc.md) · [文档首页](README.md)

本页的通用 OpenID Connect 设置适用于 `oidc` 提供商。使用纯 Web 时，可由应用直接验证目录账号密码，并按配置提供独立恢复。需要统一登录时，在已有身份提供商中创建机密 Web 应用，启用授权码流程、PKCE `S256` 和 `RS256` 签名。通用 `oidc` 请求 `openid email`。只向有权使用密码自助服务的员工开放该客户端，并在身份提供商中撤销离职或停用员工的访问权限。Microsoft Entra ID 可使用本页的专用 `entra` 提供商。[员工入口](employee.md) · [独立恢复](recovery.md) · [Microsoft Entra ID](#microsoft-entra-id)

## 登记回调

回调地址由 `oauth.home_url`、`oauth.redirect_url_prefix` 和固定参数 `entry` 组成。在身份提供商后台登记完整地址。在单目录域使用 `default`，在多目录域使用该域的配置键名。使用默认回调路径时，可按下表填写。

| 入口 | 回调地址 |
| --- | --- |
| 单目录域 | `https://pwd.example.com/resetPassword?entry=default.oidc` |
| 名为 `employees` 的目录域 | `https://pwd.example.com/resetPassword?entry=employees.oidc` |

员工从门户选择企业单点登录。需要为某个目录域提供直接入口时，可链接到 `/auth/oidc?realm=employees&next=serviceCenter`。认证成功后，应用按发起请求时保存的会话域签发短期本地授权。[多目录域](realms.md)

## 目录管理员使用单点登录

默认情况下，OIDC 仅供员工使用。要允许目录管理员通过单点登录进入管理台，先核对本组织的签发者、客户端、邮箱域和租户限制，并为目录用户或组授予管理角色。将 `oauth_providers.oidc.console_login` 设为 `true`，多组织部署按域设置。原文件模式直接编辑并应用 YAML。使用托管配置时，在对应组织的 OIDC 设置开启「允许通过 OIDC 验证目录管理员身份」，保存草稿、发布并重启。[原文件模式](file-config.md) · [托管配置](managed-config.md)

开启后重新发起单点登录。已验证的邮箱须匹配目录账号，并且目录角色仍然有效。进入「管理控制台」时还要完成独立的管理台多因素验证。切换 OIDC 应用、撤销角色或关闭该选项后，请重新核对管理入口。保留可用的本地管理员作为应急入口。

## 填写应用配置

以下为单目录域配置。多目录域部署将 `oidc` 小节放在对应的 `realms.<域名>.oauth_providers` 下，并在该域的 `providers` 中启用 `oidc`。

```yaml
auth:
  providers: ['oidc']
  directory_login: true  # 同时允许企业账号密码登录。仅使用单点登录时设为 false。

oauth:
  home_url: 'https://pwd.example.com'

oauth_providers:
  oidc:
    issuer: 'https://id.example.com/realms/employees'
    client_id: 'password-self-service'
    client_secret: '${OIDC_CLIENT_SECRET}'
    allowed_email_domains: ['example.com']
```

`issuer` 须与 Discovery 文档发布的值一致。应用从发行者的 `/.well-known/openid-configuration` 读取授权端点、令牌端点和 JWKS 地址。默认以 `client_secret_basic` 认证客户端。提供商要求将客户端凭证放入令牌请求正文时，设 `token_endpoint_auth_method` 为 `client_secret_post`。如果要限定 ID Token 的租户声明，同时填写 `tenant_claim` 和 `tenant_value`，声明值须逐字匹配。[OIDC Discovery 规范](https://openid.net/specs/openid-connect-discovery-1_0.html)

## 按身份提供商接入

以下设置根据当前应用实现和提供商文档整理。上线前，请在实际租户或目录域用获准的员工账号完成验收。

### Microsoft Entra ID

微软公有云中的单租户员工登录可使用专用 `entra` 提供商。应用通过该租户的 v2.0 端点请求 `openid profile`，使用已验证 ID Token 中的 `tid` 和 `oid` 组合匹配目录账号。该入口只授予员工访问权限。密码操作仍按目录域策略通过 AD 或 OpenLDAP 执行，Entra 应用的授权范围限于登录所需声明。[Entra ID Token 声明](https://learn.microsoft.com/en-us/entra/identity-platform/id-token-claims-reference) · [声明校验](https://learn.microsoft.com/en-us/entra/identity-platform/claims-validation)

1. 在 Entra 注册仅供本组织账号使用的 Web 应用，创建客户端密钥。在企业应用中将 **需要分配** 设为 **是**，并分配给获准使用密码自助服务的员工或组。[应用分配](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/assign-user-or-group-access-portal)
2. 登记包含 `entry` 的完整 HTTPS 回调地址。使用默认回调路径时，单目录域为 `https://pwd.example.com/resetPassword?entry=default.entra`，命名目录域（例如 `employees`）为 `https://pwd.example.com/resetPassword?entry=employees.entra`。[回调地址限制](https://learn.microsoft.com/en-us/entra/identity-platform/reply-url#query-parameter-support-in-redirect-uris)
3. 由目录管理员维护专用属性（下例用 `entraAccountKey`），每个员工填写一个小写的 `tenant-guid:object-guid` 值，例如 `11111111-1111-1111-1111-111111111111:22222222-2222-2222-2222-222222222222`。该值须在本域主目录的 `ldap.base_dn` 下唯一。为应用的目录服务账号授予该属性的读权限，由目录管理员或受控同步服务写入。Teams 个人通知使用单独的收件属性，只填写对象 ID。[Teams 收件属性](global-channels.md#microsoft-teams)

单目录域示例。多目录域将 `entra` 小节放入 `realms.<域名>.oauth_providers`，并在对应域的 `providers` 列表中加入 `entra`。

```yaml
auth:
  providers: ['entra']
  directory_login: true

oauth:
  home_url: 'https://pwd.example.com'

oauth_providers:
  entra:
    tenant_id: '11111111-1111-1111-1111-111111111111'
    client_id: '33333333-3333-3333-3333-333333333333'
    client_secret: '${ENTRA_CLIENT_SECRET}'
    directory_attribute: 'entraAccountKey'
```

上线前先运行部署预检，在「应用集成」核对真实回调，再从 `/auth?provider=entra&next=serviceCenter` 发起测试。多目录域在入口加 `realm=employees` 等域名。用已分配的受控员工账号确认服务中心显示预期的目录身份，再核对未分配、跨租户、缺少映射或有重复映射的账号均无法进入。管理控制台仍使用独立的管理认证。部署和验证时将密钥与令牌留在受控环境中。[部署预检](doctor.md) · [应用集成](platform-integration.md#在控制台核对应用集成)

通用 `oidc` 继续使用 `email` 和布尔值 `email_verified: true` 匹配目录账号。若部署通过受信的 OIDC 代理接入 Entra，须由代理验证用户与租户，并独立核对企业邮箱归属后签发这两个声明。直连 `entra` 的目录映射只使用签名令牌中的 `tid` 和 `oid`。[Entra 可选声明](https://learn.microsoft.com/en-us/entra/identity-platform/optional-claims-reference)

### Google Workspace

在组织所属的 Google Cloud 项目中创建 Web 应用 OAuth 客户端，受众设为 **Internal**，登记完整回调。`issuer` 填 `https://accounts.google.com`。企业接入时，将 `tenant_claim` 设为 `hd`，并在 `tenant_value` 填写 ID Token 返回的 Workspace 托管域。`allowed_email_domains` 仍须填写允许匹配目录账号的完整邮箱域。登录时须同时满足托管域、邮箱验证状态和目录映射。[创建 Web 客户端](https://developers.google.com/identity/openid-connect/openid-connect) · [Google OIDC 参考](https://developers.google.com/identity/openid-connect/reference) · [配置应用受众](https://support.google.com/cloud/answer/15549945?hl=en)

### Okta

创建 OIDC Web 应用，选择授权码流程，登记完整回调，并将应用分配给允许使用的员工。组织授权服务器的 `issuer` 通常为 `https://<your-okta-domain>`。使用自定义授权服务器时，填 Discovery 中的 `https://<your-okta-domain>/oauth2/<authorization-server-id>`。令牌端点认证方式须与客户端配置一致，例如 `client_secret_basic`。用实际授权码流程核对主邮箱。邮箱声明可能来自 UserInfo，需要确认 `sub` 与 ID Token 一致，并返回 `email` 及布尔值 `email_verified: true`。[Okta 授权码流程](https://developer.okta.com/docs/guides/implement-grant-type/authcode/main/) · [授权服务器](https://developer.okta.com/docs/concepts/auth-servers/) · [OIDC 声明](https://developer.okta.com/docs/api/openapi/okta-oauth/guides/overview)

### Keycloak

使用公开的 Realm 签发地址，例如 `https://id.example.com/realms/employees`。创建 OIDC 客户端，启用 **Client authentication** 和 **Standard Flow**，设置 PKCE `S256`，登记完整回调，并核对 ID Token 签名算法为 `RS256`。客户端使用 **Client ID and Secret** 时，可按实际配置选择 Basic 或 POST。核对 `email` 客户端范围中的邮箱映射。需要在 Keycloak 验证邮箱时，配置邮件发送并启用该 Realm 的 **Verify Email**。如果 Discovery 声明支持回调 `iss`，浏览器回调必须保留该参数，值须与公开 `issuer` 一致。[Keycloak OIDC 端点](https://www.keycloak.org/securing-apps/oidc-layers) · [客户端和邮箱设置](https://www.keycloak.org/docs/latest/server_admin/) · [回调签发者说明](https://www.keycloak.org/docs/26.3.5/upgrading/)

### 使用单独部署的 Dex

可以将 Dex 作为本应用的 OIDC 提供商。Dex 由部署方独立安装，配置其 `issuer`、认证连接器和存储。Docker Compose 部署指南提供本应用和反向代理的部署路径，Dex 使用其自己的配置和发布流程。[Dex 配置](https://dexidp.io/docs/configuration/)

在 Dex 的 `staticClients` 中为本应用登记客户端 ID、密钥和完整回调。应用侧的 `issuer`、`client_id`、`client_secret` 使用相同值。Dex 连接 LDAP 时，配置经过证书验证的 TLS 连接及企业邮箱映射，再核对返回的已验证邮箱和实际目录账号。[Dex 客户端配置](https://dexidp.io/docs/guides/using-dex/#configuring-your-app) · [Dex LDAP 连接器](https://dexidp.io/docs/connectors/ldap/)

## 私有 CA 和后端直连

身份提供商使用私有 CA 时，将 PEM 格式的 CA 文件挂载到应用容器，并在相应的 `oidc` 小节填写 `ca_certs_file`。路径可以是绝对路径，也可以相对于应用根目录。此文件用于 Discovery、令牌、JWKS 和 UserInfo 请求。应用启动时会检查文件能否作为 CA 证书加载，省略该项则沿用默认信任配置。

应用容器无法通过公开地址访问发行者时，可设置 `backchannel_origin`，例如 `https://sspp-proxy:8443`。该配置只接受包含主机名和可选端口的 HTTPS 来源。启用后，发现文档里的令牌、JWKS 和 UserInfo 端点必须与公开 `issuer` 同源。应用直连后端来源时保留路径、查询参数和公开地址的 HTTP `Host`。TLS 校验使用后端主机名，服务证书的 SAN 须覆盖这一名称。浏览器授权地址、回调地址和 ID Token 发行者仍使用公开值。

## 核对登录与身份

1. 从应用运行环境核对 Discovery。发现文档和配置的 `issuer` 须与 ID Token 的 `iss` 一致。核对元数据支持 `code` 和 `RS256`，以及配置的令牌端点认证方式。若元数据列出了 PKCE 方法，其中必须包含 `S256`。应用始终使用 `S256`，浏览器授权响应使用查询参数模式。
2. 在「应用集成」复制实际回调地址并在提供商后台登记。通过员工入口发起一次全新的登录。若授权或换取令牌失败，检查完整回调、客户端、认证方式、CA 信任和服务证书。使用后端直连时，再核对 Discovery 端点来源和后端证书的主机名。Google 和 Entra 的公开端点可能分属不同来源，此时不要配置 `backchannel_origin`。[应用集成](platform-integration.md)
3. 在受控环境核对返回的声明，避免将令牌或密钥写入日志、工单或在线解码工具。应用验证 ID Token 的签名、发行者、时间和 `nonce`。`aud` 只能包含当前的客户端 ID，若含 `azp`，其值也须与客户端 ID 一致。`email` 域名须完整匹配 `allowed_email_domains`。缺少 `email` 或 `email_verified` 时，应用可以使用 Bearer Access Token 向 Discovery 指定的 UserInfo 查询，要求 `sub` 相同且已有邮箱声明一致。最终 `email_verified` 必须是 JSON 布尔值 `true`。[OIDC Core 授权码流程](https://openid.net/specs/openid-connect-core-1_0.html#CodeFlowAuth)
4. 用获准账号确认登录后显示的是预期目录身份。应用用邮箱前缀查找唯一且符合范围规则的目录账号，再以不区分大小写的方式核对同一对象的完整 `mail`。例如，`alice.smith@example.com` 需要匹配登录名 `alice.smith`。如果实际登录名是 `asmith`，即使目录保存了相同邮箱也无法匹配。核对员工搜索范围和 `mail`，并验证未获授权的账号无法进入。[目录权限](directory.md)
