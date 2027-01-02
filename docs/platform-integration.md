# 接入办公平台

**简体中文** · [English](en/platform-integration.md) · [文档首页](README.md)

钉钉、企业微信、飞书和 Lark 是可选认证入口。准备企业自建应用时，先确定可以使用服务的员工范围，再授予登录、成员状态查询及身份映射所需的数据权限。也可使用目录登录和独立恢复，或按指南接入企业 OIDC 与 Microsoft Entra ID。[员工入口](employee.md) · [独立恢复](recovery.md) · [通用 OIDC](oidc.md) · [Microsoft Entra ID](oidc.md#microsoft-entra-id)

## 配置入口和回调

### 准备部署和员工入口

使用员工实际访问的 HTTPS 来源设置 `oauth.home_url`，使用非默认端口时保留端口。开放相应的目录域和认证入口，在 `oauth_providers` 配置企业自建应用的凭据。多目录域使用各域的 `realms.<域名>.providers` 和 `realms.<域名>.oauth_providers`。凭据由部署环境提供。[Linux 安装包](linux-install.md) · [Docker Compose 部署](deployment.md)

单目录域只接一家时，在 `auth.providers` 中选择相应提供商。新增平台时，保留当前提供商及各自凭据和映射，将新提供商追加到列表。原来用旧式 `auth.provider` 接入一家时，改用非空的 `auth.providers` 后，把原提供商也写入列表。自定义适配器随应用镜像安装，平台 ID 和配置字段由适配器声明。[开发者接入说明](providers.md#oauth-提供商)

完成配置后先运行部署预检，通过实际 HTTPS 地址检查员工门户，再登记工作台主页和回调。[部署预检](doctor.md)

将 `app.landing_page` 设为 `index`，并保留 `app.auto_redirect_in_mobile: false`，普通浏览器和微信浏览器访问 `/` 会显示员工门户。启用了目录登录的域可直接分发 `/login`。办公平台工作台使用对应平台的专用主页，员工完成认证后进入服务中心。普通浏览器隐藏企业微信、飞书和钉钉按钮，仍可显示已启用的网页单点登录。识别出唯一的办公客户端时，页面只显示与它匹配的办公入口。客户端标识仅用于展示和导航，回调仍按该目录域启用的全部平台生成，身份验证流程不变。

| 用途 | 分发或登记的主页 |
| --- | --- |
| 普通 Web 门户 | `https://pwd.example.com/` |
| 企业微信自建应用 | `https://pwd.example.com/auth/wework?next=serviceCenter` |
| 钉钉 H5 微应用 | `https://pwd.example.com/auth/ding?next=serviceCenter` |
| 飞书网页应用 | `https://pwd.example.com/auth/feishu?next=serviceCenter` |
| Lark 国际版网页登录 | `https://pwd.example.com/auth?provider=larksuite&next=serviceCenter` |
| Microsoft Entra ID 员工登录 | `https://pwd.example.com/auth?provider=entra&next=serviceCenter` |
| 自定义 OAuth 入口，适配器 ID 以 `fifth` 为例 | `https://pwd.example.com/auth?provider=fifth&next=serviceCenter` |

使用多目录域时，在工作台地址中填写 `realm`，例如 `https://pwd.example.com/auth/wework?realm=east&next=serviceCenter`。确保该域已启用对应平台。员工需在发起授权的同一个浏览器会话中完成回调。[多目录域](realms.md)

企业微信、钉钉和飞书的专用主页省略 `next` 时，默认进入员工服务中心。直接访问通用 `/auth` 且省略 `next` 时，仍沿用回调路径对应的默认操作。分发办公入口或自定义 OAuth 地址时，可显式填写 `next=serviceCenter`。

默认开启 `app.auto_redirect_in_office_clients`。未登录时从企业微信、钉钉或飞书客户端访问根页，应用可识别客户端并进入对应平台的授权。多目录域需要明确选择目录域，或当前平台只在一个域启用。无法确定入口时，页面保留手动选择。已登录访问根页会保留现有授权，从工作台打开专用主页会重新核验身份。

希望关闭按办公平台客户端分流时，可将 `app.auto_redirect_in_office_clients` 设为 `false`。公共首页仍按 `app.landing_page` 和 `app.auto_redirect_in_mobile` 处理。由首页自动发起的授权使用 `next=serviceCenter`，认证成功后打开服务中心。平台回调继续使用登记的 `oauth.redirect_url_prefix`。专用工作台主页仍可直接发起对应平台的授权。

### 登记可信域名和回调

平台后台的域名和 URL 字段各有用途。企微登记网页授权的可信域名，钉钉登记 H5 JSAPI 安全域名。飞书必填完整 OAuth 重定向 URL，只有按需配置 H5 可信域名时才填 HTTPS 来源。平台具体字段见[企业微信](platform-wework.md)、[钉钉](platform-ding.md)和[飞书](platform-feishu.md)。

| 入口类型 | 使用默认回调路径时的地址 |
| --- | --- |
| 单目录域，只开启企业微信、钉钉或飞书中的一家 | `https://pwd.example.com/resetPassword` |
| 单目录域，包含多个外部入口 | `https://pwd.example.com/resetPassword?entry=default.feishu` |
| 多目录域，飞书接入 `east` | `https://pwd.example.com/resetPassword?entry=east.feishu` |
| 单目录域，Microsoft Entra ID 员工登录 | `https://pwd.example.com/resetPassword?entry=default.entra` |
| 单目录域，适配器要求携带 `entry`，如 `fifth` | `https://pwd.example.com/resetPassword?entry=default.fifth` |

`entry` 的格式为 `<目录域>.<提供商>`。没有配置 `realms` 时使用 `default`。也可将 `oauth.redirect_url_prefix` 设为 `/unlockAccount`，同时更新平台登记的回调。回调的协议、主机名、端口、路径和查询参数必须与应用发起认证时使用的地址一致。主页中的 `realm` 和 `next` 用于选择域和登录成功后的页面。

新增、停用或迁移入口前，先核对候选配置中的回调变化。旧版数据库托管模式可在配置草稿预览中核对。原来只有一家平台的域增加第二家后，原平台的回调也会带上 `entry`。从多入口收缩到单入口时，原平台可能恢复为无 `entry` 的地址。按平台要求先登记候选地址，再应用配置并重启。原文件模式或纯 YAML 部署可在隔离环境加载候选配置，从「应用集成」核对每家平台的地址。

### 在控制台核对应用集成

系统管理员或获当前目录域授权的运维员可打开「应用集成」（`/console/integrations/`）。展开目标平台，按页面所列的平台后台栏目复制工作台主页、可信域名或回调。也可获取改密、重置或解锁等菜单的地址。系统管理员可切换到已部署的目录域。

「检测配置」检查当前运行配置。企业微信、钉钉或飞书的凭据齐全时，系统管理员还可选择「测试连接」，由服务端调用该平台的应用令牌接口，页面只显示检测结论。连接测试通过后，从对应客户端打开员工入口，核对实际授权回调、成员状态和目录账号映射。

首次接入时，使用[原文件模式](file-config.md)或纯 YAML 部署的环境直接在 `config.yaml` 中填写应用标识和凭据的环境变量引用，并将平台加入对应的 `providers` 列表。旧版数据库托管模式下，在配置中心展开「添加配置段」，选择目标目录域下的平台，添加配置段并填写应用标识，在「更新凭据」录入密钥，再将平台加入对应的 `providers` 列表。内置平台无需预填部署 YAML。更换应用时在同一份草稿中更新密钥，核对回调地址后发布并重启。[管理控制台](console.md) · [配置中心](managed-config.md)

### 验证和停用

1. 在受控测试域打开候选入口，在同一浏览器会话完成授权，从服务中心核对目录域和绑定账号。已有办公入口也应分别完成一次回调。多域使用同名测试账号时，核对两个授权分别绑定本域的目录对象。
2. 核对停用成员、其他目录域的回调与已失效的授权请求会被拒绝。自定义适配器可先用离线回归验证，再在实际平台测试组织、应用和 WebView 的访问范围。[自定义 OAuth 回归](../tests/test_oauth_extensions.py) · [内置办公入口回归](../tests/test_office_entry_journey.py)
3. 停用前准备本域可用的替代员工入口，核对消息渠道是否复用该应用凭据。先更新并应用启用列表及相关配置，确认服务重新加载后再撤销平台应用或移除适配器。代码移除前，用目标版本和候选配置运行部署预检。[部署预检](doctor.md) · [办公消息配置](notifications.md#企业微信钉钉和飞书)

## 钉钉

[查看钉钉接入步骤](platform-ding.md)

## 企业微信

[查看企业微信接入步骤](platform-wework.md)

### 选择企业微信授权范围

[配置私密授权或静默授权](platform-wework.md#选择企业微信授权范围)

### 验证企业微信可信域名归属

[部署域名验证文件](platform-wework.md#验证企业微信可信域名归属)

## 飞书

[查看飞书接入步骤](platform-feishu.md)

## 映射员工账号

### 用飞书邮箱匹配 AD 或 OpenLDAP 账号

假设飞书返回员工林晓的企业邮箱 `lin.xia@example.com`。确认飞书应用有权限读取 `email` 和成员状态，再将以下映射合并到现有配置。钉钉、企业微信私密授权和飞书可在 `oauth.user_identifier_mapping.<提供商>` 选择匹配字段，未指定首选字段则使用 `email`。请选择由企业维护、能唯一对应目录账号的字段。[飞书应用权限](platform-feishu.md#应用权限和员工映射)

```yaml
oauth:
  user_identifier_mapping:
    feishu:
      primary: email
      fallback: []
```

飞书配置中也可能出现 `oauth_providers.feishu.user_identifier_mapping`。它选择飞书侧的用户标识，默认是 `open_id`。上面示例中的 `oauth.user_identifier_mapping.feishu` 才决定用哪个字段查找员工的目录账号。

应用取邮箱中 `@` 前的 `lin.xia`，在当前目录域按登录名查找一个账号，再核对同一条目录记录的 `mail` 是否包含完整的 `lin.xia@example.com`，比较时忽略大小写。

| 目录 | 默认登录名属性 | 目录记录示例 | 自定义登录名属性的配置项 |
| --- | --- | --- | --- |
| Active Directory | `sAMAccountName` | `sAMAccountName = lin.xia`，`mail = lin.xia@example.com` | `ldap.ad.attributes.username` |
| OpenLDAP | `uid` | `uid = lin.xia`，`mail = lin.xia@example.com` | `ldap.openldap.attributes.username` |

如果 AD 的 `sAMAccountName` 是 `lxia`，单有匹配的 `mail` 或 `userPrincipalName` 仍找不到 `lin.xia`。如果找到了登录名为 `lin.xia` 的账号，但 `mail` 是 `lin.xia@example.net`、未填写或服务账号读不到，也会拒绝登录。有多个匹配账号时须先消除歧义。排查时，在登录所用的域用「账号诊断」检查 `lin.xia` 是否唯一并符合 OU 和组范围，再到目录核对完整邮箱和读取权限。最后从飞书工作台用测试员工完成授权，核对服务中心显示的目录账号。[账号诊断](console.md#账号诊断)

改用飞书工号（`primary: employee_no`）时，返回的工号也要能按当前配置的目录登录名属性找到员工。例如，工号 `10428` 只存在于 LDAP 的 `employeeNumber`，而 `uid` 是 `lin.xia`，按默认 OpenLDAP 设置就查不到该员工。

### 设置备用字段和域内映射

`fallback` 只处理字段缺失、值为 `null` 或空字符串的情况，按列表顺序取值。首选字段存在但格式不对（例如邮箱只返回 `lin.xia`），或取到了首选值但目录查找、邮箱核对失败，本次认证即结束。建议先用空列表，确有第二个可信来源时再添加。

下例中，员工从带 `realm=east` 的飞书入口登录。若飞书没有返回 `email`，则尝试同样由组织管理的企业邮箱 `biz_mail`（飞书返回字段为 `enterprise_email`），仍按登录名和完整 `mail` 核对。请将片段合并到已有的 `east` 域，并确认应用有权读取这两个字段。

```yaml
realms:
  east:
    oauth:
      user_identifier_mapping:
        feishu:
          primary: email
          fallback: [biz_mail]
```

域内的 `user_identifier_mapping` 会整组替代顶层映射。若本域还使用钉钉或企业微信，将这些平台需要的映射也写在域内。省略域内映射时沿用顶层配置。入口与回调决定使用哪个域，邮箱后缀不参与选域。[多目录域](realms.md)

### 按企业微信授权范围选择字段

- 私密授权（默认 `snsapi_privateinfo`）要求取得同一员工的授权详情并核对企业微信通讯录的成员状态。使用企业管理的 `email` 或 `biz_mail` 时，仍核对完整 `mail`。旧版数据库托管模式接受 `email`、`biz_mail` 和 `userid` 三种映射字段。
- 静默授权（`snsapi_base`）要求 `primary: userid` 和空的 `fallback`。应用在通讯录中确认同一位已激活的内部成员（`status` 为整数 `1`），直接用完整 `userid` 查找登录名。它接受 1 至 64 位英文字母、数字、点、下划线和连字符。只有 OpenID 的授权无法用于这一路径。

使用 `userid` 前，先确认它与本域目录登录名一一对应。部署 YAML 中显式配置 `primary: userid` 和空的 `fallback` 即可确认映射。如果在旧版数据库托管模式下改用 `userid`，且部署配置尚未确认映射，在同一份草稿中设置 `oauth_providers.wework.trust_userid_mapping: true`。[企业微信授权范围与配置示例](platform-wework.md#选择企业微信授权范围)

### 使用目录专用属性绑定身份

Microsoft Entra ID、Slack、LINE WORKS 和 SAML 通过各自的 `directory_attribute` 配置绑定。管理员在目录专用属性中为每名员工维护一个外部标识，例如 Entra 的小写 `tenant-guid:object-guid`。应用核验外部身份后，在本域主目录的 `ldap.base_dn` 下按完整标识查找唯一对象，再检查其员工准入范围。该属性应由管理员或受控同步服务写入，服务账号只需读取。缺少绑定、值重复或格式不符都会拒绝登录。[Entra 绑定示例](oidc.md#microsoft-entra-id) · [Slack 与 LINE WORKS 绑定示例](workplace-signin.md) · [SAML 绑定示例](saml.md)

通用 OIDC 使用身份提供商已验证且符合域名限制的企业邮箱，按登录名和完整 `mail` 核对。Lark 国际版核对租户后，固定使用完整的通讯录 `user_id` 查找目录登录名，启用前应确认两者一一对应。[通用 OIDC](oidc.md) · [Lark 国际版](platform-feishu.md#接入-lark-国际版)

账号映射用于登录时确认目录身份。启用办公账号关联后，企业微信、钉钉和飞书可在成功登录并复核身份后保存关联，供密码到期提醒查找收件人。通知另行配置消息权限和收件人来源。[关联办公平台账号](notifications.md#关联办公平台账号)

## 日常检查

| 现象 | 检查项 |
| --- | --- |
| 工作台打开了普通门户 | 核对应用主页是否填了对应的专用地址，多目录域需核对 `realm`。从根页访问时，检查客户端分流开关及目录域中的认证入口。 |
| 钉钉提示未加载 SDK | 从钉钉客户端工作台打开 H5 应用，核对安全域名。 |
| 回调地址不匹配 | 对照 `oauth.home_url`、回调路径及 `entry`，检查平台后台登记的完整地址。 |
| 企业微信工作台仍出现授权提示 | 核对工作台主页、所选目录域和运行中的 `scope`，确认已加载启用静默模式的配置。 |
| 企业微信静默授权后无法匹配员工 | 核对通讯录读取权限、成员状态及完整 `userid`，确认当前域使用 `primary: userid` 和空的 `fallback`。 |
| 企业微信后台无法验证可信域名 | 核对验证 URL 是否直接返回 `200`，并逐字节核对返回内容与企业微信后台下载的原文件。 |
| 无法读取身份或成员状态 | 核对凭据对应的企业与应用、应用可见范围、字段权限、发布版本和企业可信出口 IP。 |
| 能进入授权页但无法匹配目录账号 | 核对映射字段是否返回。使用邮箱时核对完整企业邮箱与目录 `mail`，并确认员工符合登录域的 OU 和组范围。 |
| Entra 登录后无法匹配目录账号 | 核对员工的应用分配、当前目录域的租户 ID，以及专用属性中的单个小写 `tenant-guid:object-guid` 值。确认该值在本域主目录搜索基准下唯一，员工符合该域的准入范围。[Entra 接入](oidc.md#microsoft-entra-id) |
| 认证提示过期 | 从员工入口重新发起认证，在原浏览器会话完成回调。 |

接口超时、TLS 校验失败、重定向或平台拒绝均会结束本次认证。员工离职、停用或状态无法确认时，应用也不会签发本地授权。应用使用本次会话签发的短期凭证受理密码操作，凭证在目录写入前一次性消费。[目录权限](directory.md) · [安全说明](../SECURITY.md)
