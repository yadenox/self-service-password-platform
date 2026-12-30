# Docker Compose 部署

若要在控制台直接维护 config.yaml，请按[原文件模式](file-config.md)配置代理写入路径并完成旧覆盖项迁移。

Compose 从源码构建应用和 Nginx 镜像。Nginx 负责对外 HTTPS 和静态资源，Gunicorn 应用只在 Compose 网络内可达。Compose 中的服务名称分别为 `password-self-openresty` 和 `password-self-service`。升级时保留旧版本目录，通过同一项目名和数据卷验证目标版本及已发布配置。[升级与回退](upgrade.md) · [Linux 安装包](linux-install.md)

内置网关隐藏 Nginx 版本，并过滤上游的 `Server`、`X-Powered-By`、`X-Version`、`X-App-Version` 和 `X-Runtime-Version` 响应头。网关仍可能显示产品名。安装向导和开发服务隐藏 Python 与 WSGI 版本。即使在开发环境开启 `app.debug`，Web 服务也关闭 Django 技术错误页，排障时请查看服务日志。若前面还有负载均衡器或其他网关，请单独检查它们生成的响应头、重定向和错误页。

## 1. 准备环境和证书

在新部署的项目根目录准备环境文件。使用支持 `docker compose up --wait` 的 Docker Compose。

```bash
umask 077
cp .env.example .env
```

1. 在 `.env` 保持 `ENABLE_HTTPS=true`，将 `HOME_URL` 改为员工实际访问的 HTTPS 来源。如果公网端口不是 443，把端口写入 `HOME_URL`，并让 `HOST_HTTPS_PORT` 对应实际监听端口。默认 `HOST_IP=127.0.0.1`，需要其他主机访问时，填写服务应监听的宿主机地址并核对防火墙。
2. 把 `DJANGO_SECRET_KEY`、目录凭据和应用配置引用的其他凭据填入权限为 `0600` 的 `.env`。可用 `openssl rand -hex 32` 生成应用签名密钥。使用安装向导时，需要同时提供 `LDAP_LOGIN_USER` 和 `LDAP_LOGIN_PASSWORD`。按员工范围设置专用服务账号的搜索权限，并按需委派写入权限。[目录连接与权限](directory.md)
3. 把 HTTPS 证书链和私钥放进 `run/nginx/certs/`，默认文件名为 `server.crt` 和 `server.key`。证书应覆盖 `HOME_URL` 的主机名，私钥需能由 Nginx 无人值守读取。自定义文件名时，在 `.env` 设置 `CERT_FILE_NAME` 和 `KEY_FILE_NAME`。
4. 使用 LDAP 私有 CA 时，把 PEM CA 文件放进 `run/ldap/certs/`。允许应用运行组遍历证书目录并读取 CA，使用与目录证书匹配的 LDAP 主机名。向导通过 `LDAP_CA_CERTS_FILE` 读取容器内路径，例如 `/run/sspp/ldap-ca/company-ca.pem`。直接维护 YAML 时，将路径填入 `ldap.ad.tls.ca_certs_file` 或 `ldap.openldap.tls.ca_certs_file`。

## 2. 取得应用配置

### 从向导下载

向导只用于新部署。在同一个项目目录运行向导和正式 Compose 文件，使两个服务使用同一管理数据库。SQLite 默认使用 `control-data` 卷中的 `/var/lib/sspp/control.sqlite3`。使用 PostgreSQL 时，在 `.env` 设置 `SSPP_DB_ENGINE=postgresql`，并提供 `SSPP_DB_NAME`、`SSPP_DB_USER`、`SSPP_DB_PASSWORD`、`SSPP_DB_HOST` 及所需的端口和 TLS 参数。选用外部认证时，在启动向导前提供对应凭据。[首次安装向导](setup.md)

如果 PostgreSQL 使用私有 CA，可以将 CA 放在已挂载的 `run/ldap/certs/`，将 `SSPP_DB_SSLROOTCERT` 设为容器内的文件路径，并设置 `SSPP_DB_SSLMODE=verify-full`。

```bash
docker compose -f docker-compose.setup.yaml up --build setup
```

在同一项目的另一个终端读取一次性令牌。

```bash
docker compose -f docker-compose.setup.yaml exec -T setup cat /tmp/sspp-setup.token
```

用部署主机的浏览器打开 `http://127.0.0.1:8765/`。从其他机器管理时，通过 SSH 等受控通道把该回环端口转发到本机，保持向导端口仅本地可达。在表单输入令牌，填写配置并运行预检。站点 HTTPS 地址应与 `.env` 的 `HOME_URL` 一致。预检通过后先备份配置，再提交管理员密码。将下载的文件放至 `conf/config.yaml`，如设置了 `SSPP_CONFIG_FILE`，使用对应路径。向导退出后移除一次性容器并保留管理数据卷。

```bash
docker compose -f docker-compose.setup.yaml rm -f setup
```

### 直接维护 YAML

```bash
cp conf/config.yaml.example conf/config.yaml
```

在 `conf/config.yaml` 配置目录，并保持 `oauth.home_url` 与 `HOME_URL` 一致。纯 Web 部署让 `auth.providers` 为 `[]`，并留空或移除 `auth.provider`。启用外部平台时，配置对应的凭据和回调。[目录设置](directory.md) · [认证接入](platform-integration.md) · [多目录域](realms.md)

### 设置读取权限

应用容器以 `10001:10001` 运行，代理容器以 `101:101` 运行。在直接使用这些 UID/GID 的 Linux 主机上，可以用以下命令设置默认路径的文件权限。使用 rootless Docker 或用户命名空间时，按宿主机实际映射设置权限。

```bash
sudo chgrp 10001 conf/config.yaml
sudo chmod 0640 conf/config.yaml
sudo chgrp 101 run/nginx/certs run/nginx/certs/server.crt run/nginx/certs/server.key
sudo chmod 0750 run/nginx/certs
sudo chmod 0640 run/nginx/certs/server.crt run/nginx/certs/server.key
```

通过 `.env` 的 `SSPP_CONFIG_FILE`、`SSPP_TLS_DIR` 和 `SSPP_LDAP_CA_DIR` 可以改用其他宿主机路径。应用只读挂载 YAML 和目录 CA。Nginx 单独只读挂载 HTTPS 证书。即使使用系统信任的 LDAP CA，也应保留挂载用的目录。Compose 反代会覆盖转发头，应用 YAML 可保留样例对 `TRUST_PROXY_HEADERS` 的引用。

## 3. 选择缓存和管理数据库

| 部署方式 | 缓存 | 管理数据库 |
| --- | --- | --- |
| 单应用实例、单 Gunicorn worker | 可保留 `cache.backend: memory` 和 `APP_REPLICAS=1`、`GUNICORN_WORKERS=1`。应用进程重启后需要重新认证。 | 如启用管理功能，可用 SQLite 或外部 PostgreSQL。 |
| 多应用实例或多 Gunicorn worker | 使用共享 Redis。各实例使用相同的 `cache.key_prefix`，不同环境使用独立前缀。 | 多实例启用管理功能时，使用共享的外部 PostgreSQL。 |

使用 Redis 时，将 `cache.backend` 设为 `redis`，在 `cache.redis.url` 指定服务地址或通过样例引用的 `REDIS_URL` 提供。确认应用容器能访问 Redis 和外部数据库。Compose 文件包含应用和代理服务，Redis、PostgreSQL 由部署环境提供。

需要控制台、审批、个人联系方式、TOTP、个人恢复码或 Passkey 时，启用 `control.enabled` 并迁移管理数据库。SQLite 的 `control.database.name` 可设为 `/var/lib/sspp/control.sqlite3`。Compose 的 `control-data` 卷挂载在 `/var/lib/sspp`，重建容器会沿用该卷。PostgreSQL 在 `control.database` 下配置连接，使用独立管理库和配套备份。管理库及对应的加密密钥应一同纳入备份流程。[管理控制台](console.md) · [恢复策略](recovery.md) · [个人安全方式](factors.md)

## 4. 构建、预检和启动

```bash
docker compose config --quiet
docker compose build
docker compose run --rm --no-deps password-self-service python manage.py doctor
```

先修复预检报告中的错误。需要核对 LDAPS 可达性时，可在同一应用容器配置下进行只读探测。[部署预检](doctor.md)

已启用 `control.enabled` 时，用当前构建的应用镜像初始化或迁移管理数据库。向导已在同一数据库完成迁移时，可直接启动。接下来使用向导创建的管理员或按命令行流程创建首位管理员。[创建管理员并授权](console.md#创建管理员并授权)

```bash
docker compose run --rm --no-deps password-self-service python manage.py migrate --noinput
```

启动服务后，通过实际对外域名访问健康端点。在下面的命令中替换域名和端口。

```bash
docker compose up -d --wait
docker compose ps
curl -fsS https://pwd.company.example/healthz
```

返回 `{"status": "ok"}` 表示 HTTPS 请求已通过代理到达应用。用专用账号按实际配置核对目录登录或外部回调、当前密码改密、重置和解锁。启用了独立恢复、审批或通知时，也要检查这些流程。用目录审计确认写入对象、操作和结果。[员工入口](employee.md)

## 5. 启用配置中心

向导下载的 YAML 默认启用配置中心。直接维护 YAML 的部署启用管理数据库并完成迁移后，可以设置 `control.managed_config: true`。旧配置省略此项时继续直接使用 YAML。原有的 `.env` 设置 `SSPP_MANAGED_CONFIG=0` 或 `1` 优先于 YAML。重建容器后，通过正式 HTTPS 地址登录 `/console/settings/`。发布和回滚后的配置由新进程加载。默认在部署目录运行以下命令，也可选用宿主机代理发起重启。

```bash
docker compose up -d --force-recreate --wait
```

配置中心的状态检查和回滚命令可以在独立应用容器内执行。下面先查看当前发布版本，再以从版本 `3` 回滚到历史版本 `2` 为例。执行前替换为部署的实际版本号。

```bash
docker compose run --rm --no-deps password-self-service python manage.py managed_config_status
docker compose run --rm --no-deps password-self-service python manage.py managed_config_rollback 2 --expected-version 3
```

回滚成功后重建服务，检查应用版本和健康端点。如果管理库或已发布配置损坏，可先由 YAML 恢复启动。[配置发布与故障恢复](managed-config.md)

### 可选配置中心重启

Linux 单机可部署宿主机重启代理，让系统管理员从配置中心发起重启。保持默认设置时，配置发布后仍可用本节的 Compose 命令手动重启。使用 Linux 安装包的部署按[安装包手册](linux-install.md#配置中心重启)操作。

普通 Compose 与原生 systemd 默认共用本机 Unix 套接字 `/run/sspp-restart/control.sock`，单台主机选择一种部署方式。代理及调用的脚本、systemd 单元和固定项目路径由 root 维护。限制这些文件的写权限。示例单元会创建运行目录，Web 进程通过专用组访问套接字。若自定义位置，应用环境中的 `SSPP_RESTART_SOCKET` 必须是 Web 进程可访问的绝对路径，并指向代理实际监听的同一个套接字。禁止向 Web 容器提供 Docker 管理套接字。

#### 普通 Docker Compose

示例使用系统 Docker `/usr/bin/docker` 和本机 Docker 服务。从当前版本的源码目录，将代理脚本安装到服务单元指定的位置，再安装服务单元。

```bash
sudo install -d -o root -g root -m 0755 /usr/local/lib/sspp/restart
sudo install -o root -g root -m 0644 deploy/restart/agent.py deploy/restart/file_agent.py deploy/restart/wrapper.py /usr/local/lib/sspp/restart/
sudo install -o root -g root -m 0644 deploy/restart/sspp-restart-compose.service /etc/systemd/system/
sudoedit /etc/systemd/system/sspp-restart-compose.service
```

服务单元的示例 Compose 目录为 `/opt/sspp-dev`。将命令中的项目目录和 `.env` 路径改为实际绝对路径。项目目录、`.env`、所有引用的 Compose 文件及上级目录均由 root 管理，并限制非 root 用户的写权限。若用代理参数 `--compose-file` 指定文件，每个路径均须为绝对路径，并按实际加载顺序重复该参数。后续手工操作也须选用同一个 Compose 项目和同一组文件。

在项目 `.env` 设置以下文件列表。已经通过 `COMPOSE_FILE` 指定文件时，保留原有顺序，将重启覆盖文件追加到末尾。覆盖文件把宿主机套接字目录 `/run/sspp-restart` 只读挂载给 Web 容器。

```dotenv
COMPOSE_FILE=docker-compose.yaml:deploy/restart/compose.override.yaml
```

启动代理后，用同一 Compose 项目预检并重建 Web 容器。代理会同时重启该项目中已运行的 `expiry-scheduler`。

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now sspp-restart-compose.service
docker compose config --quiet
docker compose run --rm --no-deps password-self-service python manage.py doctor
docker compose up -d --force-recreate --wait password-self-service
sudo systemctl status sspp-restart-compose.service
```

登录配置中心，确认页面识别到重启控制，再按配置发布流程操作。代理不可用时，查看 `sspp-restart-compose.service` 的 systemd 状态与日志，核对 Web 容器挂载和应用运行组。停用时，先从 `COMPOSE_FILE` 去掉重启覆盖文件，用同一项目重建 Web 容器，再运行 `sudo systemctl disable --now sspp-restart-compose.service`。

#### 原生 systemd

已使用原生 Python 环境部署时，可参考 `deploy/restart/sspp-app.service` 确认应用以专用非 root 用户运行。按上节安装同版本的两个代理脚本，换用 `deploy/restart/sspp-restart-systemd.service`。用 root 编辑该单元，将应用工作目录、环境文件、Python 路径、服务单元、用户和组改为实际值。探针使用应用自己的回环端口和允许的 HTTP Host。HTTPS 反向代理部署按应用环境配置受信代理头。仅使用 HTTP 的开发部署可给包装器配置 `--health-scheme http`。

将代理的 `--gid` 与应用运行组的 GID 保持一致，示例为 `10001`。使用 SQLite 时，保证应用账号可写管理数据库及其数据目录。如有长期运行的调度单元，通过 `--scheduler-unit` 指定它的固定名称。代理只重启已运行的调度单元。

```bash
sudo install -o root -g root -m 0644 deploy/restart/sspp-restart-systemd.service /etc/systemd/system/
sudoedit /etc/systemd/system/sspp-restart-systemd.service
sudo systemctl daemon-reload
sudo systemctl enable --now sspp-restart-systemd.service
sudo systemctl status sspp-restart-systemd.service
```

用实际应用环境运行 `python manage.py doctor`，再在配置中心核对代理状态。停用时运行 `sudo systemctl disable --now sspp-restart-systemd.service`。手动生效时，重启自己的应用单元和长期运行的相关任务。[重启应用使配置生效](managed-config.md#重启应用使配置生效)

## 6. 定时密码到期提醒

首先配置共享 Redis、各目录域的提醒范围和投递渠道。用应用容器运行 `python manage.py remind_expiry --realm default` 预演。将 `default` 换为实际目录域。[到期提醒](notifications.md)

`notifications.expiry.schedule` 默认停用。启用前在 YAML 的 `realms` 列表指定需要发送的目录域。`time` 使用 `HH:MM`，`timezone` 使用 IANA 时区，例如 `Asia/Shanghai`。启停、时间和时区也可以在配置中心维护。

```yaml
notifications:
  expiry:
    schedule:
      enabled: true
      time: '09:00'
      timezone: 'Asia/Shanghai'
      realms: ['default']
```

使用 `expiry` profile 启动独立调度服务。该服务沿用应用的配置、CA 和管理数据库，按目录域和当地日期记录已执行的任务。发布或修改配置后用同一命令重建应用与调度容器。

```bash
docker compose --profile expiry up -d --build --force-recreate --wait
docker compose exec -T expiry-scheduler python manage.py schedule_expiry --status
```

使用 `docker compose --profile expiry stop expiry-scheduler` 停止调度服务。应用保持运行。下线调度服务时也可同时在配置中心关闭相应日程并发布。

## 7. 运行维护

启动或请求失败时，先查看容器状态和应用、代理日志。

```bash
docker compose logs --tail 100 password-self-service password-self-openresty
```

访问日志记录方法、路径和状态，省略 URL 查询参数和请求正文。应用同时输出脱敏审计。Compose 默认按每个容器最多 10 个、每个 30 MB 滚动，长期留存需另设采集和访问权限。[审计](audit.md) · [监控](monitoring.md)

更新 YAML、`.env` 或证书后，重建容器以应用变更，并重新核对健康端点和受影响的入口。使用内存缓存的部署应告知员工需要重新认证。

```bash
docker compose up -d --force-recreate --wait
```
