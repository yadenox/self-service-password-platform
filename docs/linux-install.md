# Linux 安装包

**简体中文** · [English](en/linux-install.md) · [文档首页](README.md)

Linux 安装包用于在单台主机运行应用和 HTTPS 反向代理。可以用首次安装向导创建本地系统管理员，也可以直接提供应用 YAML。Redis、外部 PostgreSQL、LDAP 和所需的认证或通知服务由部署环境提供。从源码构建请参考 Docker Compose 部署指南。[Docker Compose 部署](deployment.md)

## 准备主机和部署文件

- 选择与主机架构对应的安装包。用同一版本的 `SHA256SUMS` 核对归档，确认输出中相应文件为 `OK`，再解压。
- 准备可运行 Docker 和 Compose 2.30.0 或更高版本的 Linux 主机，以及有权安装并管理容器的本地运维账号。已有可用 Docker 时沿用现有引擎。若需要安装依赖，先确认主机满足对应发行版和内核要求。
- 准备员工访问的 HTTPS 来源及其证书链和私钥，以及目录的 LDAPS 地址、信任链和专用目录服务账号。使用真实 HTTPS 地址配置外部认证回调。[目录接入](directory.md) · [认证接入](platform-integration.md)
- 准备权限为 `0600` 的部署环境文件，每行一个 `KEY=value`，用单独一行写注释。值按原样传给应用。向导读取的目录凭据和可选功能变量见[首次安装向导](setup.md)。首次安装时未提供 `DJANGO_SECRET_KEY`，安装器会生成并保存它。已有部署继续保管并使用原签名密钥。
- 正式服务默认绑定主机的 `127.0.0.1`。需要从其他主机访问时，在环境文件中将 `HOST_IP` 设为业务入口所在网卡的 IP。默认 HTTP 和 HTTPS 端口分别为 80 和 443，自定义时设置 `HOST_HTTP_PORT` 和 `HOST_HTTPS_PORT`，保持 HTTPS 入口端口与公开来源一致。

下面以 `amd64` 安装包为例。替换版本和路径后，在受控目录执行。

```bash
sha256sum --ignore-missing --check SHA256SUMS
mkdir sspp-vX.Y.Z-linux-amd64
tar -xzf sspp-vX.Y.Z-linux-amd64.tar.gz -C sspp-vX.Y.Z-linux-amd64
cd sspp-vX.Y.Z-linux-amd64
sha256sum --strict --check SHA256SUMS
```

### 联网和离线安装

联网包从制品配置指定的镜像仓库拉取应用和代理镜像。无法访问镜像仓库时，选用同版本、同架构的 `-offline.tar.gz` 包。离线包携带应用和代理镜像，以及用于安装 Docker 和 Compose 的依赖归档。转运前核验完整性，在目标主机解压后沿用下面的安装步骤。

只有当主机确需安装 Docker 或 Compose 时，才在安装命令加 `--install-deps`。已有可用的本地 Docker Unix 套接字和相容 Compose 插件时，安装器会复用。联网安装按固定版本取得依赖，离线安装默认从包内 `dependencies/docker/` 取用。若依赖单独交付，追加 `--dependency-dir /secure/path/docker-dependencies`。首次安装引擎要求运行中的 systemd，并具备 Docker 所需的 Linux 内核和网络能力。安装器识别 Ubuntu 22.04/24.04、Debian 12/13，以及 Rocky Linux、AlmaLinux 和 RHEL 的 9/10 系列，涵盖 `amd64` 与 `arm64`。

离线包解决镜像和安装依赖的获取。应用运行时，主机仍需能够访问所配置的 LDAP、数据库、缓存以及已启用的身份认证和通知服务。

## 安装

在解压生成的目录运行安装命令。示例使用默认安装目录 `/opt/sspp`。如改用其他目录，在首次安装追加 `--prefix`，提供无符号链接的绝对路径。后续命令使用对应目录中的 `bin/sspp`。同一主机有多套部署时，为每套使用独立目录、监听端口和 `--project-name`，并依次运行一次性向导。

HTTPS 证书和私钥可用命令参数导入，也可提前放入安装目录的 `certs/https/server.crt` 和 `certs/https/server.key`。回环监听且未提供证书时，安装器可生成有效期 30 天的自签名证书。非回环监听只有显式指定 `--self-signed` 才可生成。正式部署请使用客户端信任的证书。

### 使用首次安装向导

```bash
sudo bash ./install.sh --env /secure/path/deployment.env \
  --home-url https://pwd.example.com \
  --tls-cert /secure/path/server.crt --tls-key /secure/path/server.key \
  --setup
```

如果 LDAPS 使用私有 CA，在首次安装时添加 `--ldap-ca /secure/path/directory-ca.pem`。安装器将证书导入 `/run/sspp/ldap-ca/ca.pem` 对应的宿主机位置。若未提供 `LDAP_CA_CERTS_FILE`，安装器会在首次创建环境文件时将它设为该容器内路径。

向导仅在部署主机的 `127.0.0.1:8765` 上可访问。远程运维通过受控通道转发到自己的本机回环地址。读取一次性安装令牌后，在浏览器打开 `http://127.0.0.1:8765/` 并填入表单。填写站点与目录参数，运行只读预检。预检通过后先下载备份，再用本地管理员密码完成初始化。[首次安装向导](setup.md)

```bash
sudo /opt/sspp/bin/sspp setup-token
```

将下载的配置安全传回部署主机，然后启动正式服务。继续使用向导初始化的管理数据库和原环境文件。

```bash
sudo /opt/sspp/bin/sspp install --config /secure/path/config.yaml
```

若向导已初始化 SQLite，安装器会拒绝再次启动向导。使用下载或备份的配置继续部署。

向导生成的 YAML 默认使用文件配置，管理数据库继续保存管理员、安全方式和审计等数据。用下载的 YAML 完成本次首次安装时，安装器默认授权当前实例使用文件代理。宿主机满足代理要求时，安装器自动启动代理。代理不可用时，本地系统管理员可以在 `/console/settings/` 只读查看配置。显式设置 `SSPP_FILE_CONFIG=0` 会关闭文件配置入口。

### 使用现成 YAML

复制[应用配置模板](../conf/config.yaml.example)，在副本中填写 LDAP、认证入口、管理数据库和已有证书的容器内路径。保留独立的 YAML 和部署环境文件。

启用本地 SQLite 管理数据库时，将 `control.database.name` 指向 `/var/lib/sspp/control.sqlite3`，文件会保存在安装目录的 `data/` 下。改用 PostgreSQL 时，填写外部管理库的连接配置。私有数据库 CA 可放在安装目录的 `certs/ldap/`，在 `control.database.sslrootcert` 引用 `/run/sspp/ldap-ca/` 下的文件。

```bash
sudo bash ./install.sh --env /secure/path/deployment.env \
  --home-url https://pwd.example.com \
  --tls-cert /secure/path/server.crt --tls-key /secure/path/server.key \
  --config /secure/path/config.yaml
```

从实际 HTTPS 入口核对 `/healthz`，确认返回 `{"status":"ok"}`。启用了控制台时，验证首个管理员可以登录。使用获准员工账号核对实际启用的登录、改密、重置与解锁流程，并查看相关目录审计。[员工使用说明](employee.md) · [管理控制台](console.md)

## 日常维护

默认安装目录下，`config/.env` 保存部署变量，`config/config.yaml` 保存应用配置，`certs/` 保存证书，`data/` 保存本地管理数据，`releases/` 保存版本文件，`backups/` 保存备份。修改配置时编辑安装目录中的文件，先预检再重启。包内样例用于准备初始配置。

| 命令（省略 `sudo /opt/sspp/bin/sspp`） | 用途 |
| --- | --- |
| `status`、`version` | 查看服务状态、当前版本。 |
| `start`、`stop`、`restart` | 启动、停止或重新启动服务。启动时校验配置和 HTTPS 代理，按需执行管理数据库迁移，最多等待 120 秒通过容器健康检查。 |
| `logs --tail 100 app`、`logs --tail 100 proxy` | 查看应用或代理日志。可加 `--follow` 持续查看。 |
| `doctor`、`doctor --online` | 静态配置预检，或额外执行 LDAPS 只读探测。可加 `--json` 输出结构化结果，多域在线检查加 `--realm NAME`。[部署预检](doctor.md) |
| `config validate`、`config export` | 校验部署配置，或导出用于核对配置结构的脱敏摘要。恢复配置使用备份归档。 |
| `uninstall` | 停止并移除服务，保留安装目录中的配置、数据、备份和已安装版本。若需要重新启用，从相应的解包目录运行 `install.sh` 并使用原安装目录。 |

使用现成 YAML 安装或升级时，安装器沿用该实例的配置模式和环境设置。数据库覆盖模式下，`SSPP_MANAGED_CONFIG=0` 或 `1` 优先于 YAML。启用了数据库覆盖的旧实例需要先迁移已发布的配置，再授权代理写入文件。升级会保留旧模式，供运维人员选择切换时间。[从数据库覆盖模式切换](file-config.md#从数据库覆盖模式切换)

## 配置中心重启

### 文件配置读写

宿主机代理只处理该安装目录中的 `config/config.yaml`。代理要求运行中的 systemd、`/usr/bin/python3` 3.9 或更新版本，以及由 root 管理且其他用户无法写入的安装路径和上级目录。安装器为当前实例生成服务配置，其余实例继续沿用各自的权限。

对于现成 YAML 或首次安装时未启动代理的实例，确认 `control.enabled: true`，完成旧数据库覆盖迁移（如有），然后在安装目录的 `config/.env` 设置 `SSPP_FILE_CONFIG=1`。应用已健康运行时，执行以下命令。

```bash
sudo /opt/sspp/bin/sspp doctor
sudo /opt/sspp/bin/sspp restart-control enable
sudo /opt/sspp/bin/sspp restart-control status
```

启用命令在应用容器中只读挂载套接字目录，并重建当前运行的应用容器。`status` 显示 `active` 后，在配置中心核对表单和完整 YAML 是否可编辑。如提示当前发行目录缺少代理，从**同一已安装版本**的原始展开包补齐。命令会校验包和已安装版本记录。

```bash
sudo /opt/sspp/bin/sspp restart-control enable --package /path/to/extracted-release
```

保存并应用时，代理在安装目录的 `config/backups/` 保留上一个文件，然后写入新配置并重建应用容器。预检、启动或健康检查失败时，代理会尝试恢复旧文件并重新启动。配置中心可查看应用结果，也可选择备份回档。需要停止网页写入和重启时，在宿主机停用代理。保留现有文件模式设置即可继续只读查看。运维人员仍可在宿主机编辑 YAML，预检后运行 `sspp restart`。[文件配置与回档](file-config.md)

```bash
sudo /opt/sspp/bin/sspp restart-control disable
```

代理未就绪时，先查看 `sspp restart-control status`。实例名由安装路径决定，默认路径可用以下命令定位代理日志。

```bash
sspp_restart_unit=$(systemd-escape --path --template=sspp-restart@.service -- /opt/sspp)
sudo journalctl --unit "$sspp_restart_unit" --lines 100 --no-pager
```

### 旧版数据库覆盖

继续使用数据库覆盖的实例，可以用同一组 `restart-control` 命令启用或停用网页重启。保留原有数据库模式和 `SSPP_FILE_CONFIG` 设置。代理只负责重启，按配置中心的发布和回滚流程确认运行版本。停用后由运维人员运行 `sspp restart`。[重启应用使配置生效](managed-config.md#重启应用使配置生效)

新发布使应用无法启动时，在安装目录的 `config/.env` 将 `SSPP_MANAGED_CONFIG` 设为 `0`，运行 `sspp doctor` 校验 YAML，再运行 `sspp restart` 恢复访问。该步骤保留数据库中的已发布版本。

准备重新启用托管配置时，先找到当前安装的应用容器。以下命令使用默认安装路径。

```bash
sspp_project=$(sudo cat /opt/sspp/.project-name)
sudo docker ps --filter "label=com.docker.compose.project=$sspp_project" \
  --filter "label=com.docker.compose.service=app" --format '{{.ID}} {{.Names}}'
```

将 `APP_CONTAINER` 替换为上一步确认的应用容器 ID。先用状态命令核对版本，再按实际情况调整回滚参数。本例在仍发布版本 `3` 时重新发布版本 `2`。这两条命令只为该次管理操作使用 `SSPP_MANAGED_CONFIG=1`。

```bash
sudo docker exec -e SSPP_MANAGED_CONFIG=1 APP_CONTAINER python manage.py managed_config_status
sudo docker exec -e SSPP_MANAGED_CONFIG=1 APP_CONTAINER python manage.py managed_config_rollback 2 --expected-version 3
```

回滚成功后，在 `config/.env` 恢复原先的托管配置设置，再运行 `sspp restart` 并核对健康端点及运行版本。[回滚和启动恢复](managed-config.md#回滚和启动恢复)

## 定时密码到期提醒

先配置共享 Redis 和所选目录域的提醒范围与投递渠道。向导和旧配置均保持定时发送关闭。可先用 `reminders run --realm default` 预演，核对符合条件的人数。命令中的 `default` 换为实际目录域。[到期提醒](notifications.md)

在部署 YAML 的 `notifications.expiry.schedule.realms` 明确列出允许定时发送的目录域。可在配置中心维护定时启停、时间和 IANA 时区。示例将在指定时区每天 09:00 检查 `default` 目录域。

```yaml
notifications:
  expiry:
    schedule:
      enabled: true
      time: '09:00'
      timezone: 'Asia/Shanghai'
      realms: ['default']
```

发布配置后重启服务，再安装并启用 systemd 定时器。

```bash
sudo /opt/sspp/bin/sspp reminders enable
sudo /opt/sspp/bin/sspp reminders status
```

定时器每分钟检查一次，应用运行时才执行。日程按目录域和当地日期记录，重复触发不会再次发送。应用错过计划分钟时，等待下一天或由管理员核对送达状态后手工处理。`reminders run --realm default --send` 显式执行一次发送。

用 `sudo /opt/sspp/bin/sspp reminders disable` 停止定时器。准备卸载时也先执行此命令。

## 备份与恢复

```bash
sudo /opt/sspp/bin/sspp backup
sudo /opt/sspp/bin/sspp restore /secure/path/sspp-backup.tar.gz
```

`backup` 默认在安装目录的 `backups/` 下生成带版本和 UTC 时间的归档。可用 `--output FILE` 指定输出路径。归档包含应用 YAML、部署环境文件、HTTPS 证书与私钥、LDAP CA，以及采用本地 SQLite 时的管理数据库一致性副本。完整 SQLite 备份会临停应用与代理，完成后恢复原先在运行的服务，请安排维护窗口。备份文件权限为 `0600`，复制到其他存储时同样限制访问。

`restore` 会检查归档格式、校验和及 SQLite 副本。执行前需已安装归档对应的版本，当前数据库类型、SQLite 文件路径或 PostgreSQL 目标也须与归档一致。当前 YAML 中的目录等业务设置有误时，仍可用归档恢复，但当前文件须能解析，数据库目标须能从现有配置确定。

工具会完整校验归档中的应用配置，恢复前先备份当前配置与本地数据，然后切换至归档版本并启动服务。恢复失败时会尝试恢复操作前的版本和数据，只重启操作前正在运行的服务。选择仅包含配置的备份时，备份和恢复都使用 `--config-only`。使用外部 PostgreSQL 时，须以该模式执行，另用数据库自身的备份工具保存和恢复管理库，并保证数据库与应用版本相容。

备份不包含 LDAP 目录中的密码或锁定状态，也不包含外部 Redis 或其他独立服务的数据。

## 升级与回滚

准备并校验升级目标版本的归档，解压到新的目录。暂停配置发布、到期提醒、Webhook 和独立通知任务，等正在运行的任务结束。确认备份可用。使用目标包里的 `sspp` 执行升级，使旧环境也能使用新版预检。下例沿用默认 `/opt/sspp`，自定义安装目录时追加 `--prefix` 指定原目录。涉及外部 PostgreSQL 时，先完成外部库备份和版本兼容性检查，再在升级或回滚命令追加 `--ack-external-db`。

```bash
PACKAGE=/secure/path/sspp-vX.Y.Z-linux-amd64
sudo bash "$PACKAGE/deploy/linux/sspp" upgrade "$PACKAGE"
```

安装器用目标镜像和实际配置检查当前发布版本，预检通过才停止旧服务。保存备份后会复核发布号，迁移完成后再在启动前检查一次。发现发布号变化时，查看发布记录并重新择定切换点。升级失败时，安装器会尝试恢复旧配置与本地数据并启动旧环境。若使用外部 PostgreSQL，请检查迁移有没有改变数据库结构，需要时先按数据库流程恢复，再启动相容的应用版本。

回滚命令选择已安装的旧版本，保留当前配置与管理数据，跳过数据库迁移。旧镜像带有 `managed_config_preflight` 时由该命令检查发布配置。支持配置中心的较早镜像使用自身启动时的配置校验。安装器会复核发布号并尝试启动旧版本，健康检查失败时会尝试恢复原版本。升级已改变数据库结构或产生新格式记录时，停止当前应用和通知任务，使用升级前的备份恢复管理数据及匹配的配置和密钥，再启动旧版本。下面的版本号仅作示例。

```bash
sudo /opt/sspp/bin/sspp rollback v1.0.0
```

备份、升级和恢复会在维护期间暂停当前实例已启用的文件代理。若控制台仍在应用或恢复文件，先等待结果再执行维护。切换到不支持 Linux 文件代理的旧版本时，代理保持停用，运维人员在宿主机维护配置。

切换后核对 HTTPS 健康端点、已启用的员工认证入口和控制台。目录中已经发生的密码变更和锁定状态由目录流程处置。[升级验收与回退](upgrade.md)

## 从源码制作交付包

在已构建同版本应用和代理镜像的环境中，使用仓库中的打包脚本。将 `SSPP_RELEASE_APP_IMAGE` 和 `SSPP_RELEASE_PROXY_IMAGE` 设为目标架构的两个镜像引用。发布联网包时，使用固定到摘要的引用，使安装时拉取相同镜像。

```bash
bash deploy/linux/build-release.sh --version v1.0.0 --arch amd64 \
  --app-image "$SSPP_RELEASE_APP_IMAGE" --proxy-image "$SSPP_RELEASE_PROXY_IMAGE" \
  --output ./dist
```

制作离线包时追加 `--offline --dependency-dir ./docker-dependencies-amd64`，并保证本地 Docker 已有相应的应用和代理镜像。依赖目录可以在联网的制品准备机上生成，也可用 `--source-dir` 提供已取得的固定版本文件。下面的输出目录需尚未创建。

```bash
bash deploy/linux/fetch-docker.sh --arch amd64 --output ./docker-dependencies-amd64
```

ARM64 包使用 `--arch arm64` 并提供相应镜像和依赖。同一版本的制品可使用同一个输出目录，各版本分别保存校验文件。

| 交付项 | 内容 |
| --- | --- |
| `sspp-vX.Y.Z-linux-<架构>.tar.gz` | 安装入口、管理命令、Compose 配置、应用和环境样例、版本、镜像引用、许可证及包内校验清单。 |
| `sspp-vX.Y.Z-linux-<架构>-offline.tar.gz` | 相同的安装文件，另附 `images/sspp-images.tar` 和 `dependencies/docker/`。 |
| `SHA256SUMS` | 随所交付归档一起提供的 SHA-256 校验文件。 |

发布流程从同一个标签检出，记录应用与代理镜像的来源提交并按架构核对归档。发布检查从本仓库已正式发布的 `vX.Y.Z` 标签中选择最接近的旧环境版本。需要改用更早的正式版本时，可设置仓库变量 `SSPP_PREVIOUS_RELEASE_TAG`。流程按架构下载旧版本离线归档并校验发布清单和包内版本。旧版本制品缺失或校验失败时，发布检查会失败。首次发布尚无旧版本归档，演练首次安装、备份与恢复。

已有旧版本归档时，发布检查使用隔离 OpenLDAP 和 SQLite 安装旧版本，再升级至目标版本，最后用升级前的备份恢复旧镜像与数据。这个演练复用运行 Docker 的测试机。`--install-deps`、外部数据库备份恢复及现网认证接入在预发环境另行验收。生产配置、凭据、数据库备份及证书私钥由部署方单独提供。
