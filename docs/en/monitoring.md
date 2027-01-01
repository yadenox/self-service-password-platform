# Prometheus monitoring

[简体中文](../monitoring.md) · **English** · [Documentation](README.md)

The application disables `/metrics` by default. To collect metrics, enable them in the application YAML and configure the same dedicated token for the application and Prometheus. Use a Bearer token of at least 32 characters.

```yaml
monitoring:
  metrics:
    enabled: true
    token: '${SSPP_METRICS_TOKEN}'
```

## Configure scraping

Compose deployments expose `/metrics` through the application's HTTPS endpoint. Pass `SSPP_METRICS_TOKEN` to the application as a secret, for example in a protected `.env` file, then recreate the application container. The scraper reads the same token from a file readable only by the scraping process and sends it in the `Authorization: Bearer <token>` header. Restrict scrape access according to your deployment's boundaries.

The example below scrapes one application instance. Replace the target hostname, port, and token file path. If the application's certificate uses a private CA, set `tls_config.ca_file` in the scrape job. In a deployment with multiple instances, configure a separate target for each instance so that a single scrape address always reaches the same instance. [Prometheus scrape configuration](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#scrape_config) · [HTTP authentication and TLS](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#http_config)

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

`up{job="sspp"} == 1` indicates a successful scrape. If the endpoint returns `404`, check whether metrics are enabled and whether the request uses the correct port. For `401`, check the token and Bearer authorization header. For `503`, check the application logs and metrics directory permissions. A successful scrape shows that the application responds to scrape requests. Check the results of LDAP, Redis, and management database operations to assess those services.

The image's default Gunicorn startup command creates a separate `PROMETHEUS_MULTIPROC_DIR` for each application container. Each scrape aggregates counters and histograms from the workers in that container. If you run multiple Gunicorn workers directly, give the application instance a new, empty directory with write permissions before starting Python. [Prometheus Python multiprocess mode](https://prometheus.github.io/client_python/multiprocess/)

## Metrics

| Metric | Meaning |
| --- | --- |
| `up`, `sspp_application_available` | Prometheus records the scrape result in `up`. The application reports `sspp_application_available=1` when it successfully responds to an authenticated scrape. |
| `sspp_http_requests_total` | Request counts by fixed route group and HTTP status class. |
| `sspp_authentication_attempts_total`, `sspp_authentication_duration_seconds` | OAuth callback counts, outcomes, and durations. |
| `sspp_write_requests_total`, `sspp_write_request_duration_seconds` | Outcomes, failure categories, and durations for password change, reset, and unlock requests. |
| `sspp_directory_writes_total` | Outcomes of writes submitted to the directory. An unlock attempted after a password reset is counted separately. `unknown` indicates that the write outcome needs verification. |
| `sspp_notification_deliveries_total` | Send outcomes for operation notifications from the application. `sent` means the sending API accepted the request. |
| `sspp_expiry_notification_deliveries_total` | Send outcomes recorded by expiry reminder jobs that use shared Redis. With other cache modes, check the job report. |
| `sspp_account_unlocks_total` | Successful unlock counts. `repeat` indicates that the same account in the same directory realm was successfully unlocked within the preceding 24 hours. |
| `sspp_repeated_lockout_accounts` | When the management database is enabled, the number of accounts with multiple lockouts in the past 24 hours, based on imported lockout events. |

Metric labels use fixed categories such as operation, route, and outcome. The metrics omit account names, realm names, client addresses, authorization credentials, and raw provider errors.

Expiry reminder counts and counts of repeatedly locked accounts come from shared storage. When multiple instances in one deployment report these values, take the maximum. Sum the application's own request and operation counts across instances. Resetting the Redis metric keys restarts expiry reminder counts from zero.

## Notification job status

After publishing notification settings, check the loaded versions under **Scheduled Jobs** (定时任务) in the Notification Center. The Web row describes the process serving the page. The persistent scheduler and external jobs submit their own reports to shared Redis. Check each job's report to verify that the scheduler loaded the intended configuration, even when the Web process responds to Prometheus scrapes.

The persistent scheduler reports every 15 seconds, including while scanning the directory or sending notifications. Its report shows as stale after 90 seconds. Version reports for a systemd timer that runs every minute remain valid for three minutes. External scheduled jobs report the version they loaded when they run. Their reports show as stale if the last observation is more than two days old.

For an external one-off job, the timer starts when the job attempts to send. If there is still no completion record after 30 minutes, the Notification Center shows **Execution Result Unconfirmed** (执行结果待确认). Check the deployment system to see whether the job is still running and review its delivery records. The page shows the final result when the job reports completion.

When the restart controls have persistent scheduler checks enabled, the agent checks the expected version and the report from the current process. For Compose it uses the container start time. For native systemd it checks the current service invocation ID. The report confirms that the scheduler is running. To see whether a particular send has finished, check the recent jobs and delivery records. [Notification scheduling](notifications.md#daily-scheduling)

## Alert examples

The example uses `sspp` as the scrape job name. The write failure rate rule evaluates the ratio only when there have been at least 20 operations in ten minutes.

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

If an alert reports an unknown write outcome, use the application and directory audit records from the same period to verify the actual outcome before deciding how to proceed. The repeated lockout alert depends on which events were imported. [Audit](audit.md) · [Lockout diagnosis](lockout.md)
