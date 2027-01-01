# Audit queries, exports, and retention

[简体中文](../audit.md) · **English** · [Documentation](README.md)

The default logging configuration sends structured audit events to standard error. Once `control.enabled` is on and the database migrations have run, audit events are also stored in the management database. Use the same event ID to match records for external authentication, directory sign-in, directory changes, approvals, MFA, and administrative actions in the logs and in the management console. [Enable the management console](console.md#enable-the-console-and-run-migrations)

## View and export audit events

Sign in to the management console and open **Audit** (审计) in a directory realm where you have the `auditor` role. You can filter by event, result, date, or digest. The time column uses UTC, and filters use UTC for both the start and end dates, inclusive. Display labels follow the interface language. Use the raw values in the list to match events in the logs and CSV exports.

Select **Export CSV** (导出 CSV) to download the current filtered results. The export retains the original column names and event values. It requires a valid management console session and CSRF validation. The application first records the export event in the current directory realm. If the audit write fails, the export stops. The CSV contains redacted digests and must still follow the organization's access control and retention policies.

Account and directory target digests are computed using the directory realm and application key. Use the digests to correlate events within the same realm. After a key rotation, new records use new digests. Audit events retain a defined set of operation, result, and reason codes. They omit passwords, verification codes, session identifiers, upstream authorization codes, and contact details.

After an employee signs in, `/history` filters recent events by the current realm and the stable identifier of their own directory object. It displays the time, operation, and result of each event. [Employee service center](employee.md#view-activity-history)

## Purge expired records

`control.audit_retention_days` sets the retention period and defaults to 90 days. Each cleanup command requires a single directory realm that exists in the configuration. Use `default` for deployments without named realms. The commands run in preview mode by default. Check the record count, then add `--execute` to remove the qualifying records.

| Command | Records eligible for removal |
| --- | --- |
| `purge_audit` | Audit events created before the retention cutoff. |
| `purge_approvals` | Expired approvals whose creation, expiration, decision, and consumption timestamps, where present, all fall before the retention cutoff. |
| `purge_webhooks` | Webhook deliveries that were delivered, failed permanently, or were discarded before the retention cutoff. Pending deliveries and retries are retained. |
| `purge_notice_delivery` | Notification delivery records past the retention period and outside the reminder window, along with eligible run summaries. [Notification Center and delivery records](notifications.md#notification-center-and-delivery-records) |

```bash
python manage.py purge_audit --realm default
python manage.py purge_audit --realm default --execute
python manage.py purge_approvals --realm default
python manage.py purge_approvals --realm default --execute
python manage.py purge_webhooks --realm default
python manage.py purge_webhooks --realm default --execute
python manage.py purge_notice_delivery --realm default
python manage.py purge_notice_delivery --realm default --execute
```

Add `--days 180` to override the retention period for a single run. The accepted range is 1 to 3650 days. A preview only counts the eligible records. When cleanup runs, deletion and cleanup auditing take place in the same transaction. A failed audit write rolls back the deletion.

During an upgrade, stop the old webhook delivery process before running the migrations. Start the new process after the migrations finish. The retention period for existing deliveries in a terminal state starts at the time of migration. For new deliveries, it starts when the delivery reaches its final state. Set retention for standard error logs and exported CSV files in the log collection or archiving system.
