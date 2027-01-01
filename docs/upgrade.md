# 升级与回退

**简体中文** · [English](en/upgrade.md) · [文档首页](README.md)

升级前备份管理数据库、部署文件和配套密钥。原文件模式以正在部署的 YAML 为准，切换版本时带上相应的 YAML、环境文件和代理配置。要从旧版数据库覆盖切换到文件模式，先演练导出和核对候选配置。[迁移数据库覆盖](file-config.md#从数据库覆盖模式切换)

保留旧版托管时，配置中心可读取旧草稿和发布记录。支持注释的版本将编辑文本和参数一起加密保存。保存新格式记录后，如需回到无法读取该格式的旧程序，请同时恢复升级前的数据库备份。

升级前保留旧环境版本的应用和代理镜像、配置、证书及密钥引用，记录镜像摘要或 ID。Compose 部署还要保留旧版本的完整项目目录、项目名和数据卷。构建会复用原镜像标签时，给旧镜像另加回退标签，并保存引用这些标签的 Compose 覆盖文件。部分旧版本会从宿主机挂载源码、Nginx 配置和静态文件，回退时要从旧版本目录启动。启用了管理数据库时，保存与旧环境版本匹配的一致性备份，并保管 Django 签名密钥及已配置的员工 TOTP、个人联系方式、办公身份关联加密密钥。

先使用升级目标版本的配置模板建立一套可预检的部署，再对照旧环境保留需要迁移的目录范围、身份入口和任务调度。[Docker Compose 部署](deployment.md)

通过 Linux 安装包部署时，使用 `sspp` 管理应用备份和版本切换。[Linux 安装包维护](linux-install.md)

切换生产环境前，确认模拟渠道已关闭，生产数据和密钥与测试环境隔离。

## 核对配置和接口

| 升级点 | 切换前核对 |
| --- | --- |
| HTTPS 和 OAuth 回调 | 公开来源按实际域名和端口填写，旧式裸域名仅在生产按 HTTPS 解释。核对可信主机、代理转发头和平台登记的完整回调。多域、多入口和 OIDC 的回调包含 `entry`。[认证接入](platform-integration.md) |
| 纯 Web 或混合登录 | 只使用目录登录时，将 `auth.providers` 设为 `[]`，并留空或移除旧 `auth.provider`。仍在用办公平台或 OIDC 时，保留相应凭据。兼容的旧 `auth.provider` 仍可打开单一外部入口。有外部入口的域若也需要目录登录，显式设置 `directory_login: true`。[多目录域](realms.md) |
| LDAP 连接和权限 | 按域配置 LDAPS、证书及主机名验证。服务账号可读取员工身份和状态，只委派实际需要的重置与解锁权限。旧密码改密使用员工身份。配置只读副本时，写入仍通过主目录。[目录配置](directory.md) |
| 员工准入范围 | 默认沿用 `ldap.base_dn`。启用多 OU 允许、排除或直接组要求时，分别验证可用和应拒绝的账号，再核对命名冲突和目录 ACL。[限定员工 OU 和组](directory.md#限定员工-ou-和组) |
| 员工身份匹配 | 确认办公平台可读取成员状态，以及账号映射字段由组织管理并能唯一匹配员工。多域配置分别核对各域的目录范围和认证凭据。[多目录域](realms.md) · [OIDC](oidc.md) |
| 独立恢复 | `recovery.reset` 和 `recovery.unlock` 默认关闭。按需要启用并核对每组验证方式、联系人来源和审批。旧短信、邮件及 TOTP 的追加验证继续用在外部认证流程。[独立恢复](recovery.md) · [审批](approvals.md) |
| 缓存和旧会话 | 生产使用 Redis 或单进程、单实例内存缓存。原生产 `database` 或 `file` 缓存需迁移。为升级目标版本预留独立的 Redis 前缀或实例，切换后由员工重新发起认证。 |
| 管理数据库 | 控制台、审批、持久化审计、TOTP、个人联系方式、个人恢复码和 Passkey 需要管理数据库。按部署规模选择 SQLite 或 PostgreSQL，在启动服务前迁移。凭据和角色变更按目录域核对。[管理控制台](console.md) · [个人安全方式](factors.md) |
| 管理员多因素认证 | 为原有未绑定的管理员准备一次性激活码。启用管理库时，先备份和迁移，再用升级目标版本从受控终端签发。只凭本地密码无法完成首次绑定。[激活和恢复管理员登录](console.md#激活和恢复管理员登录) |
| 目录账号管理授权 | 现有本地管理员可继续登录。需要让员工使用目录身份进入管理台时，按目录域为账号或组显式授权，并逐人签发管理台激活码。普通员工及现有本地账号的目录绑定不会自动获得目录管理权限。[目录授权](console.md#授权目录账号或组) |
| 配置来源 | 核对 YAML 的 `control.file_config` 和 `control.managed_config`，再检查 `SSPP_FILE_CONFIG` 与 `SSPP_MANAGED_CONFIG` 环境变量。保留旧数据库覆盖时，记录发布号并核对目标版本。切换到文件模式时，先导出并验证等价性。[文件配置](file-config.md) · [旧版配置](managed-config.md) |
| 通知与监控 | 保留原先启用的渠道和到期范围。过期提醒、到期短信、员工安全方式变更通知、办公身份关联和新调度默认关闭。启用新调度时先暂停原计划，再核对时区、选域和 Redis。迁移后逐域预演，检查投递与去重记录，再开放发送。[通知](notifications.md) · [监控](monitoring.md) |

迁移旧 YAML 时可删除以下已停用的键。

- `ldap.search_filter_by_email`。适配器按目录身份匹配并复核 `mail`。通用的 `ldap.search_filter` 可留空，使用所选目录类型的内置过滤器。
- `ldap.auto_retry`、`ldap.max_retry_attempts` 和 `ldap.retry_delay`。写入结果未知时先核对目录审计。
- `security.session.regenerate_on_auth`、`security.oauth_code.prevent_replay` 和 `security.oauth_code.cache_used_codes`。应用在认证时轮换会话 ID，并拒绝重复使用的上游授权码。现有的 `security.oauth_code.code_ttl` 继续可用。
- `password_policy.check_history` 和 `password_policy.history_count`。密码历史交给目录策略。升级同时核对禁用密码字典的路径、权限和 UTF-8 编码，以及 `password_policy.forbidden_regex`。
- 原 YAML 的 `logging` 段。默认日志配置位于 `conf/logging_config.yaml`。通过 `APP_LOGGING_CONFIG_FILE` 自定义时，保留脱敏格式和审计记录器。

首页 `/` 提供操作入口，员工可继续使用 `/changePassword` 直接改密。启用了目录登录时，可访问 `/login`。保留旧外部认证时，继续通过 `/auth` 在当前浏览器会话中发起授权，也可使用按提供商区分的入口。如果原配置会自动跳转外部认证，使用 `app.landing_page: index` 和 `app.auto_redirect_in_mobile: false` 展示新首页。需要自定义标识和帮助信息时配置 `branding`，站点名称可继续使用 `app.title`。[员工门户](employee.md) · [品牌配置](branding.md)

已有重置和解锁调用方继续使用页面签发的短期本地凭证 `code`，并按 `POST /api/auth/status` 核对授权。重置请求需要 `confirm_password`，密码字段按原文处理。业务响应包含 `data.authorization_consumed: true` 时，再次提交前要重新验证。解锁响应同时包含 `data.identity_retained: true` 时，员工可在原有效期内继续查看账号状态。旧 `code` 已失效，后续重置请打开 `/resetPassword` 重新授权。通过独立恢复重置后，如账号仍锁定，需另行走解锁流程。保留旧外部认证时，结合 `data.unlock_status` 判断当次结果。[审批接口](approvals.md) · [独立恢复](recovery.md)

管理数据库包含个人恢复码、Passkey、已验证联系方式以及配置中心的草稿与发布记录。部署启用 `control.enabled` 时，启动升级后的应用前运行迁移。首次安装向导需要空管理数据库，升级沿用现有配置与迁移流程。旧环境版本存在缓存中的验证器恢复码时，未使用的缓存码在切换后失效，由管理员核验身份后重新签发。个人恢复码与管理员发放的验证器恢复码分别管理。[验证器与恢复码](factors.md)

## 切换步骤

下文的发布号和 `managed_config_preflight` 用于保留旧版数据库覆盖的部署。原文件模式使用 `doctor` 校验候选 YAML，并按实际部署方式重建应用和调度器。

1. 在独立目录准备升级目标版本，使用目标镜像和实际挂载的配置、凭据及数据库执行 `doctor` 与 `managed_config_preflight --json`。记录返回的 `published_version`，`0` 表示没有生效的发布版本。当前发布校验失败时先处理报告中的问题，草稿和历史版本的兼容问题在报告中单独列出。需要核对目录连通时按域运行 LDAPS 只读探测。确认备份可用于回退，管理库结构与各阶段使用的镜像相容。[部署预检](doctor.md)
2. 进入维护窗口后，关闭旧实例入口和配置发布，暂停到期提醒、Webhook 及独立通知任务，等已启动的任务结束，再停止旧应用。保存停写后的切换点备份，以 `--expected-version` 复核记录的发布号。复核成功后执行目标版本数据库迁移，在启动应用前再核对发布号。发现发布号变化时，重新核对配置并确定新的切换点。服务就绪后检查对外的 `/healthz`。
3. 按目录域使用专用账号，确认实际配置的目录登录或外部回调，以及本人状态、当前密码改密、重置和解锁。检查目录审计中的账号和结果。启用了独立恢复的域，验证每组恢复方式、授权到期和重复提交。启用了审批的域，再核对拒绝及撤销。使用个人安全方式或操作记录时，确认只能访问本人的数据。
4. 开放入口并让员工重新认证。核对已发送记录、去重范围、待投递事件及采集端权限。确认旧调度已停用，再恢复目标版本的提醒、Webhook 和指标采集。

Compose 在升级目标版本目录先构建镜像并预检。将 `PROJECT` 设为旧环境的项目名，沿用原管理数据卷。管理库此前未初始化时，首次和迁移前的预检可额外使用 `--allow-uninitialized`。

```bash
docker compose -p "$PROJECT" build
docker compose -p "$PROJECT" run --rm --no-deps --pull never password-self-service python manage.py doctor
docker compose -p "$PROJECT" run --rm --no-deps --pull never password-self-service python manage.py managed_config_preflight --json
```

预检通过后，在旧环境目录停写和备份。已使用 Compose 到期提醒服务时，在旧目录运行 `docker compose -p "$PROJECT" --profile expiry stop` 停止服务。然后回到升级目标版本目录，将 `PUBLISHED_VERSION` 设为首次预检返回的 `published_version`，逐条执行以下命令。管理数据库未启用时跳过 `migrate`。

```bash
docker compose -p "$PROJECT" run --rm --no-deps --pull never password-self-service \
  python manage.py managed_config_preflight --json --expected-version "$PUBLISHED_VERSION"
docker compose -p "$PROJECT" run --rm --no-deps --pull never password-self-service python manage.py migrate --noinput
docker compose -p "$PROJECT" run --rm --no-deps --pull never password-self-service \
  python manage.py managed_config_preflight --json --expected-version "$PUBLISHED_VERSION"
docker compose -p "$PROJECT" up -d --no-build --pull never --force-recreate --wait
```

启用控制台的旧环境完成迁移后，本地管理员可沿用已有登录和验证方式。尚未绑定管理台验证器的本地管理员使用 `python manage.py console_mfa --activate <管理员账号>` 签发激活码。计划启用目录管理员时，先完成显式授权和独立激活，分别核对目录账号及组成员的角色访问，并验证本地应急账号仍可登录。通过受控渠道交付激活码。[管理员登录](console.md#激活和恢复管理员登录)

## 回退

若应用版本未变化，只需回退配置，原文件模式可核对并恢复选定的 YAML 备份。旧版数据库托管部署可在配置中心回滚到适用版本，或由运维命令恢复 YAML 基线，随后重启服务。[文件回档](file-config.md) · [旧版配置回滚和启动恢复](managed-config.md)

出现写入对象错误、授权复用或异常目录写入时，先撤下新实例入口，暂停到期提醒和 Webhook，并保留应用、代理和目录审计。收到 `WRITE_RESULT_UNKNOWN` 时，先用时间、目录域和目标对象确认操作是否已生效，再安排处置。

从保留的旧版本目录启动旧镜像，恢复对应配置、宿主机挂载和回调登记。目标版本已改变管理库结构或写入新格式记录时，先停止目标应用及通知调度，恢复切换点的一致性备份及配套密钥，再启动旧应用。保留切换后的数据库供审计。有预检命令的旧版本，用旧镜像和即将启用的管理库复核发布配置。较早版本可先在隔离环境用旧镜像和恢复后的管理库验证启动和控制台。为旧环境启用干净的缓存空间，用专用账号复核身份与写入流程后再开放入口。已写入目录的密码和锁定状态按企业目录流程处理。
