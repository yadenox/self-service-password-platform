# 管理控制台

> 启用 [原文件模式](file-config.md) 时，直接编辑 config.yaml，凭据与其他字段一起填写。下文涉及独立凭据、草稿、发布和数据库版本的操作仅用于旧模式。

控制台位于 `/console/`。已明确获授权的目录员工可从员工账号菜单进入，随后完成独立的管理台多因素验证。首次安装可使用本地管理员完成授权，也可用本地管理员处理目录服务中断等应急情况。审批、审计、锁定分析和配置诊断按目录域和角色开放。配置中心启用后由全站系统管理员使用。[员工自助入口](employee.md)

## 启用和迁移

在应用使用的 YAML 中启用 `control.enabled` 并配置管理数据库。Compose 单实例可使用 `/var/lib/sspp` 下的 SQLite 文件，数据库目录由部署卷持久化。

```yaml
control:
  enabled: true
  database:
    engine: sqlite
    name: /var/lib/sspp/control.sqlite3
```

多实例部署使用共享 PostgreSQL 和 Redis。按部署环境配置数据库凭据、TLS 和 CA。通过 HTTPS 访问控制台，并在反向代理或网络入口限制管理访问范围。[容器部署](deployment.md)

启用后先使用应用的配置和环境运行数据库迁移，再启动服务。Compose 部署可用下面的命令。

```bash
# 在 Compose 部署目录初始化或迁移管理数据库。
docker compose run --rm --no-deps password-self-service python manage.py migrate --noinput
```

以下管理命令同样使用应用的配置、数据库和签名密钥。Compose 部署在命令前加 `docker compose run --rm --no-deps password-self-service`。直接部署时，在应用目录中运行 `python manage.py`。

## 创建管理员并授权

通过首次安装向导部署时，使用向导创建的本地系统管理员及其激活码。直接维护 YAML 时，初始化角色、创建首个本地系统管理员，再签发激活码。创建账号时，命令在终端中隐藏密码输入。[首次安装向导](setup.md)

```bash
# 在应用环境初始化角色，再创建平台管理员。
python manage.py console_roles
python manage.py console_user platform-admin
# 授予全站权限并签发一次性激活码。
python manage.py console_roles --grant platform-admin --role system
python manage.py console_mfa --activate platform-admin
```

系统管理员可在「权限管理」为已有本地账号授予或撤回指定目录域的角色。系统管理员的自身权限由其他系统管理员或有权限的运维人员管理。本地账号的 `system` 角色通过命令行授予和撤回。

| 角色 | 范围 | 权限 |
| --- | --- | --- |
| `system` | 全站 | 管理其他本地账号的目录域角色。启用配置中心时，可编辑、发布和回滚受支持的配置，并按域管理通知。 |
| `approver` | 指定目录域 | 查看该域的审批请求，批准、拒绝或撤销仍可处理的申请。本地审批员需绑定本人目录账号。 |
| `auditor` | 指定目录域 | 筛选、分页查看及导出审计事件。 |
| `analyst` | 指定目录域 | 查看已导入的账号锁定来源和趋势。 |
| `operator` | 指定目录域 | 查看应用集成和配置诊断，按目录登录名检查单个账号。 |

未配置命名目录域的部署使用 `default`，多目录域部署使用配置文件中的目录域名。[多目录域配置](realms.md)

## 授权目录账号或组

目录账号默认没有控制台权限。系统管理员可为目录账号或组显式授予角色。`system` 角色适用于全站，授权仍以账号或组所在目录域的身份为依据。其他角色只在授权的目录域内生效。授权绑定目录对象的稳定标识。同名对象被删除后重建时，需要重新授权。

应用从主目录复核员工仍符合 OU 与组范围，账户启用、未过期且未锁定，也不在受保护对象范围。AD 支持本域安全组，OpenLDAP 支持 `ldap.groups_base_dn` 下的 `groupOfNames` 和 `groupOfUniqueNames`。用 OpenLDAP 组授权时，应指定实际的组搜索基准，并给服务账号读取组标识和检查直接成员的权限。只有直接成员获授权。嵌套组、AD 主要组和仅由 OpenLDAP `memberUid` 记录的成员不在此范围。[目录范围](directory.md#限定员工-ou-和组)

在控制台打开「权限管理 → 管理 AD / LDAP 目录授权」。完成近期管理台多因素验证后，选择目录域、账号或组以及角色，点击「查找授权对象」，核对目录返回的对象后选择「授予角色」。组可填写准确的组名或完整 DN。

在同一页面的「签发首次登录激活码」区查找已获有效授权的目录用户，核对后签发。若是组授权，要为需要进入控制台的组员逐人签发。撤回授权时，从「已授予的目录角色」选择对应条目，核对后确认撤回。

也可以用管理命令操作。以下示例为 `staff` 域内的账号授予审批角色，为该域目录组授予运维角色。

```bash
# 在应用环境为 staff 域的指定账号和组授予角色。
python manage.py console_directory grant user employee.review approver --realm staff
python manage.py console_directory grant group 'CN=SSPP Operators,OU=Groups,DC=example,DC=com' operator --realm staff
# 核对授权，再为审批员签发首次登录激活码。
python manage.py console_directory list --realm staff
python manage.py console_directory activate employee.review --realm staff
```

授予角色和签发激活码是两步。对于组成员，按实际需要为每名管理员单独签发。撤回前从列表核对目录域和授权 ID，再运行 `python manage.py console_directory revoke <授权ID> --realm staff`。操作其他目录域时将示例中的 `staff` 替换为实际域名。角色或直接组成员资格变更后，原管理会话失效。账号若还有其他有效授权，可从员工菜单重新进入，并按当前角色工作。目录停用、账号锁定或无法从主目录复核时，不能使用目录身份进入管理台。

## 设置登录方式

系统管理员打开「配置中心」，在主配置 YAML 修改登录设置，预览后保存草稿、发布并重启。下例适用于已启用 OIDC 并允许企业账号密码登录的部署。

```yaml
login:
  primary: auto
  order: [directory, oidc]
  show_local_admin: true
  labels:
    oidc: 公司统一登录
```

- `primary` 指定首选方式。自动选择时，当前组织默认优先展示 OIDC，其次是企业账号。选择不可用的方式时，页面自动使用可用入口。
- `order` 设置其他按钮的顺序。表单中每行填一个标识，不得重复。按钮文字留空会恢复模块默认名称。这些显示设置不会启用新的认证渠道。
- `show_local_admin` 仅控制共享登录页末尾的本地管理员选项。关闭后可直接打开 `/console/login/`。停用管理台时不展示本地管理员选项。
- 管理权限须单独授予。允许 OIDC 登录的组织如需让目录管理员使用单点登录进入管理台，请先核对[管理台信任设置](oidc.md#目录管理员使用单点登录)。

服务中心、共享登录页和账号切换菜单共用登录名称与排序设置。服务中心突出首选方式，账号切换按组织分组。本地管理员入口只出现在共享登录页和独立管理台登录页。账号找回页仅列出适用于当前操作的验证渠道。

关闭企业账号密码登录后，员工仍可在共享登录页使用本组织支持的找回和解锁方式。切换到本地管理员登录后，页面会隐藏员工自助操作。

## 激活和恢复管理员登录

本地管理员打开 `/login`，在「其他登录方式」下选择「本地管理员登录」。确认标题和按钮已切换，再输入本地管理员账号和单独设置的管理台密码，点击「登录管理台」。请勿把管理台密码填进企业账号表单。也可以直接打开 `/console/login/`。未登录时访问 `/console/` 会进入该页面。

目录管理员在同一页选择「前往员工登录」，用企业账号登录后，从账号菜单进入「管理控制台」。也可以从组织启用的企业微信、钉钉或飞书工作台登录员工端。只有获授权的账号能看到管理菜单。找回密码或解锁账号时取得的临时授权不能用于管理台。

两种入口都需要完成管理台多因素验证。

首次使用控制台时，输入向导或受控命令签发的一次性激活码。激活码有效期为 30 分钟，输入正确后立即消费。接着用验证器扫描本部署生成的二维码，或手动录入密钥，再提交验证器上显示的动态码。绑好后，在页面保存只显示一次的备用恢复码。

激活码只在签发时显示，旧码无法查询。使用 Docker Compose 部署时，可在受控终端为尚未绑定的本地管理员签发新码。将 `platform-admin` 替换为实际本地管理员用户名，先运行命令，再从 `/console/login/` 重新登录，用新码完成绑定。

```bash
docker compose exec password-self-service python manage.py console_mfa --activate platform-admin
```

由获授权的系统管理员在目录授权页面签发目录管理员的激活码，也可以从受控终端签发。通过组织批准的私密渠道将激活码交给对应管理员。签发新码会使同账号先前的待登录流程失效。升级后尚未绑定的管理员也须先启用管理台多因素验证。[升级和切换前的准备](upgrade.md)

管理员已绑定验证器后，可在「账户安全」的通行密钥页面（`/console/security/passkeys/`）添加管理台通行密钥。需要使用支持通行密钥的浏览器和设备，以及以域名配置的正式 HTTPS 入口。添加和移除都需要当前管理台验证器动态码。管理台与员工的验证器、通行密钥和备用恢复码各自管理。

验证器不可用时，可用一枚尚未使用的管理员备用恢复码完成登录，每枚只能用一次。导出审计、审批决策和调整目录授权等操作在上次多因素验证超过 5 分钟后会要求重新验证。目录管理员发布、回滚配置或恢复 YAML 时，需要提交管理台验证器当前的六位动态码。[配置发布](managed-config.md#编辑发布和生效)

备份控制台数据库时，保管部署使用的 Django 签名密钥。管理台验证器需要同一个密钥才能继续使用。

如果本地管理员丢失全部登录方式，由有运维权限的人员核对管理员身份，再在与控制台使用同一个管理数据库及应用密钥的环境下发起恢复。

```bash
# 在应用环境为已核实身份的管理员重置管理台 MFA。
python manage.py console_mfa --reset platform-admin
```

该命令清除已有验证器、备用恢复码和管理台通行密钥，撤销该账号的管理台会话，并输出新激活码。需要只撤销会话时，使用以下命令。原有验证方式仍可在下次登录使用。

```bash
# 在应用环境仅撤销该账号的管理台会话。
python manage.py console_mfa --revoke-sessions platform-admin
```

目录管理员丢失全部验证方式时，由运维人员核对身份，在原授权目录域重置其管理台 MFA。如果只需强制退出全部管理会话，可以保留现有验证方式。

```bash
# 在应用环境按实际需要选择一项，重置 MFA 或仅撤销会话。
python manage.py console_directory reset employee.review --realm staff
python manage.py console_directory revoke-sessions employee.review --realm staff
```

`reset` 重新核对仍有效的目录身份和角色，清除该管理员已绑定的管理台验证器、备用恢复码和通行密钥，撤销管理会话并给出新激活码。`revoke-sessions` 只撤销管理会话，管理员仍可按原角色和验证方式重新登录。需要停权时，另行撤回目录授权。

## 配置审批员

日常审批员可用目录账号登录。为该账号或其直接所属的目录组授予本域 `approver` 角色，再给审批员本人签发激活码。完成员工登录和管理台多因素验证后，切换到申请所属目录域处理申请。提交决策时会重新核验角色、目录身份和当前操作的审批策略。[授权目录账号或组](#授权目录账号或组) · [审批规则](approvals.md)

需要保留本地审批员时，使用其本人在同域的目录账号建立绑定。以下示例为 `staff` 域配置一名本地审批员。

```bash
# 在应用环境创建本地账号，并绑定审批员本人在 staff 域的目录身份。
python manage.py console_user password-reviewer
python manage.py console_bind password-reviewer staff --directory-user employee.review
# 授予同域审批权限并签发首次登录激活码。
python manage.py console_roles --grant password-reviewer --role approver --realm staff
python manage.py console_mfa --activate password-reviewer
```

`console_bind` 查询指定域的 LDAP，确认目录对象后保存稳定标识。执行前应核实本地控制台账号与目录账号属于同一人。一个员工在同一域只能绑定到一个控制台账号。审批员不能处理自己的申请。

撤回审批权限或解除绑定时，分别使用相应命令。

```bash
# 撤销 staff 域的审批角色，再解除本地账号的目录绑定。
python manage.py console_roles --revoke password-reviewer --role approver --realm staff
python manage.py console_bind password-reviewer staff --remove
```

## 会话和密码

控制台使用独立的会话 Cookie，作用于 `/console/`。完成管理员多因素认证后，登录有效期为 30 分钟。通过员工端进入的管理会话还要求原员工会话有效。员工退出、切换账号或会话到期后，原管理会话不再可用。服务端在请求时复核账号状态和角色，撤回权限或停用账号后，已有会话会在后续请求中失去相应权限。本地应急账号可独立登录控制台。

本地管理员登录后可从页头选择「修改登录密码」。输入当前控制台密码，再输入两次新密码。系统按 Django 密码策略验证，并限制提交频率。修改成功后，该账号原有的控制台会话全部失效，请用新密码重新登录。更改结果会写入脱敏审计。通过员工端进入的管理员在员工自助入口修改目录密码。

## 日常操作

![审批工作台](screenshot/approval.png)

- **审批**。在当前目录域按状态查看申请，核对后批准、拒绝或撤销。密码重置或解锁由员工在自助页面提交。[密码操作审批](approvals.md)
- **审计**。筛选、查看或导出当前目录域内的事件。按组织的访问和保留策略处理导出的 CSV。[审计与数据保留](audit.md)
- **锁定分析**。查看已导入的锁定趋势和调用方代号。按权限使用来源日志核对具体记录。[锁定分析与导入](lockout.md)
- **应用集成**。核对当前目录域的员工入口、公开地址和授权回调。展开「预览启用后的回调」或「预览停用后的回调」查看单个入口变更会影响哪些 URL。启停前按目标 URL 更新厂商登记。系统管理员还可检测受支持的应用令牌接口。[在控制台核对应用集成](platform-integration.md#在控制台核对应用集成)
- **配置诊断**。查看当前目录域的配置摘要，摘要省略连接地址、凭据和私钥。需要检查配置和证书时使用 `doctor`。只有加 `--online` 才会执行预检的只读 LDAP 绑定。[部署预检](doctor.md)
- **配置中心**。全站系统管理员可在主配置中搜索字段，核对运行版本、已发布版本和草稿，再保存个人草稿、查看差异、发布或回滚。运行中的应用在重启后加载发布版本。数据库、缓存和证书等部署设置由对应的部署配置维护。[配置中心](managed-config.md)
- **通知中心**。全站系统管理员可在开启配置中心后，按域查看渠道与策略、预演覆盖、测试发送、查看投递与调度记录，以及撤销办公身份关联。[消息渠道和投递记录](notifications.md)

## 账号诊断

具有当前目录域 `operator` 角色时，打开「配置诊断 → 账号诊断」（`/console/diagnostics/#account-diagnostics`）。先核对页面显示的目录域，填写一个员工的目录登录名，然后选择「诊断账号」。

页面报告目录查询基准是否可读、账号是否唯一匹配，以及能确认的禁用、过期、锁定、保护、OU 和直接组准入状态。账号未落入允许 OU 时，应用可在当前域的 `base_dn` 内进一步确认它是否超出范围。未找到只表示在本次搜索范围内没有匹配。无法确认的状态会以摘要显示。

诊断只读取目录，提交时无需提供密码。检查不验证员工凭据或服务账号的写权限。诊断受限流保护，查询留有脱敏审计。[限定员工 OU 和组](directory.md#限定员工-ou-和组)

定期备份管理数据库，按组织规定执行[审计、审批及投递记录清理](audit.md#清理逾期记录)和[锁定记录清理](lockout.md#导入和保留)。升级时使用目标版本的迁移命令。回退前核对管理数据库结构与旧版本的兼容性。[升级与回退](upgrade.md)
