# LDAP 连接与目录权限

**简体中文** · [English](en/directory.md) · [文档首页](README.md)

先将 `ldap.base_dn` 指向提供自助服务的员工 OU 或目录子树。每个目录域使用自己的服务账号、搜索范围和证书配置。

| 操作 | 目录身份 |
| --- | --- |
| 目录登录和当前密码改密 | 应用先查找员工账号，再以该员工的凭据绑定主目录。改密时由员工身份提交修改。 |
| 查询、重置和解锁 | 应用使用受委派的服务账号。重置和解锁需要核对目录对象的稳定标识及当前账号状态。启用独立恢复的邮件或短信时，服务账号还须能按搜索范围核对相应目录属性的唯一性。[独立恢复](recovery.md) |

## 账号解锁能力

解锁入口取决于当前目录域所用适配器及其状态配置。AD 使用 AD 锁定状态和 `lockoutTime`。OpenLDAP 使用该域配置的锁定规则。明确配置 `ldap.openldap.account_status.lock_detection: []` 的域仍可使用改密和密码重置，员工页面会隐藏解锁入口。直接访问不支持的解锁入口时，应用会提示该操作不可用，无需发起身份验证，也不会消费已有操作授权或批准。在支持锁定检测的域，如果暂时读不到锁定状态，按目录状态异常处理，并检查服务账号读取权限和配置。[OpenLDAP](#openldap) · [员工操作](employee.md#选择账号操作)

## 连接与证书

生产配置使用 LDAPS。`ldap.host` 填写目录证书覆盖的服务器名，端口通常为 `636`。在相应的 `ldap.ad.tls` 或 `ldap.openldap.tls` 下保留 `validate: required` 和 `validate_hostname: true`。`version` 留空时使用系统 TLS 默认配置。

使用内部 CA 时，在 `ca_certs_file` 填写应用可读取的 PEM 文件。Compose 部署可通过 `SSPP_LDAP_CA_DIR` 将目录挂载至 `/run/sspp/ldap-ca`，配置里使用容器内路径。[部署指南](deployment.md)

### 认证方式

Active Directory 的 `ldap.ad.authentication` 默认为 `ntlm`，也支持 `simple`。NTLM 使用域名和账号登录。选择 SIMPLE 时，将 `ldap.login_user` 配置成可直接绑定的服务账号身份，例如完整 DN。OpenLDAP 的 `ldap.openldap.authentication` 使用 `simple`，服务账号填写完整绑定 DN。

### AD NTLM 通道绑定

通道绑定把 NTLM 认证绑定到建立该 LDAP 连接的 TLS 通道。应用的 `ldap.ad.channel_binding` 控制客户端是否发送通道绑定令牌（CBT），域控制器按其自身策略校验。[Microsoft LDAP 通道绑定说明](https://learn.microsoft.com/en-us/windows-server/identity/ad-ds/ldap-channel-binding)

| `ldap.ad.channel_binding` | 客户端行为 |
| --- | --- |
| `auto`（默认） | 使用 AD NTLM、已校验服务器证书和主机名的 LDAPS 连接，且 LDAP 库支持 CBT 时，自动启用。AD NTLM 缺少上述条件时，按所选认证方式连接，不发送 CBT。 |
| `required` | 必须使用 CBT。应用在连接前检查 NTLM、LDAPS、证书和主机名校验配置及客户端能力。与 `ldap.ad.authentication: simple` 组合时，配置校验会报错。 |
| `disabled` | 显式关闭客户端 CBT，用于域控制器策略允许的兼容场景。 |

多目录域在 `realms.<域名>.ldap.ad.channel_binding` 分别设置。服务账号和员工账号绑定使用相同的通道绑定配置。绑定失败时直接报告错误，不会改用 SIMPLE、关闭通道绑定或尝试其他目录主机。OpenLDAP 继续使用 SIMPLE 和原有的 TLS 配置。

项目将依赖固定为候选版 `ldap3==2.10.2rc4`。上线前使用计划部署的镜像和证书，在采用目标域控策略的预发环境核对主目录连接、服务账号绑定和员工登录。用专用员工账号验证改密、重置和解锁。域控是否强制检查 CBT，应由目录管理员核对实际策略。[ldap3 版本信息](https://pypi.org/project/ldap3/2.10.2rc4/) · [部署预检](doctor.md#ldaps-只读探测)

### 只读副本

在当前目录域的 `ldap.read_hosts` 下按连接顺序填写备用主机。副本与主目录使用同一 LDAPS 端口和证书信任配置，证书须覆盖每个连接地址。副本应复制本域的目录数据及稳定标识，服务账号需要相应的搜索和读取权限。

```yaml
ldap:
  host: dc-primary.example.com
  read_hosts:
    - dc-read-1.example.com
    - dc-read-2.example.com
```

本人账号状态查询和只读预检先连接主目录。仅在首次建立连接时遇到 DNS 或 TCP 不可达才依次尝试副本。证书校验、绑定或查询失败时直接报告错误。状态页面和预检报告显示副本来源，数据可能落后于主目录。目录登录、外部身份核验、独立恢复、二次验证属性读取、员工绑定和密码写入均使用主目录。

### 允许从配置中心切换目录服务器

原文件模式下，在部署端维护单目录的 `ldap` 或多目录的 `realms.<域名>.ldap`。开启文件写入后，也可通过配置中心的表单或 YAML 编辑。已设置 `ldap.managed_targets` 时，选择部署端批准的主目录、端口和副本组合。服务账号的连接目标变化时，针对新目录配置凭据。可在候选部署环境用 `doctor --online` 做只读探测，然后应用并重启。重启后再检查运行中的连接和员工搜索范围。[文件配置](file-config.md) · [LDAPS 只读探测](doctor.md#ldaps-只读探测)

在旧版数据库托管模式中，从配置中心的主配置编辑上述 YAML 键。未设置 `ldap.managed_targets` 时，可以直接修改主目录、端口和只读副本。主机填域名或 IP，端口单独填在 `port` 中。修改 Base DN 时，同步核对 `scope` 中的 OU 和组。部署时设置的保护项及范围限制仍然有效。

如需限制可用的服务器，可在部署 YAML 中为该目录域设置 `ldap.managed_targets`。每项是一套完整的主机、端口和有序只读副本列表。省略端口时使用 `636`，省略副本时使用空列表。原部署组合仍可使用。

```yaml
ldap:
  managed_targets:
    - host: dc-secondary.example.com
      port: 636
      read_hosts:
        - dc-read-2.example.com
```

多目录域分别在 `realms.<域名>.ldap.managed_targets` 登记。设置白名单后，展开「可用目录连接组合」，按同一组合填写 `host`、`port` 和 `read_hosts`，保留副本顺序。白名单本身由部署端维护。

切换目录类型、地址、端口、只读副本、域名、服务账号、绑定方式或证书信任设置时，在「更新凭据」填写新目标的服务账号密码。只修改超时、过滤器或员工查询基准时，可留空保留原密码。已托管密码的使用范围变化时，按提示重新提供凭据。

`type` 可选已安装的目录类型。切换到 OpenLDAP 时，可在同一份 YAML 中填入 `openldap.authentication`、`openldap.tls` 和 `groups_base_dn`。保存后编辑器按新类型展示配置。CA 路径要指向容器或进程可访问的证书文件或目录，编辑路径不会上传文件。生产环境仍要求 LDAPS、证书与主机名校验，以及严格的启动权限检查。

先保存草稿，选择「验证草稿连接」只读检查新主目录。发布并重启后，再用「检查当前连接」核对运行配置。新主机和副本都须有匹配的证书，并受部署中的 CA 信任。静态校验只核对配置，实际目录权限和员工准入须按目标环境复核。[配置中心](managed-config.md#编辑发布和生效)

## 限定员工 OU 和组

`ldap.base_dn` 是当前目录域的员工搜索基准。多个员工 OU 分布在同一子树时，可将共同上级设为 `base_dn`，再用 `ldap.scope` 选定可使用自助服务的员工范围。

```yaml
ldap:
  base_dn: 'DC=example,DC=com'
  scope:
    allowed_ous:
      - 'OU=Headquarters,DC=example,DC=com'
      - 'OU=Branches,DC=example,DC=com'
    excluded_ous:
      - 'OU=ServiceAccounts,OU=Headquarters,DC=example,DC=com'
    allowed_groups:
      - 'CN=Password-Self-Service,OU=Groups,DC=example,DC=com'
```

| 设置 | 准入规则 |
| --- | --- |
| `allowed_ous` | 员工对象须位于任一列出的 OU 子树。省略或留空时使用整个 `base_dn`。 |
| `excluded_ous` | 员工对象落入任一排除子树时拒绝准入，即使它也位于允许 OU 或允许组中。 |
| `allowed_groups` | 员工须直接属于任一列出的组。省略或留空时不限制组。可填写员工搜索基准之外的组 DN。 |

使用完整 DN。允许和排除的 OU 须位于本域 `base_dn` 下，也可以等于其自身。AD 的 OU 必须和 `base_dn` 同属一个 AD 域。列表不接受重复项、空条目或通配符。配置允许组时，服务账号须能读取相应的直接成员关系。按实际准入子树委派 LDAP 权限，应用中的范围设置不会扩大目录 ACL。

应用先在全部允许 OU 的并集内查找唯一账号，再检查排除 OU 和允许组。即使同名对象中有一个位于排除 OU，只要它仍在搜索的允许子树内，就会阻止该账号通过唯一性检查。目录登录、外部身份匹配、恢复、账号查询及密码操作都会使用该范围。执行目录写入前会在主目录重新核对。

直接组使用 `memberOf` 中的组 DN，嵌套成员和 AD `primaryGroupID` 不作为准入依据。OpenLDAP 没有 `memberOf` 时，应用按允许组的完整 DN 查询组内 `member` 或 `uniqueMember`，确认其中包含该员工的 DN。该检查不受 `ldap.groups_base_dn` 限制，仅使用 `memberUid` 的组不通过这项检查。

单目录部署在顶层 `ldap.scope` 配置。多目录域在各自的 `realms.<域名>.ldap.scope` 配置。首次安装向导的「允许的员工 OU」「排除的员工 OU」和「允许的员工组」每行填写一个完整 DN。配置中心展示当前部署范围，调整时编辑 YAML 后重启应用。[多目录域](realms.md) · [账号诊断](console.md#账号诊断)

## Active Directory

### 委派给员工 OU

1. 创建普通目录服务账号，通过专用安全组分配权限。将服务账号和管理员账号放在员工搜索范围以外。
2. 在「Active Directory 用户和计算机」中启用「查看 → 高级功能」。在员工 OU 的「安全 → 高级」中为专用安全组授予下表权限，将权限应用到后代用户对象。也可通过委派控制向导建立自定义任务，限定到用户对象和所需权限。[Microsoft AD 委派控制说明](https://learn.microsoft.com/windows-server/identity/ad-ds/manage/delegation-control-wizard)
3. 将员工 OU 的完整 DN 填入 `ldap.base_dn`。有多个 OU 时，按实际准入子树分别委派权限。服务账号以普通登录名配置时，可将 `ldap.security.service_account_base_dn` 指向服务账号所在 OU。省略时应用从员工搜索 DN 推导域根，用于查找服务账号并进行启动检查。

| 用途 | 所需权限与属性 |
| --- | --- |
| 查找员工并复核目标 | 搜索目标 OU，读取 `sAMAccountName` 和 `objectGUID`。使用邮箱映射时还需要 `mail`。 |
| 检查状态与保护条件 | 读取 `userAccountControl`、`lockoutTime`、`msDS-User-Account-Control-Computed`、`accountExpires`、`adminCount` 和 `objectSid`。启用保护组或允许组时还需要 `memberOf`。 |
| 重置密码 | 目标用户对象的 `Reset Password` 扩展权限。 |
| 解锁账号 | 读取和写入目标用户对象的 `lockoutTime`。 |
| 联系方式及密码到期信息 | 按功能读取 `mail`、所配置的号码属性和 `msDS-UserPasswordExpiryTimeComputed`。 |

在用户的「高级安全设置 → 有效访问」中核对服务账号的实际权限，尤其是继承范围及嵌套组。也可用以下只读命令查看 OU 的访问控制条目。

```powershell
# 在已安装 AD 管理工具的 Windows 终端查询目标员工 OU 的 ACL。
$EmployeeOu = 'OU=Employees,DC=example,DC=com'
dsacls $EmployeeOu
```

## OpenLDAP

使用专用绑定 DN，例如 `uid=svc_pwd_reset,ou=services,dc=example,dc=com`。通过 ACL 为服务账号开放员工子树中所需的搜索权限，并允许读取 `entryUUID`、登录名、账号状态和已启用功能所需的联系属性。员工直接改密使用 Password Modify 扩展操作，需要保留员工修改本人密码的权限。

服务账号重置密码时写入配置的密码属性，解锁时写入相应的锁定属性。只授予这些操作所需的写权限。重置和解锁使用 LDAP Assertion Control 核对目标的 `entryUUID`，OpenLDAP 服务端需支持这一控制项。[OpenLDAP ACL 指南](https://www.openldap.org/doc/admin26/access-control.html) · [LDAP Assertion Control](https://www.rfc-editor.org/rfc/rfc4528.html)

根据实际 schema 配置 `ldap.openldap.account_status`。启用 ppolicy 时，通常通过 `pwdAccountLockedTime` 识别锁定。按目录规则选择删除锁定属性或设置解锁值。采用「属性存在即锁定」时，服务账号须能读取锁定时的该属性。目录没有锁定机制时，将 `lock_detection` 设为空列表，可继续提供改密和重置。[账号解锁能力](#账号解锁能力)

在 `disable_detection` 配置目录用于判定账号过期或禁用的属性。命中禁用规则后，应用拒绝目录写入。选择 `shadowExpire` 或 `nsAccountLock` 前，核实 schema 已定义该属性，员工账号状态也确实按该属性维护。首次安装向导还要求服务账号能读取 schema，以便核对配置涉及的属性定义。[向导中的 OpenLDAP 禁用策略](setup.md#选择-openldap-禁用策略)

## 保护范围与运行检查

`ldap.security.protected_users` 接受用户名或完整 DN，`ldap.security.protected_groups` 接受完整组 DN。应用按直接成员关系检查保护组。OpenLDAP 可根据配置从 `memberOf` 读取或反向查询组。嵌套组权限与有效访问边界由目录 ACL 限制。

生产配置保留 `ldap.security.validate_permissions_on_startup: true` 和 `ldap.security.validation_mode: strict`。准备新目录域或变更目录连接后，按下列顺序核对。

1. 在待上线版本中执行 `doctor` 检查配置，再执行 LDAPS 只读探测。多目录域每次指定一个域。[预检说明](doctor.md#ldaps-只读探测)
2. 检查运行中的目录连接、员工查询基准、服务账号组和保护规则。修改 YAML 时先在候选部署中检查配置，应用并重启后复查。旧版数据库托管模式可先检查草稿连接，发布并重启后复查运行配置。[文件配置](file-config.md) · [旧版配置发布](managed-config.md#编辑发布和生效)
3. 由目录管理员核对目标 OU 或子树的有效 LDAP 权限，再用获准的测试员工账号逐项验证目录登录、启用的外部入口、改密以及已开放的重置和解锁。通过目录审计确认操作落在预期对象。只读探测和服务账号组检查仅覆盖连接、搜索和组规则。

查找结果不唯一、对象已替换、账号受保护或操作所需状态无法确认时，应用拒绝写入。收到 `WRITE_RESULT_UNKNOWN` 时，先核对目录审计再决定如何处理。如果密码重置成功但解锁失败或结果未知，先查看当前锁定状态，再决定是否单独解锁。[升级与回退](upgrade.md)

## 扩展目录适配器

将自有目录适配器放入 `plugins/directory/<id>/`，随受信任的应用构建交付。适配器通过能力声明提供查询、改密、重置、解锁和目录角色复核。在 `config.yaml` 中为对应域设置 `ldap.type`。用目标版本运行预检，再在测试域核对所声明的操作和 ACL。移除适配器前清理全部域引用，或迁移到兼容实现。[插件开发规范](plugins.md#适配器与配置入口) · [目录适配器接口](providers.md#目录适配器)

配置示例仅随已安装的目录插件提供。从源码树或 Linux 安装包根目录打开对应文件。AD 使用 `plugins/directory/ad/config.yaml.example`，OpenLDAP 使用 `plugins/directory/openldap/config.yaml.example`。
