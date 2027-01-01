# 多目录域与认证入口

**简体中文** · [English](en/realms.md) · [文档首页](README.md)

每个目录域对应一套 LDAP 连接和员工搜索范围，可分别配置目录登录、外部认证及恢复策略。单目录部署可使用顶层 `ldap`，域名为 `default`。接入多套目录时在顶层添加 `realms`，尚未选择目录的新会话使用列表中的第一个域。

## 配置目录域

域名以小写字母或数字开头，允许小写字母、数字、下划线和连字符，最长 63 个字符。它会出现在专属入口、回调和审计中。员工页面使用 `label` 显示名称，省略时显示域名。

以下片段为东部域启用目录登录，为西部域启用 OIDC。全站的 `app`、`oauth.home_url`、缓存和密码策略仍放在顶层。

```yaml
auth:
  providers: []

realms:
  east:
    label: 华东
    providers: []
    directory_login: true
    ldap:
      type: ad
      host: east-ad.example.com
      domain: EAST
      login_user: svc_password
      login_password: '${EAST_LDAP_PASSWORD}'
      base_dn: 'OU=Employees,DC=east,DC=example,DC=com'
  west:
    label: 西部
    providers: [oidc]
    ldap:
      type: openldap
      host: west-ldap.example.com
      login_user: 'uid=svc-password,ou=Services,dc=west,dc=example,dc=com'
      login_password: '${WEST_LDAP_PASSWORD}'
      base_dn: 'ou=People,dc=west,dc=example,dc=com'
    oauth_providers:
      oidc:
        issuer: 'https://id.west.example.com/organization'
        client_id: 'password-service'
        client_secret: '${WEST_OIDC_CLIENT_SECRET}'
        allowed_email_domains: ['west.example.com']
```

每个域须填写完整的 `ldap`。有外部入口的域还需设置该域的 `oauth_providers`。域内 `providers` 优先于顶层 `auth.providers`，可以用空列表关闭本域外部入口。旧的顶层 `auth.provider` 仍可指定单一认证入口。要让全站默认使用纯 Web，配置 `auth.providers: []`，同时留空或移除 `auth.provider`。顶层首选提供商未在某域开放时，采用该域入口列表的第一项。

每个域可在 `realms.<域名>.ldap.scope` 设置允许的员工 OU、排除子树和允许的直接组。未配置时沿用本域的 `ldap.base_dn`。[限定员工 OU 和组](directory.md#限定员工-ou-和组)

`realms.<域名>.directory_login` 可以覆盖 `auth.directory_login`。两处都未配置时，有外部入口的域默认关闭目录登录，纯 Web 域默认开启。域内 `recovery` 可独立覆盖顶层恢复策略，`branding` 可覆盖该域的展示设置。[独立账号恢复](recovery.md) · [品牌设置](branding.md)

在 `realms.<域名>.oauth.user_identifier_mapping` 配置专属映射时，应用使用该域的整组映射。省略这一组则使用顶层映射。目录证书、只读副本和服务账号权限也按域配置。[目录权限](directory.md) · [OIDC 接入](oidc.md)

## 登记并分发入口

例如，西部组织只使用 OIDC，东部组织使用企业账号密码。员工从 `/login?realm=west` 进入时，页面显示西部单点登录和带有东部组织名称的密码登录链接。点击东部链接后，地址切换到 `/login?method=directory&realm=east`，密码框上方会显示所属组织。若多个组织允许密码登录，请在填写密码前核对或切换组织。直接访问 `/login?method=directory&realm=west` 也不会自动选用东部的目录。

`oauth.home_url` 和 `oauth.redirect_url_prefix` 是全站设置。多个域、同域多个外部入口或提供商要求标识时，回调附带 `entry=<域名>.<提供商>`。例如西部域使用 OIDC 时，登记 `https://pwd.example.com/resetPassword?entry=west.oidc`。回调路径用于平台登记。首页自动发起的授权完成后进入服务中心，页面菜单可通过 `next` 指定其他已开放操作。

变更目录域或外部入口数量时，现有入口的回调也可能改变。例如，同一域从一个原有办公入口增加到两个时，原入口的回调也需要加上 `entry`。修改 YAML 时，按目标目录域和入口数量核对受影响的 URL。旧版数据库托管模式可在配置中心的「授权回调变更」核对。按平台要求完成登记，生效后从实际员工入口验证回调和账号映射。[接入办公平台](platform-integration.md)

员工可从 `/login` 选择启用目录登录的域。分发外部认证入口时可使用 `/auth/oidc?realm=west&next=serviceCenter`，也可使用通用入口 `/auth?realm=west&provider=oidc&next=serviceCenter`。受信任的自有认证适配器使用通用入口，并在回调上带本域及提供商的 `entry`。[提供商扩展](providers.md)

页面按本域目录能力、恢复策略以及当前授权显示可用操作。浏览其他域的入口，或尝试该域未开放的认证方式或操作时，返回原域可继续使用已有登录。成功开始另一个域的认证后，员工需要在同一浏览器会话完成验证。回调、重置和解锁使用本次授权绑定的目录域。直接改密或发起独立恢复时，核对表单中选择的目录。某域只提供网页验证且开放解锁时，从该域打开解锁会进入同一目录域的恢复流程。[账号解锁能力](directory.md#账号解锁能力) · [审批](approvals.md)

## 运行检查

生产服务启动时会逐域检查 LDAP 服务账号的权限配置。任一域的严格检查未通过都会阻止启动。先用 `python manage.py doctor` 检查 YAML，使用旧版数据库覆盖的部署再检查已发布版本。在线检查一次探测一个目录域，例如从应用运行环境执行 `python manage.py doctor --online --realm east`，可核对 `east` 域的连接、绑定和搜索基准。最后用获准的测试账号验证实际入口。两个目录存在同名账号时，在新浏览器会话和已登录会话中分别核对选择的域、返回的员工身份及审计记录中的目录对象。[预检说明](doctor.md)

多个应用进程或实例使用共享 Redis。启用管理后台、TOTP 或审批时，还需设置 `control.database` 并运行 `python manage.py migrate`。SQLite 管理数据库用于单应用实例，多实例使用 PostgreSQL。[部署与存储](deployment.md)
