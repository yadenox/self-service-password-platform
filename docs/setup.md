# 首次安装向导

**简体中文** · [English](en/setup.md) · [文档首页](README.md)

首次部署时，可以从浏览器填写站点、单个 LDAP 目录和认证设置，预检通过后创建首个本地系统管理员。向导会下载 `config.yaml`，供正式应用使用。多目录域和高级恢复组合可在部署 YAML 中配置。已有管理数据库的部署沿用 YAML 和迁移流程。[多目录域](realms.md) · [独立账号恢复](recovery.md)

| 部署环境 | 操作入口 |
| --- | --- |
| Linux 安装包 | 用安装命令启动一次性向导，下载配置并沿用向导初始化的管理数据库。[Linux 安装包](linux-install.md) |
| Docker Compose | 从同一 Compose 项目启动一次性向导，下载配置后用该项目启动应用。[Compose 部署](deployment.md) |

## 启动前

- 准备员工访问的 HTTPS 地址、公开入口证书，以及主目录的 LDAPS 地址、信任链和专用目录服务账号。按员工搜索范围委派业务所需权限。[目录连接与权限](directory.md)
- 为向导和正式应用提供相同的部署变量。至少准备 `DJANGO_SECRET_KEY`、`LDAP_LOGIN_USER`、`LDAP_LOGIN_PASSWORD`。使用私有 CA 时，挂载可信证书并通过 `LDAP_CA_CERTS_FILE` 提供进程内路径。选择外部认证时，另准备对应的企业应用或 OIDC 客户端凭据。[认证接入](platform-integration.md) · [OIDC](oidc.md)
- 首次初始化需要专用空管理数据库。向导与正式应用必须使用同一个持久库。若为 SQLite，保留同一卷和文件路径。若为 PostgreSQL，使用同一数据库和连接配置。已有部署使用正常的迁移和控制台管理命令。[管理控制台](console.md)
- 向导默认生成单进程内存缓存配置。使用多个工作进程或应用副本时，在预检前提供共享 Redis 的 `REDIS_URL`。

从页面启用以下功能前，将对应变量加入受限的部署环境文件或 Secret。外部认证平台的凭据通过同一环境提供。

| 功能 | 部署变量 |
| --- | --- |
| 企业微信 | `WEWORK_CORP_ID`、`WEWORK_AGENT_ID`、`WEWORK_AGENT_SECRET` |
| 钉钉 | `DING_CORP_ID`、`DING_AGENT_ID`、`DING_APP_KEY`、`DING_APP_SECRET` |
| 飞书 | `FEISHU_APP_ID`、`FEISHU_APP_SECRET` |
| OIDC | `OIDC_ISSUER`、`OIDC_CLIENT_ID`、`OIDC_CLIENT_SECRET`、`OIDC_ALLOWED_EMAIL_DOMAINS`。多个允许的完整邮箱域名以逗号分隔，私有 CA 可通过 `OIDC_CA_CERTS_FILE` 指定。 |
| 邮件找回 | `SSPP_RECOVERY_EMAIL_ATTRIBUTE`、`SMTP_HOST`、`SMTP_FROM_EMAIL` 和所需的 `SMTP_PORT`、`SMTP_USER`、`SMTP_PASSWORD`、`SMTP_USE_TLS`、`SMTP_USE_SSL`。 |
| 短信找回 | `SSPP_RECOVERY_SMS_ATTRIBUTE`、`SSPP_SMS_PROVIDER`，以及供应商对应的 `SSPP_SMS_<供应商>_<字段>`。例如阿里云的 `sms.aliyun.access_key_id` 使用 `SSPP_SMS_ALIYUN_ACCESS_KEY_ID`。字段见[短信提供商](providers.md#短信提供商)。 |
| 动态口令找回 | `SSPP_TOTP_FERNET_KEY`，使用独立的 Fernet 密钥。 |

选用华为云时，将 `SSPP_SMS_PROVIDER` 设为 `huawei`，填写 `SSPP_SMS_HUAWEI_APP_KEY`、`SSPP_SMS_HUAWEI_APP_SECRET`、`SSPP_SMS_HUAWEI_SENDER` 和 `SSPP_SMS_HUAWEI_TEMPLATE_ID`。`SSPP_SMS_HUAWEI_API_URL` 可指定短信应用的 HTTPS 接入地址，由应用拼接发送路径。省略时沿用配置模板的地址。短信应用要求传签名时，设置 `SSPP_SMS_HUAWEI_SIGNATURE`。[短信提供商](providers.md#短信提供商)

### 自定义认证插件的部署变量

在应用和向导使用的构建中安装同一个认证插件，再为两者提供相同的部署变量。向导沿用插件已有的环境变量声明。对于没有单独声明变量名的 Schema 字段，使用 `SSPP_AUTH_<插件 ID>_<相对字段路径>`，转成大写并将点和连字符换为下划线。例如，`oauth_providers.example.client_secret` 对应 `SSPP_AUTH_EXAMPLE_CLIENT_SECRET`。文本和密钥以环境变量引用写入 YAML，公开整数、布尔值和用逗号分隔的字符串列表按其类型写入。插件若需要复杂的必填值，由部署人员在 YAML 中配置。[认证插件规范](plugins.md#适配器与配置入口)

### 自定义短信服务商的参数类型

选择短信找回时，向导按服务商声明读取参数。假设模块 ID 为 `example`，公开字段 `options.timeout` 声明为整数，`retry` 声明为布尔值，`token` 声明为凭据。

| 环境变量 | 示例输入 | 向导导出的 YAML 值 |
| --- | --- | --- |
| `SSPP_SMS_EXAMPLE_OPTIONS_TIMEOUT` | `10` | 整数 `10` |
| `SSPP_SMS_EXAMPLE_RETRY` | `false` | 布尔值 `false` |
| `SSPP_SMS_EXAMPLE_TOKEN` | 由部署环境提供 | `${SSPP_SMS_EXAMPLE_TOKEN}` |

布尔值可填 `true`、`false`、`1` 或 `0`。公开整数和布尔值在生成时写入，变更这些变量后请重新生成并预检。向导会提示需要修正的变量名。复杂列表和映射请在 YAML 中维护。

## 选择 OpenLDAP 禁用策略

选择 OpenLDAP 后，在「OpenLDAP 禁用状态」中选择目录实际用于判定员工账号禁用的规则。先向目录管理员核实生效的 schema 和员工账号状态如何维护。

| 选项 | 适用条件 |
| --- | --- |
| 账户过期（`shadowExpire`） | 员工账号使用 `shadowExpire` 表示到期。应用将已届满的正数日期值判为过期。 |
| 账户禁用（`nsAccountLock`） | 目录已定义 `nsAccountLock`，并使用该属性标记禁用。应用匹配 `true` 或 `1`。部分 OpenLDAP 部署不提供这个属性。 |
| 自定义禁用属性 | 目录使用其他属性标记禁用。填写 schema 中的属性名，再用逗号分隔实际的禁用值。匹配任意一项即判为禁用，比较时忽略大小写。 |

向导沿用模板中的 ppolicy 设置，通过 `pwdAccountLockedTime` 判断可解锁的状态。预检要求目录 schema 提供配置所用的锁定、禁用和密码策略属性。如果目录没有启用 ppolicy，或使用另一套锁定方法，请按实际配置使用 YAML 部署，并分别设置 `ppolicy`、`account_status.lock_detection` 和 `account_status.disable_detection`。[OpenLDAP 配置](directory.md#openldap)

## 填写并安装

1. 启动平台对应的一次性向导。直接运行 `python -m apps.setup` 时，默认在本机 `127.0.0.1:8765` 监听。使用容器时，从本机回环地址访问向导。不要把该端口纳入公开反向代理或对外服务。
2. 从向导进程所在环境的 `/tmp/sspp-setup.token` 文件读取安装令牌，打开 `http://127.0.0.1:8765/`，在表单中提交令牌。令牌使用一次后便从文件移除。安装会话最多持续到令牌签发后 30 分钟。令牌不要放进 URL、命令行参数或工单。
3. 填写员工访问的 HTTPS 地址、目录参数、登录与恢复方式，以及首个管理员的本地用户名。要限制员工准入，填写允许的 OU、排除的 OU 或允许组，每行一个完整 DN。保留至少一种登录方式。重置和解锁各自多选验证方式，员工须完成相应操作选中的全部方式。选择「运行预检」并核对结果。[限定员工 OU 和组](directory.md#限定员工-ou-和组)
4. 预检通过后，先用「备份 config.yaml」保存配置。输入首个管理员密码，再完成初始化。向导迁移管理数据库、创建拥有 `system` 角色的本地账号，并在成功页面显示一次性管理员激活码。私密保存该码，配置下载文件仅包含部署配置。
5. 按部署指南将下载文件放到应用读取的位置，保留同一管理数据库和部署环境变量。生成的配置使用环境变量引用密码和密钥。启动正式应用，核对健康端点，并在激活码的 30 分钟有效期内登录控制台，完成验证器绑定。[激活和恢复管理员登录](console.md#激活和恢复管理员登录)

### 预检范围

向导先校验应用配置，再通过 LDAPS 检查主目录的服务器证书和主机名、服务账号绑定、员工查询基准的可读性和服务账号的组成员权限。OpenLDAP 还会检查 schema 中是否定义所需的员工查询、账号状态、组或找回属性。预检不读取员工个人属性值，服务账号需要能读取 schema。若报告缺少属性，核对目录实际定义和向导所选规则。

预检只读目录，不验证员工条目是否都已填写这些属性，也不试写密码或锁定状态。外部身份平台和验证码投递不在预检范围内，部署后按启用的功能验证。

## 安装后

确认一次性安装进程及其端口转发已关闭，再通过正式 HTTPS 入口进行业务验收。用获准的目录账号核对登录、当前密码改密及已启用的找回或解锁流程。[部署安全](../SECURITY.md)

向导生成的 `config.yaml` 启用管理控制台和原文件模式，设置 `control.file_config: true`、`control.managed_config: false`。系统管理员完成管理台验证后可在配置中心查看受支持的字段。使用通用 Compose 或原生 systemd 时，先配置宿主机文件代理，再在部署环境设置 `SSPP_FILE_CONFIG=1`，即可从控制台保存和应用。使用 Linux 安装包时，按安装指南核对文件代理状态。未授权写入或代理不可用时，配置中心提供只读字段视图。[原文件模式与宿主机代理](file-config.md) · [Linux 安装包](linux-install.md)

手工从[应用配置样例](../conf/config.yaml.example)安装时，要使用管理控制台，请启用 `control.enabled`、配置管理数据库并完成迁移，再创建系统管理员。样例已设置 `control.file_config: true`。保留样例同目录的 `config.schema.json`，VS Code 的 YAML 扩展即可根据样例首行关联配置结构。[管理控制台](console.md)

令牌过期且管理数据库仍为空时，可以重新启动一次性向导。若最后一次提交超时或没有收到下载，先核对管理数据库和管理员账号是否已经初始化。已有表的数据库会阻止向导再次初始化。此时保留数据库，用已备份的配置走正常的部署和迁移流程。激活码丢失或过期时，可通过受控运维命令为未绑定的管理员重新签发。[创建管理员并授权](console.md#创建管理员并授权)
