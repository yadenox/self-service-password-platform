# 部署预检

**简体中文** · [English](en/doctor.md) · [文档首页](README.md)

用 `doctor` 在启动前检查实际部署配置。命令优先读取 `APP_CONFIG_FILE`。未指定该项时，有 `APP_ENV` 则读取 `conf/config.<APP_ENV>.yaml`，否则读取 `conf/config.yaml`。建议用应用的环境变量、挂载和运行账号执行，以核对实际读取权限。

`doctor` 检查部署 YAML 和环境变量。仍使用旧版数据库覆盖的部署，在升级、替换部署 YAML 或退役扩展前，还需用目标应用版本执行[已发布配置预检](#已发布配置预检)。首次安装向导在创建管理员前检查主目录和服务账号权限，OpenLDAP 还会核对配置所需的 schema 属性。[向导预检范围](setup.md#预检范围)

## 静态检查

镜像构建完成后，可以在启动 Compose 服务之前运行预检。

```bash
# 在 Compose 部署目录用应用镜像及部署挂载检查 YAML。
docker compose run --rm --no-deps password-self-service python manage.py doctor
```

在已有 Python 运行环境中，也可以从项目根目录用部署环境执行。

```bash
# 在项目根目录使用应用的 Python 环境检查 YAML。
python manage.py doctor
```

默认检查配置格式、Django 启动配置、认证入口、恢复策略、缓存、外连代理、LDAP TLS 及本地路径权限。纯 Web 域无需配置外部提供商凭据。多域配置会依次检查各域，域内检查项以 `realms.<域名>.` 开头。按配置启用邮件、短信或个人安全方式时，检查相应的字段及管理数据库要求。静态检查结果不能代表已投递验证码或已完成员工绑定。[独立恢复](recovery.md)

启动配置校验报告遇到的第一个错误，独立的代理、路径和 LDAP 检查仍会继续。修复错误后重新运行。

AD 通道绑定检查项为 `ldap.ad.ntlm_channel_binding`。对 NTLM，静态报告核对客户端模式、LDAP 库能力和 LDAPS 证书校验配置。缺少启用条件时，`auto` 报告 `warning`，`required` 报告 `error`。显式关闭通道绑定时报告 `warning`，SIMPLE 与 `required` 同时配置时报告 `error`。[AD NTLM 通道绑定](directory.md#ad-ntlm-通道绑定)

启用管理数据库时，SQLite 检查数据库文件和上级目录权限。PostgreSQL 检查连接配置，以及显式配置的 CA 文件。静态检查不连接外部服务，也不创建应用日志、缓存目录或数据库表。Redis 和数据库的实际连接，在部署和迁移时另行确认。[Docker Compose 部署](deployment.md)

在能读取代理证书的受控主机上，可附加 `--tls-dir` 检查证书与私钥的格式及配对。文件名默认是 `server.crt` 和 `server.key`，按执行环境中的 `CERT_FILE_NAME` 和 `KEY_FILE_NAME` 覆盖。Compose 的 HTTPS 私钥由代理单独挂载，应用容器无需额外挂载该私钥。

```bash
# 在能读取反向代理证书和私钥的部署主机上检查文件配对。
python manage.py doctor --tls-dir ./run/nginx/certs
```

## 已发布配置预检

在替换旧服务前，用目标版本的程序、候选部署 YAML、实际环境变量、管理数据库和已有的 Django 签名密钥执行。`managed_config_preflight` 读取管理数据库，核对已发布版本、历史版本及草稿涉及的配置字段、模块依赖和凭据目标。它只读配置状态，不连接 LDAP 或消息服务。以下命令在目标程序的运行环境执行，若使用候选 YAML，请将 `APP_CONFIG_FILE` 指向该文件在目标进程内的路径。

```bash
# 检查候选部署文件，修复 error 后再继续。
python manage.py doctor
# 检查目标版本可否加载当前数据库中的发布配置，并记录 published_version。
python manage.py managed_config_preflight --json
```

当前已发布配置不兼容时，命令会以失败退出。历史版本和草稿不兼容时，以 `warning` 给出版本及字段，正常发布检查仍可通过。回滚时应选择可用的历史版本，过期或不兼容的草稿须撤回后重建。输出省略配置值和凭据。未启用托管配置时，报告 `skip`，版本号为 `0`。已启用但尚无发布时也使用版本号 `0`。首次安装用 `--allow-uninitialized` 检查尚未初始化的数据库，随后完成迁移。升级已有部署时直接执行预检。

替换服务前按记录的发布号再检查一次。将示例中的 `7` 换成首次检查记录的 `published_version`。切换前如果有新发布，重新检查候选版本和恢复路径。

```bash
# 确认当前发布版本仍与已核对的版本一致。
python manage.py managed_config_preflight --expected-version 7
```

[退役扩展模块](managed-config.md#退役扩展模块) · [升级与回退](upgrade.md)

## LDAPS 只读探测

静态检查通过后，可从实际应用网络使用 `--online` 核对目录连接。多域部署每次探测一个已配置的域，需要指定 `--realm`。单域部署可省略。

```bash
# 在 Compose 部署目录从应用网络探测 east 域的 LDAPS。
docker compose run --rm --no-deps password-self-service python manage.py doctor --online --realm east --json
```

命令会以所选域的服务账号通过 LDAPS 绑定，并读取 `ldap.base_dn` 对应的基本对象。连接验证服务器证书和主机名，查询不请求业务属性，也不执行目录写入。目录服务可能记录绑定和查询。主目录在初次网络连接阶段不可达时，可尝试已配置的只读副本。通过副本完成探测会返回 `warning`，使用主目录的写入流程仍需等主目录恢复。

在线探测可确认应用能否按当前客户端模式连接主目录并绑定服务账号。域控制器是否强制要求 CBT，需要目录管理员核对实际策略。启动服务时查看服务账号权限检查结果。初次上线，用专用员工账号核对搜索范围、目录登录或外部回调，并通过目录审计确认改密和解锁作用于预期账号。[目录配置](directory.md) · [Microsoft LDAP 通道绑定说明](https://learn.microsoft.com/en-us/windows-server/identity/ad-ds/ldap-channel-binding)

## 查看报告

增加 `--json` 可让自动化读取标准输出。报告中的 `mode` 为 `offline` 或 `online`，`ok` 表示是否通过，`checks` 每项包含 `id`、`status` 和 `message`。报告使用配置键定位问题，省略凭据、配置原文和远端错误详情。

| 退出码 | 含义 |
| --- | --- |
| `0` | 通过。报告可以包含 `warning` 或 `skip`。 |
| `1` | 存在 `error`，按报告修复后重试。 |
| `2` | 命令行参数无效。 |
