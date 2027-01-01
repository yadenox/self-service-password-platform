# Prometheus 监控

**简体中文** · [English](en/monitoring.md) · [文档首页](README.md)

应用默认关闭 `/metrics`。需要采集时，在应用 YAML 启用指标，并为应用和 Prometheus 配置同一个独立令牌。令牌至少 32 字符，使用 Bearer 令牌格式。

```yaml
monitoring:
  metrics:
    enabled: true
    token: '${SSPP_METRICS_TOKEN}'
```

## 接入采集

Compose 部署在业务 HTTPS 入口提供 `/metrics`。将 `SSPP_METRICS_TOKEN` 作为私密变量传给应用，例如写入受保护的 `.env`，再重建应用容器。采集端从仅采集进程可读的文件获取同一个令牌，并以 `Authorization: Bearer <token>` 发起请求。按部署边界限制采集访问。

以下是单应用实例的采集配置。替换目标域名、端口和令牌文件路径。业务证书使用私有 CA 时，可在采集任务的 `tls_config.ca_file` 配置 CA。多实例部署应配置独立采集目标，避免同一个抓取地址轮询不同实例。[Prometheus 采集配置](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#scrape_config) · [HTTP 鉴权与 TLS](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#http_config)

```yaml
scrape_configs:
  - job_name: sspp
    scheme: https
    metrics_path: /metrics
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/secrets/sspp-metrics-token
    static_configs:
      - targets: ['pwd.company.example:443']
```

抓取端显示 `up{job="sspp"} == 1` 时表示抓取成功。端点返回 `404` 时，检查功能是否启用以及是否请求了正确的端口。返回 `401` 时，核对令牌及 Bearer 请求头。返回 `503` 时，查看应用日志和指标目录权限。成功抓取用于判断应用能响应采集，LDAP、Redis 和管理数据库仍需根据各自的操作结果判断。

镜像按默认命令启动 Gunicorn 时，为每个应用容器创建独立的 `PROMETHEUS_MULTIPROC_DIR`，抓取时合并该容器内 worker 的计数和直方图。若直接运行多个 Gunicorn worker，在启动 Python 之前为实例设置新的空目录，并授予应用写权限。[Prometheus Python 多进程模式](https://prometheus.github.io/client_python/multiprocess/)

## 指标

| 指标 | 含义 |
| --- | --- |
| `up`、`sspp_application_available` | `up` 由 Prometheus 记录抓取结果。应用成功响应已鉴权的抓取时，上报 `sspp_application_available=1`。 |
| `sspp_http_requests_total` | 固定路由组和 HTTP 状态类别的请求计数。 |
| `sspp_authentication_attempts_total`、`sspp_authentication_duration_seconds` | OAuth 回调数量、结果和耗时。 |
| `sspp_write_requests_total`、`sspp_write_request_duration_seconds` | 改密、重置和解锁请求的结果、失败类别和耗时。 |
| `sspp_directory_writes_total` | 向目录提交写入的结果。重置后尝试的解锁单独计数，`unknown` 表示写入结果待核实。 |
| `sspp_notification_deliveries_total` | 应用内操作通知的发送结果，`sent` 表示发送接口已接受。 |
| `sspp_expiry_notification_deliveries_total` | 使用共享 Redis 时，到期提醒任务记录的发送结果。其他缓存模式查看任务报告。 |
| `sspp_account_unlocks_total` | 成功解锁计数，`repeat` 表示同一目录域内的同一账号在 24 小时窗口内曾成功解锁。 |
| `sspp_repeated_lockout_accounts` | 启用管理数据库时，根据已导入的锁定事件统计过去 24 小时内多次锁定的账号数。 |

指标标签限定为操作、路由和结果等固定类别。账号、域名、客户端地址、授权凭据和供应商错误原文省略。

到期提醒计数和重复锁定人数是从共享存储读取的值。同一部署的多个实例上报时取最大值。应用自身的请求和操作计数可跨实例求和。Redis 指标键被重置后，到期提醒计数从头累计。

## 通知任务运行状态

发布通知配置后，在通知中心「定时任务」核对加载版本。Web 行反映处理页面请求的进程，常驻调度器和外部作业则各自向共享 Redis 上报。Web 能响应 Prometheus 抓取时，仍应以任务自身上报确认调度是否加载目标配置。

常驻调度器每 15 秒独立上报，即使正在扫描目录或投递。超过 90 秒显示上报过期。每分钟运行的 systemd 定时器以 3 分钟为版本上报有效期。外部定时作业运行时报告实际加载版本，最近一次观测超过两天显示上报过期。

外部单次任务从本次发送尝试开始计时。超过 30 分钟仍没有结束记录时，通知中心显示「执行结果待确认」。此时可到部署系统核对任务是否仍在运行，并查看投递记录。任务随后上报结束结果时，页面会显示该结果。

重启控制启用了常驻调度器检查时，代理核对目标版本和本次进程的上报。Compose 以容器启动时间为准，原生 systemd 按本次服务运行标识核对。进程上报说明调度器正在运行。判断具体发送是否结束，还需查看最近任务和投递记录。[通知调度](notifications.md#日常调度)

## 告警示例

示例使用 `sspp` 作为采集任务名。写请求比例告警仅在十分钟内至少有 20 次操作时判断。

```yaml
groups:
  - name: sspp
    rules:
      - alert: SSPPScrapeUnavailable
        expr: up{job="sspp"} == 0
        for: 5m
      - alert: SSPPWriteFailureRate
        expr: |
          sum by (operation) (rate(sspp_write_requests_total{job="sspp",result="failure"}[10m]))
          / sum by (operation) (rate(sspp_write_requests_total{job="sspp"}[10m])) > 0.05
          and sum by (operation) (increase(sspp_write_requests_total{job="sspp"}[10m])) >= 20
        for: 10m
      - alert: SSPPDirectoryWriteUnknown
        expr: sum(increase(sspp_directory_writes_total{job="sspp",result="unknown"}[15m])) > 0
      - alert: SSPPRepeatedLockouts
        expr: max(sspp_repeated_lockout_accounts{job="sspp"}) > 10
        for: 10m
```

收到写入结果未知的告警时，根据同一时间段的应用审计和目录审计确认实际状态，再决定是否处理。重复锁定人数告警依赖导入事件的覆盖范围。[审计](audit.md) · [锁定诊断](lockout.md)
