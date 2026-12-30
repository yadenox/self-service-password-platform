# 接入 OpenID Connect

OIDC 是可选认证入口。使用纯 Web 时，可由应用直接验证目录账号密码，并按配置提供独立恢复。需要统一登录时，在已有身份提供商中创建机密 Web 应用，启用授权码流程、PKCE `S256` 和 `RS256` 签名。应用请求 `openid email`。只向有权使用密码自助服务的员工开放该客户端，并在身份提供商中撤销离职或停用员工的访问权限。[员工入口](employee.md) · [独立恢复](recovery.md)

## 登记回调

回调地址由 `oauth.home_url`、`oauth.redirect_url_prefix` 和固定参数 `entry` 组成。在身份提供商后台登记完整地址。在单目录域使用 `default`，在多目录域使用该域的配置键名。使用默认回调路径时，可按下表填写。

| 入口 | 回调地址 |
| --- | --- |
| 单目录域 | `https://pwd.example.com/resetPassword?entry=default.oidc` |
| 名为 `employees` 的目录域 | `https://pwd.example.com/resetPassword?entry=employees.oidc` |

员工从门户选择企业单点登录。需要为某个目录域提供直接入口时，可链接到 `/auth/oidc?realm=employees&next=serviceCenter`。认证成功后，应用按发起请求时保存的会话域签发短期本地授权。[多目录域](realms.md)

## 目录管理员使用单点登录

默认情况下，OIDC 仅供员工使用。要允许目录管理员通过单点登录进入管理台，先核对本组织的签发者、客户端、邮箱域和租户限制，并为目录用户或组授予管理角色。在配置中心进入对应组织的 OIDC 设置，开启「允许通过 OIDC 验证目录管理员身份」，保存草稿、发布并重启。部署 YAML 对应字段为 `oauth_providers.oidc.console_login`，多组织部署按域设置。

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

### 使用单独部署的 Dex

可以将 Dex 作为本应用的 OIDC 提供商。Dex 由部署方独立安装，配置其 `issuer`、认证连接器和存储。Docker Compose 部署指南提供本应用和反向代理的部署路径，Dex 使用其自己的配置和发布流程。[Dex 配置](https://dexidp.io/docs/configuration/)

在 Dex 的 `staticClients` 中为本应用登记客户端 ID、密钥和完整回调。应用侧的 `issuer`、`client_id`、`client_secret` 使用相同值。Dex 连接 LDAP 时，配置经过证书验证的 TLS 连接及企业邮箱映射，再核对返回的已验证邮箱和实际目录账号。[Dex 客户端配置](https://dexidp.io/docs/guides/using-dex/#configuring-your-app) · [Dex LDAP 连接器](https://dexidp.io/docs/connectors/ldap/)

## 私有 CA 和后端直连

身份提供商使用私有 CA 时，将 PEM 格式的 CA 文件挂载到应用容器，并在相应的 `oidc` 小节填写 `ca_certs_file`。路径可以是绝对路径，也可以相对于应用根目录。此文件用于 Discovery、令牌、JWKS 和 UserInfo 请求。应用启动时会检查文件能否作为 CA 证书加载，省略该项则沿用默认信任配置。

应用容器无法通过公开地址访问发行者时，可设置 `backchannel_origin`，例如 `https://sspp-proxy:8443`。该配置只接受包含主机名和可选端口的 HTTPS 来源。启用后，发现文档里的令牌、JWKS 和 UserInfo 端点必须与公开 `issuer` 同源。应用直连后端来源时保留路径、查询参数和公开地址的 HTTP `Host`。TLS 校验使用后端主机名，服务证书的 SAN 须覆盖这一名称。浏览器授权地址、回调地址和 ID Token 发行者仍使用公开值。

## 核对登录与身份

应用检查 ID Token 的签名、发行者、受众、有效期和 `nonce`。邮箱必须已验证，且域名须完整匹配 `allowed_email_domains` 中的一项。ID Token 缺少邮箱声明时，应用可从 Discovery 提供的 UserInfo 端点读取，并核对该响应与 ID Token 的 `sub`。应用以邮箱前缀查找唯一目录账号，再复核同一对象的完整 `mail`。[OIDC Core 授权码流程](https://openid.net/specs/openid-connect-core-1_0.html#CodeFlowAuth)

认证失败时，先核对客户端回调、发行者和企业邮箱域名。如果令牌交换失败，检查客户端认证方式、CA 信任和服务证书。使用后端直连时，再确认 Discovery 返回的端点来源与后端连接使用的主机名。邮箱已验证但无法定位账号时，核对目录搜索范围及该员工的 `mail`。[目录权限](directory.md)
