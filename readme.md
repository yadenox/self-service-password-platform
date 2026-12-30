# Self-Service Password Platform

账号自助服务平台帮助员工修改、重置 Active Directory（AD）或 OpenLDAP 账号密码。只接入目录就能使用 Web 登录和当前密码改密。忘记密码或账号锁定时，员工可按组织开放的方式验证本人，在目录能力和策略允许的范围内重置密码或解锁。钉钉、企业微信、飞书和 OpenID Connect（OIDC）可作为可选认证入口。

## 系统架构

员工门户和管理控制台共用一个 Django 应用。平台负责核验身份、检查操作权限和记录结果，员工账号与密码由所在的企业目录管理。

![平台架构图。员工和管理员经 Nginx、Gunicorn 访问 Django，应用按目录域执行策略，通过适配器连接企业目录、身份提供方和消息服务。](docs/architecture.svg)

- **按目录域划分账号范围。** 每个域可以连接不同的目录，分别设置员工搜索范围、认证入口和找回策略。员工登录成功后，进入管理台还需要明确授权和独立验证。
- **按能力接入外部服务。** 应用启动时发现随镜像交付的适配器。管理员可以在配置中心补入模块声明的示例，按需启用登录、短信或办公消息。
- **由宿主机应用配置。** 原文件模式下，管理员在网页上编辑 `config.yaml` 并预览差异。受限代理负责备份、替换文件和重启服务，Web 容器无需访问 Docker 套接字。

[查看架构大图](docs/architecture.svg) · [以密码重置为例了解处理流程](docs/README.md#一次密码重置如何完成) · [接入新模块](docs/providers.md)

## 访问入口

| 入口 | 用途 |
| --- | --- |
| `/`、`/login` | 员工使用企业账号或单点登录。本地管理员可在「其他登录方式」下切换到「本地管理员登录」。[调整登录方式](docs/console.md#设置登录方式) |
| `/changePassword` | 使用当前目录密码修改密码。 |
| `/forgotPassword`、`/recover?operation=unlock` | 使用所在目录域启用的恢复方式验证身份，再重置密码或解锁。 |
| `/serviceCenter`、`/security`、`/history` | 查看本人账号状态、管理安全方式和查看本人操作记录。可用项目取决于部署配置。 |
| `/console/` | 获明确授权的员工从账号菜单进入，完成独立的管理台多因素验证后按角色工作。本地管理员直接打开 [管理台登录页](docs/console.md#激活和恢复管理员登录) `/console/login/`。 |
| `/console/settings/` | 系统管理员在[原文件模式](docs/file-config.md)下编辑配置、预览差异、备份和回档。仍使用数据库托管的部署见[旧版配置管理](docs/managed-config.md)。 |
| `/console/notifications/` | 使用配置中心的系统管理员查看通知配置、预演和投递结果。 |

[文档首页](docs/README.md) · [员工使用说明](docs/employee.md) · [安全说明](SECURITY.md)

## 选择部署方式

| 场景 | 部署方式 |
| --- | --- |
| 在 Linux 单机安装与维护 | 使用 Linux 安装包加载应用与代理镜像，通过向导或现成 YAML 初始化，使用 `sspp` 管理服务、备份及版本切换。[Linux 安装包](docs/linux-install.md) |
| 单台主机或希望直接从源码部署 | 使用 Docker Compose 构建应用和 Nginx 镜像，可通过向导生成配置或直接维护 YAML。[Compose 部署](docs/deployment.md) |
| 升级已有部署 | 先备份部署配置和管理数据，再检查目标版本的回调、迁移及已发布配置兼容性。[升级与回退](docs/upgrade.md) |

开始前准备员工访问的 HTTPS 地址和证书、目录的 LDAPS 地址和信任链，以及专用目录服务账号。选用外部认证时，再准备相应的企业应用或 OIDC 客户端。

### 用向导首次安装

安装向导在本机受限端口运行。按页面填写站点、目录和认证参数，通过只读 LDAP 预检后创建首个本地系统管理员。保存一次性管理员激活码和引用环境变量的 `config.yaml`，再按所选部署方式启动应用并完成管理员验证器绑定。[首次安装向导](docs/setup.md)

### Docker Compose 使用 YAML 安装

在支持 `docker compose up --wait` 的主机上，进入源码根目录。首次安装时从模板准备配置。

```bash
# 在项目根目录创建仅当前用户可读的初始配置。
umask 077
cp .env.example .env
cp conf/config.yaml.example conf/config.yaml
```

1. 在 `.env` 设置 `HOME_URL` 为员工实际访问的 HTTPS 来源。需要从其他主机访问时，将 `HOST_IP` 改为对应的网卡地址。若使用非默认 HTTPS 端口，同时填写 `HOME_URL` 中的端口和 `HOST_HTTPS_PORT`。
2. 在 `conf/config.yaml` 填写目录、认证入口和账号映射。使用 `openssl rand -hex 32` 生成 Django 签名密钥，将结果写入 `.env` 的 `DJANGO_SECRET_KEY`。目录密码及平台密钥通过模板中的环境变量注入。[应用配置模板](conf/config.yaml.example)
3. 将 HTTPS 证书和私钥放入 `run/nginx/certs/`，核对 `.env` 中的文件名。目录使用私有 CA 时，将 CA 文件放入 `run/ldap/certs/`，在应用 YAML 中引用容器内的 `/run/sspp/ldap-ca/` 路径。按部署指南设置配置、证书和私钥的读取权限。[配置路径与文件权限](docs/deployment.md)

构建应用并运行只读预检。

```bash
# 核对 Compose 配置，构建应用镜像，再静态检查部署 YAML。
docker compose config --quiet
docker compose build password-self-service
docker compose run --rm --no-deps password-self-service python manage.py doctor
```

启用了管理数据库时，完成数据库迁移后再启动服务。[管理数据库与迁移](docs/console.md#启用和迁移)

```bash
# 完成所需的数据库迁移后启动服务，并查看服务状态。
docker compose up -d --build --wait
docker compose ps
```

用配置中的 HTTPS 地址访问 `/healthz`。返回 `{"status": "ok"}` 后，打开首页核对工具和认证入口，再用获准的账号验证目录读写。[部署预检](docs/doctor.md)

## 配置目录与身份

### 接入 LDAP 目录

在 `ldap` 下设置目录类型、LDAPS 地址、员工搜索基准 `base_dn` 和服务账号凭据。目录登录及当前密码改密会验证员工自己的目录凭据。重置和解锁的写入使用受委派服务账号。为服务账号限定员工 OU 或子树，只授予启用功能所需的权限。生产配置要求校验证书及主机名，并在启动时严格检查服务账号权限。

| 目录 | 配置要点 |
| --- | --- |
| Active Directory | `ldap.type` 设为 `ad`，默认使用 `ntlm`，也支持 `simple`。AD NTLM 在满足客户端条件时自动启用 LDAPS 通道绑定。目录对象使用 `objectGUID` 复核。[通道绑定配置](docs/directory.md#ad-ntlm-通道绑定) |
| OpenLDAP | `ldap.type` 设为 `openldap`，使用 `simple`。目录对象使用 `entryUUID` 复核。按实际 schema、ppolicy 和 ACL 配置锁定检测、密码修改和解锁权限。无锁定规则的域可保留改密和重置。[账号解锁能力](docs/directory.md#账号解锁能力) |

多个员工 OU 可以共用一个目录域。用 `ldap.scope` 指定允许或排除的 OU，也可以要求员工直接属于指定组中的任一组。部署运维员可在获授权的目录域检查单个账号的准入结果。[目录连接与员工范围](docs/directory.md) · [账号诊断](docs/console.md#账号诊断)

### 使用纯 Web 入口

在单目录部署中可使用下面的配置。已有配置中的 `auth.provider` 需留空或移除。

```yaml
auth:
  providers: []
  directory_login: true
```

当前域没有外部认证入口时，`directory_login` 缺省为 `true`。配置了外部入口时缺省为 `false`，可以显式开启目录登录。`oauth.home_url` 仍用来设置站点的 HTTPS 公开来源。持有目录登录会话的员工可以查看和管理本人账号，重置与解锁仍需完成相应的恢复流程。[多目录域](docs/realms.md) · [独立账号恢复](docs/recovery.md)

### 接入办公平台

通过 `auth.providers` 启用 `ding`、`wework`、`feishu` 或 `oidc`，在 `oauth_providers` 中填写对应凭据。多目录使用 `realms` 分别指定目录、凭据和认证入口。[办公平台入口与回调](docs/platform-integration.md) · [企业微信](docs/platform-wework.md) · [钉钉](docs/platform-ding.md) · [飞书](docs/platform-feishu.md) · [OIDC 与 Dex](docs/oidc.md)

- 在 `oauth.home_url` 填写员工访问的 HTTPS 来源，`oauth.redirect_url_prefix` 选择 `/resetPassword` 或 `/unlockAccount`。平台后台登记的地址须与实际回调精确匹配。
- 单目录只启用一种原有办公平台时，可登记 `https://pwd.example.com/resetPassword`。多目录、当前域开放多个入口或使用 OIDC 时，回调包含固定的 `entry`，例如 `https://pwd.example.com/resetPassword?entry=employees.wework`。未配置命名目录域的 OIDC 入口使用 `entry=default.oidc`。
- 增减目录域或认证入口之前，核对受影响平台的新旧回调地址并完成登记。受信任的自有认证适配器可用通用员工入口，回调按域和提供商区分。[多目录域](docs/realms.md#登记并分发入口) · [提供商扩展](docs/providers.md)
- 选择企业管理且唯一的身份字段。使用邮箱映射时，应用按前缀查找唯一登录名，再核对目录对象的完整 `mail`。将备用字段限制在已确认能唯一映射到员工账号的范围内。

## 功能与启用条件

单实例单工作进程可使用 `memory` 缓存。多进程或多实例使用共享 Redis 保存会话、一次性授权和限流状态。启用管理数据库时，单实例可选 SQLite，多实例使用 PostgreSQL。

| 需求 | 配置与操作 |
| --- | --- |
| 忘记密码或账号锁定时独立恢复 | 配置 `recovery.reset` 或 `recovery.unlock`。两项默认关闭，可按操作选择一组或多组验证方式。[恢复渠道和策略](docs/recovery.md) |
| 增加员工身份验证 | 按需开启短信、邮件验证码或 TOTP。员工 TOTP 需要管理数据库和独立的加密密钥。[二次验证与恢复](docs/factors.md) |
| 保护管理控制台 | 启用管理数据库，显式为目录账号或组授予角色。员工认证本身不授予管理权限。管理员须用一次性激活码绑定独立的管理台验证器。保留可用的本地应急管理员。[授权与管理台登录](docs/console.md#授权目录账号或组) |
| 审批重置或解锁 | 启用管理数据库及 `approvals.enabled`，设置适用的操作和目录域。审批员须在该域获 `approver` 角色，并使用可复核的本人目录身份。[审批](docs/approvals.md) |
| 查看操作记录与锁定趋势 | 启用控制台和管理数据库，按职责分配角色。审计支持按目录域查询和 CSV 导出，锁定分析基于导入的目录事件。[管理控制台](docs/console.md) · [审计](docs/audit.md) · [锁定分析](docs/lockout.md) |
| 从控制台管理配置 | [原文件模式](docs/file-config.md)直接维护部署使用的 config.yaml，支持预览、备份、重启和回档。已有数据库版本的部署请先完成迁移。[旧版配置管理](docs/managed-config.md) |
| 发送账号通知和密码提醒 | 操作及安全方式变更可使用邮件或办公平台。密码到期前和过期后的提醒还可使用短信，正式调度依赖共享 Redis。通知中心提供预演、受控测试和投递记录。审计 Webhook 使用独立的投递任务。[通知与 Webhook](docs/notifications.md) |
| 采集运行指标 | 启用 `/metrics`，在受控网络中用独立 Bearer 令牌采集。[Prometheus](docs/monitoring.md) |
| 使用组织品牌与支持信息 | 设置站点名称、标识、主题色与支持联系方式，可按目录域覆盖。[品牌配置](docs/branding.md) |

正式开放前，按启用的目录域和认证入口核对本人改密、重置、解锁及状态查询。若应用报告写入结果未知，先核对目录审计，再决定后续操作。[部署安全与异常处置](SECURITY.md)

自定义配置模块、目录适配器、认证和短信提供商及消息渠道的接入方式见[扩展开发指南](docs/providers.md)。

## 界面预览

![员工门户首页](docs/screenshot/home-desktop.png)

<details>
<summary>查看员工登录、服务中心、改密与恢复界面</summary>

![员工账号登录桌面界面](docs/screenshot/login.png)

![员工服务中心桌面界面](docs/screenshot/employee-desktop.png)

![桌面修改密码](docs/screenshot/change-password.png)

<img src="docs/screenshot/login-mobile.png" alt="移动端员工账号登录" width="310">
<img src="docs/screenshot/employee-mobile.png" alt="移动端员工服务中心" width="310">
<img src="docs/screenshot/reset-password.png" alt="移动端重置密码" width="310">

<img src="docs/screenshot/recovery.png" alt="移动端选择恢复验证方式" width="310">
<img src="docs/screenshot/security.png" alt="移动端个人安全中心" width="310">

</details>

<details>
<summary>查看管理控制台与审批</summary>

![管理控制台概览](docs/screenshot/management.png)

![管理控制台审批界面](docs/screenshot/approval.png)

</details>

## 许可证

项目采用 [Apache-2.0](LICENSE) 许可。随项目分发的第三方组件和素材适用各自的许可与版权声明。
