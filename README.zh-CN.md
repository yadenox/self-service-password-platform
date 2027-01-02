# Self-Service Password Platform

**简体中文** · [English](readme.md)

[![最新版本][badge-release]][project-release]
[![测试][badge-test]][project-test]
[![集成测试][badge-lab]][project-lab]
[![官网工作流][badge-website]][project-website-workflow]
[![许可证][badge-license]][project-license]
[![GitHub 星标][badge-stars]][project-stars]

账号自助服务平台可自托管，支持 Active Directory（AD）和 OpenLDAP。员工可按组织策略修改密码、重置忘记的密码或解锁账号。启用企业微信或飞书后，员工可沿用当前办公账号登录门户，无需再次输入目录密码。办公平台可能要求确认授权，恢复操作也可能需要追加验证或审批。

[项目官网][project-website] · [本地试用（需要检出源码）](docs/demo.md) · [Linux 安装](docs/linux-install.md) · [Docker Compose 部署](docs/deployment.md) · [安全说明](SECURITY.md)

[文档首页](docs/README.md) · [集成指南](docs/README.md#集成指南) · [界面语言](docs/internationalization.md)

[项目介绍（HTML）](website/index.html?lang=zh-CN)

## 员工怎样恢复账号

- **忘记密码。** 员工从找回页面发起重置，完成所在目录域提供的一组验证。管理员可配置短信验证码、邮件验证码、验证器动态口令（TOTP）、个人恢复码和通行密钥（Passkey）。
- **从办公应用恢复。** 员工在企业微信或飞书工作台打开服务，在服务中心核对账号，选择当前可用的重置密码或解锁操作。

**飞书如何匹配目录账号**

员工授权后，飞书返回邮箱 `lin.xia@example.com`。如果当前目录域启用了邮箱映射，门户会用 `lin.xia` 查找账号，默认对应 AD 的 `sAMAccountName` 或 OpenLDAP 的 `uid`。候选账号须唯一、符合该域准入规则，且同一对象的 `mail` 包含完整邮箱。若 `mail` 只有 `lin.xia@example.net`，门户拒绝本次登录。[映射员工账号](docs/platform-integration.md#映射员工账号)

截图和录屏使用本地模拟身份。[员工操作图文指南](docs/employee.md#选择账号操作)

[短信验证码演示](docs/screenshot/sms-recovery-demo.mp4) · [邮件验证码演示](docs/screenshot/recovery-demo.mp4) · [动态口令、恢复码和通行密钥演示](docs/screenshot/recovery-factors-demo.mp4) · [企业微信重置与飞书解锁演示](docs/screenshot/workplace-demo.mp4)

| 短信找回 | 企业微信服务中心 |
| --- | --- |
| <a href="docs/screenshot/sms-request.png"><img src="docs/screenshot/sms-request.png" alt="短信验证码找回页面" width="360"></a> | <a href="docs/screenshot/wecom-center.png"><img src="docs/screenshot/wecom-center.png" alt="通过模拟企业微信身份进入员工服务中心" width="360"></a> |

## 系统架构

员工门户和管理控制台共用一个 Django 应用。平台负责核验身份、检查操作权限和记录结果，员工账号与密码由所在的企业目录管理。

![平台架构图。员工和管理员经 Nginx、Gunicorn 访问 Django，应用按目录域执行策略，通过适配器连接企业目录、身份提供方和消息服务。](docs/architecture.svg)

- **总部与分支分别设定策略。** 可将总部 AD 与分支 OpenLDAP 放入不同目录域，分别设置员工 OU 和组范围、认证入口与找回策略。员工进入管理台还需要明确授权和独立验证。[配置目录域](docs/realms.md#配置目录域)
- **按能力接入外部服务。** 应用启动时发现随镜像交付的适配器。字段声明用于生成表单说明和校验规则，模块示例也可在 YAML 编辑器中补入。
- **排查反复锁定。** 导入 AD 4740 事件后，按目录域查看锁定分析。有原始日志权限的运维人员可用控制台显示的账号或来源代号定位对应记录。[用原始事件核对来源](docs/lockout.md#用原始事件核对来源)
- **预览配置变更后再应用。** 应用启动时读取 `config.yaml` 并解析环境变量引用。启用宿主机文件代理后，管理员可用表单或 YAML 编辑，核对差异后应用并重启。代理保存备份供回档，Web 容器无需访问 Docker 套接字。[配置中心日常操作](docs/file-config.md#日常使用)

[查看架构大图](docs/architecture.svg) · [以密码重置为例了解处理流程](docs/README.md#一次密码重置如何完成) · [插件开发](docs/plugins.md)

## 访问入口

| 入口 | 用途 |
| --- | --- |
| `/`、`/login` | 员工使用企业账号或单点登录。本地管理员可在「其他登录方式」下切换到「本地管理员登录」。[调整登录方式](docs/console.md#设置登录方式) |
| `/changePassword` | 使用当前目录密码修改密码。 |
| `/forgotPassword`、`/recover?operation=unlock` | 使用所在目录域启用的恢复方式验证身份，再重置密码或解锁。 |
| `/serviceCenter`、`/security`、`/history` | 查看本人账号状态、管理安全方式和查看本人操作记录。可用项目取决于部署配置。 |
| `/integrations/teams/` | 从 Teams 个人标签页打开门户，再使用当前目录域的 Entra 员工入口登录。[Teams 应用包](docs/teams-app.md) |
| `/console/` | 获明确授权的员工从账号菜单进入，完成独立的管理台多因素验证后按角色工作。本地管理员直接打开 [管理台登录页](docs/console.md#激活和恢复管理员登录) `/console/login/`。 |
| `/console/settings/` | 系统管理员查看配置。启用文件写入后，可通过表单或 YAML 修改配置、预览差异并从文件备份回档。[直接维护 config.yaml](docs/file-config.md) |
| `/console/notifications/` | 使用配置中心的系统管理员查看通知配置、预演和投递结果。 |

[文档首页](docs/README.md) · [员工使用说明](docs/employee.md) · [安全说明](SECURITY.md)

## 选择部署方式

| 场景 | 部署方式 |
| --- | --- |
| 在 Linux 单机安装与维护 | 使用 Linux 安装包加载应用与代理镜像，通过向导或现成 YAML 初始化，使用 `sspp` 管理服务、备份及版本切换。[Linux 安装包](docs/linux-install.md) |
| 单台主机或希望直接从源码部署 | 使用 Docker Compose 构建应用和 Nginx 镜像，可通过向导生成配置或直接维护 YAML。[Compose 部署](docs/deployment.md) |
| 升级已有部署 | 先备份部署配置和管理数据，再验证目标版本。使用数据库覆盖的部署可先演练导出当前生效配置。[升级与回退](docs/upgrade.md) · [迁移数据库覆盖](docs/file-config.md#从数据库覆盖模式切换) |

开始前准备员工访问的 HTTPS 地址和证书、目录的 LDAPS 地址和信任链，以及专用目录服务账号。选用外部认证时，再准备相应的企业应用或 OIDC 客户端。

生产环境通过 HTTPS 提供服务，连接目录时使用 LDAPS 并校验证书及主机名。目录服务账号只授予已启用操作所需的权限。开放自助服务前，按目录域设置恢复策略和限流，对需要复核的操作启用审批，并开启审计以便追溯结果。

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

通过 `auth.providers` 启用 `ding`、`wework`、`feishu`、`larksuite`、`oidc` 或 `entra`，在 `oauth_providers` 中填写对应配置。多目录使用 `realms` 分别指定目录、凭据和认证入口。Microsoft Entra ID 员工登录需要分配企业应用，并在目录中维护专用匹配属性。[办公平台入口与回调](docs/platform-integration.md) · [企业微信](docs/platform-wework.md) · [钉钉](docs/platform-ding.md) · [飞书](docs/platform-feishu.md) · [Lark 国际版](docs/platform-feishu.md#接入-lark-国际版) · [OIDC 与 Dex](docs/oidc.md) · [Microsoft Entra ID](docs/oidc.md#microsoft-entra-id)

获授权的 Slack 工作区或 LINE WORKS 租户可分别通过 `slack`、`lineworks` 接入员工登录。使用 `saml` 接入 SAML 2.0 身份提供方时，为每个目录域登记专用回调。使用 Teams 个人标签页前，先配置 Entra 员工登录，再安装 Teams 应用包。[Slack 与 LINE WORKS 员工登录](docs/workplace-signin.md) · [SAML 2.0](docs/saml.md) · [Teams 应用包](docs/teams-app.md)

- 在 `oauth.home_url` 填写员工访问的 HTTPS 来源，`oauth.redirect_url_prefix` 选择 `/resetPassword` 或 `/unlockAccount`。平台后台登记的地址须与实际回调精确匹配。
- 单目录只启用一种原有办公平台时，可登记 `https://pwd.example.com/resetPassword`。多目录、当前域开放多个入口或使用 OIDC、Lark、Entra 时，回调包含固定的 `entry`，例如 `https://pwd.example.com/resetPassword?entry=employees.wework`。未配置命名目录域时，通用 OIDC 使用 `entry=default.oidc`，Entra 使用 `entry=default.entra`。
- 增减目录域或认证入口之前，核对受影响平台的新旧回调地址并完成登记。受信任的自有认证适配器可用通用员工入口，回调按域和提供商区分。[多目录域](docs/realms.md#登记并分发入口) · [提供商扩展](docs/providers.md)
- 选择由组织管理且能唯一对应目录账号的身份字段。前一字段缺失或为空时，应用才尝试备用字段。[映射员工账号](docs/platform-integration.md#映射员工账号)

## 功能与启用条件

单实例单工作进程可使用 `memory` 缓存。多进程或多实例使用共享 Redis 保存会话、一次性授权和限流状态。启用管理数据库时，单实例可选 SQLite，多实例使用 PostgreSQL。

| 需求 | 配置与操作 |
| --- | --- |
| 忘记密码或账号锁定时独立恢复 | 配置 `recovery.reset` 或 `recovery.unlock`。两项默认关闭，可按操作选择一组或多组验证方式。[恢复渠道和策略](docs/recovery.md) |
| 增加员工身份验证 | 按需开启短信、邮件验证码或 TOTP。员工通过外部入口登录后，可按策略用 RADIUS OTP 追加核验再重置密码或解锁。员工 TOTP 需要管理数据库和独立的加密密钥。[二次验证与恢复](docs/factors.md) · [短信提供商](docs/providers.md#短信提供商) · [RADIUS OTP](docs/radius.md) |
| 保护管理控制台 | 启用管理数据库，显式为目录账号或组授予角色。员工认证本身不授予管理权限。管理员须用一次性激活码绑定独立的管理台验证器。保留可用的本地应急管理员。[授权与管理台登录](docs/console.md#授权目录账号或组) |
| 审批重置或解锁 | 启用管理数据库及 `approvals.enabled`，设置适用的操作和目录域。审批员须在该域获 `approver` 角色，并使用可复核的本人目录身份。Teams 与 Slack 可发送链接至管理台的审批卡片。[审批](docs/approvals.md) · [审批卡片](docs/workplace-approvals.md) |
| 查看操作记录与锁定趋势 | 启用控制台和管理数据库，按职责分配角色。审计支持按目录域查询和 CSV 导出，锁定分析基于导入的目录事件。[管理控制台](docs/console.md) · [审计](docs/audit.md) · [锁定分析](docs/lockout.md) |
| 从控制台管理配置 | 表单和 YAML 编辑器共用 `config.yaml`。文件代理在预览确认后应用变更，保存备份并支持回档。[文件配置](docs/file-config.md) · [旧版数据库配置](docs/managed-config.md) |
| 发送账号通知和密码提醒 | 使用已配置的邮件和办公渠道投递通知，邮件可选 SMTP 或 Microsoft Graph。短信到期提醒需要支持相应用途的服务商。正式调度依赖共享 Redis。通知中心提供预演、受控测试和投递记录。审计 Webhook 使用独立的投递任务。[通知与 Webhook](docs/notifications.md) · [Microsoft Graph 邮件](docs/graph-mail.md) · [办公消息渠道](docs/notifications.md#独立办公消息渠道) |
| 采集运行指标 | 启用 `/metrics`，在受控网络中用独立 Bearer 令牌采集。[Prometheus](docs/monitoring.md) |
| 使用组织品牌与支持信息 | 设置站点名称、标识、主题色与支持联系方式，可按目录域覆盖。[品牌配置](docs/branding.md) |

正式开放前，按启用的目录域和认证入口核对本人改密、重置、解锁及状态查询。若应用报告写入结果未知，先核对目录审计，再决定后续操作。[部署安全与异常处置](SECURITY.md)

插件目录结构、配置、译文和安装方式见[插件开发规范](docs/plugins.md)。现有适配器的业务接口与兼容方式见[提供商扩展](docs/providers.md)。

## 界面预览

![员工门户首页](docs/screenshot/home-desktop.png)

<details>
<summary>查看员工登录、服务中心、改密、恢复与解锁界面</summary>

![员工账号登录桌面界面](docs/screenshot/login.png)

![员工服务中心桌面界面](docs/screenshot/employee-desktop.png)

![桌面修改密码](docs/screenshot/change-password.png)

<img src="docs/screenshot/login-mobile.png" alt="移动端员工账号登录" width="310">
<img src="docs/screenshot/employee-mobile.png" alt="移动端员工服务中心" width="310">
<img src="docs/screenshot/reset-password.png" alt="移动端重置密码" width="310">

<img src="docs/screenshot/recovery.png" alt="移动端选择恢复验证方式" width="310">
<img src="docs/screenshot/unlock.png" alt="移动端账号解锁与验证方式选择" width="310">
<img src="docs/screenshot/security.png" alt="移动端个人安全中心" width="310">

</details>

<details>
<summary>查看管理控制台、多目录域配置与审批</summary>

![管理控制台概览](docs/screenshot/management.png)

![配置中心的多目录域与目录连接设置](docs/screenshot/realms.png)

![管理控制台审批界面](docs/screenshot/approval.png)

</details>

## 许可证

项目采用 [Apache-2.0](LICENSE) 许可。随项目分发的第三方组件和素材适用各自的许可与版权声明。

[badge-release]: https://img.shields.io/github/v/release/yadenox/self-service-password-platform
[project-release]: https://github.com/yadenox/self-service-password-platform/releases/latest
[badge-test]: https://github.com/yadenox/self-service-password-platform/actions/workflows/test.yaml/badge.svg?branch=master&event=push
[project-test]: https://github.com/yadenox/self-service-password-platform/actions/workflows/test.yaml
[badge-lab]: https://github.com/yadenox/self-service-password-platform/actions/workflows/lab.yaml/badge.svg?branch=master
[project-lab]: https://github.com/yadenox/self-service-password-platform/actions/workflows/lab.yaml
[badge-website]: https://github.com/yadenox/self-service-password-platform/actions/workflows/website.yaml/badge.svg?branch=master&event=workflow_dispatch
[project-website-workflow]: https://github.com/yadenox/self-service-password-platform/actions/workflows/website.yaml
[badge-license]: https://img.shields.io/github/license/yadenox/self-service-password-platform
[project-license]: LICENSE
[badge-stars]: https://img.shields.io/github/stars/yadenox/self-service-password-platform
[project-stars]: https://github.com/yadenox/self-service-password-platform/stargazers
[project-website]: https://yadenox.github.io/self-service-password-platform/?lang=zh-CN
