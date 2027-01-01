# Operation notifications, password reminders, and webhooks

[简体中文](../notifications.md) · **English** · [Documentation](README.md)

After a successful password change, reset, or unlock, the application can notify the affected user by email or through an office platform. It checks the recipient against the directory object verified at the time of the write. A notification failure leaves the directory operation result intact. Reminders before and after password expiry can use email, SMS, or office platforms. All notifications are disabled by default. After enabling the channels in your deployment configuration, run a dry run for the relevant directory realm, verify delivery with a registered test account, and then schedule live sends.

## Notification Language and Application Time Zone

Set `SSPP_NOTIFICATION_LANGUAGE` in the deployment environment shared by the application and notification jobs. The default is `zh-hans`. Set it to `en` to use English for built-in account operation notices, verification method change notices, alerts sent to a previous backup email address, password expiry reminders, and administrator test sends. Page language is a separate setting. Your configured subjects and bodies, SMS provider templates, and template variables are preserved. The application continues to replace `{expires_at}` with the actual expiry date and time.

`SSPP_TIME_ZONE` accepts an IANA time zone name such as `Europe/London` and defaults to `Asia/Shanghai`. The application uses this zone to calculate reminder days and format expiry times in email, office messages, and SMS template parameters. Scheduled jobs trigger according to `notifications.expiry.schedule.timezone`, which has its own default of `Asia/Shanghai`.

Blank variables use their defaults. Invalid values fail configuration validation. After making a change, recreate the application container and any enabled scheduler container in a Compose deployment. With the Linux installation package, update `config/.env` under the installation directory and run `sspp restart` to recreate the containers. If you run the application directly under systemd, update its environment file and restart the service. Configure scheduled jobs to read the same environment.

## Email

Use `notifications.operations.enabled` to enable operation emails and `notifications.expiry.enabled` to enable expiry emails. Both default to disabled. The recipient address comes from the directory account's `mail` attribute. The application skips email if the attribute is missing, invalid, or has multiple values.

In `notifications.email`, set the SMTP `host`, `port`, `from_email`, and `timeout`. If authentication is required, set `host_user` and `host_password`. The sample configuration supplies the password through the `SMTP_PASSWORD` environment variable. Enable `use_tls` for STARTTLS or `use_ssl` for implicit TLS. Choose one of these options.

To send from a Microsoft 365 mailbox, set `SSPP_EMAIL_BACKEND=graph` in the deployment environment. Verification codes, operation notices, and expiry emails all use the selected backend. Follow the guide to authorize the application and configure the sender mailbox. [Microsoft Graph mail](graph-mail.md)

## Security method change notifications

With `notifications.security.enabled` enabled, employees can receive a notification after they link or unlink an authenticator, add or remove a passkey, generate backup recovery codes, or register, update, or delete a backup contact method. This feature uses channels enabled through `notifications.operations.enabled` or `notifications.office.operations.enabled`. After the change transaction commits, the application rechecks the directory identity and sends the change type through the managed recipient channels. It omits sign-in and verification credentials and excludes newly entered contact details from the recipient sources for this notification.

## WeCom, DingTalk, and Feishu

`notifications.office.operations.enabled` controls operation messages and `notifications.office.expiry.enabled` controls expiry messages. Both default to disabled. Set each platform's `recipient_attribute` to a dedicated attribute maintained by a directory administrator or controlled sync service. The application reads the platform's application credentials from `oauth_providers` in the current directory realm. You can configure multiple channels for one realm.

```yaml
notifications:
  office:
    operations:
      enabled: true
    expiry:
      enabled: true
    wework:
      recipient_attribute: 'officeWeWorkId'
    ding:
      recipient_attribute: 'officeDingId'
    feishu:
      recipient_attribute: 'officeFeishuOpenId'
```

The WeCom attribute stores the `userid` of a member within the application's visibility scope. The DingTalk attribute stores the employee's `userid` for the internal enterprise application. The Feishu attribute stores the `open_id` for the corresponding custom application, which also needs the bot feature and permission to send messages. [WeCom application messages](https://developer.work.weixin.qq.com/document/path/90236) · [DingTalk work notifications](https://open.dingtalk.com/document/isvapp/asynchronous-sending-of-enterprise-session-messages) · [Send Feishu messages](https://open.feishu.cn/document/server-docs/im-v1/message/create)

Once a platform accepts a request, use the platform's receipt to determine whether it was delivered. DingTalk lets you look up the result using the platform's task ID. [DingTalk work notification results](https://open.dingtalk.com/document/orgapp/gets-the-result-of-sending-messages-asynchronously-to-the-enterprise)

For multiple directory realms, put each platform's `recipient_attribute` under `realms.<realm>.notifications.office`. Keep both channel switches at the top level. Operation notifications and live reminders both check recipients against the primary directory.

### Standalone office messaging channels

You can use a messaging adapter installed with the deployment on its own for operation notifications, expiry reminders, or both. Set the channel's dedicated recipient attribute and application credentials under `notifications.office.<channel ID>` in the directory realm. With multiple realms, prefix the path with `realms.<realm>.`. Enable the top-level operation or expiry switch as needed. To disable that custom channel in a realm, clear its recipient attribute there. Configuration Center lists these fields by channel. Supply credentials through the deployment environment and reference them in YAML.

Choose the channels your organization uses. Each channel needs application credentials, authorized recipients, and a dedicated recipient attribute that matches your directory schema. [Teams, Slack, Google Chat, and Lark](global-channels.md) · [LINE WORKS, Mattermost, Webex, and WhatsApp](regional-messaging.md) · [Teams app package](teams-app.md)

Configure employee authentication and message delivery separately. After enabling an employee sign-in option for a platform, configure the messaging permissions and recipient source for each type of notification you plan to send. Standalone messaging channels use a dedicated attribute maintained by a directory administrator. Office account links established through employee sign-in apply to the three built-in platforms covered in the next section. [Messaging adapter declarations](providers.md#standalone-office-messaging) · [Office platform integration](platform-integration.md)

Once a public HTTPS address is configured, test sends and live reminders use the same rules to generate links. Office messages preferentially link to an enabled sign-in option with the same name in that realm. Built-in providers with dedicated paths continue to use those paths. Custom providers use the generic `/auth?provider=<ID>&realm=<realm>&next=serviceCenter` path. When there is no usable same-name sign-in option for the channel, the message links to the realm's web entry point for password change or recovery.

### Link office platform accounts

In AD and OpenLDAP deployments, enable and migrate the management database before setting `office_links.enabled`. Supply a dedicated Fernet key for `office_links.fernet_key` through an environment variable. Employees sign in through their directory realm's WeCom, DingTalk, or Feishu application. Once the platform confirms that the member is active and the application matches, and the directory identity is rechecked successfully, the system can store the member identity linked to the realm's stable directory identifier. Feishu links use the current application's `open_id`. Set `oauth_providers.feishu.tenant_key` to match the upstream tenant. The application skips Feishu linking when the tenant key is blank.

Expiry reminders prefer the administrator-managed `recipient_attribute`. If the dedicated attribute is unconfigured or empty, the reminder can use an existing trusted link in the same directory realm, tenant, and application. If the attribute has an invalid value or multiple values, or if the read fails, the application skips the channel. When sending through a link, the application rechecks the member ID, employment status, and identity evidence used to establish the link against the application's address book. It skips the channel if address book permissions are insufficient or the identity evidence fails to match. Operation notifications continue to use the dedicated attribute.

System administrators can view masked office identity links for their realm in the Notification Center and revoke them. When directory identities and platform members have conflicting mappings, the conflicting links are suspended. Revocation and conflicts both clear stored personal information and retain the link fingerprint so a later office platform sign-in cannot restore the link automatically. When backing up the management database, retain the Django signing key and dedicated link encryption key. [Office platform integration](platform-integration.md)

### Feishu expiry notifications

1. Enable the bot feature in the organization's custom application and grant the application the permission to send messages as a bot (`im:message:send_as_bot`). Include the employees who should receive reminders in the application's availability scope, then submit and publish a new version. The application uses a tenant token to send direct text messages to employees by `open_id`. This workflow works without adding the bot to a group chat or subscribing to message events. If Feishu sign-in is already configured, you can use the same custom application. [Send Feishu messages](https://open.feishu.cn/document/server-docs/im-v1/message/create) · [Feishu integration](platform-feishu.md)
2. In the current directory realm's `oauth_providers.feishu`, set the App ID and Secret of the application that will send messages. Set `notifications.expiry.base_dn` and enable `notifications.office.expiry.enabled`. This switch applies to the configured office reminder channels.
3. Choose the Feishu recipient source for the realm. To use a dedicated directory attribute, set its name in `notifications.office.feishu.recipient_attribute` and have the directory administrator set each employee's `open_id` for this application. You can enable notifications independently in this setup. Recheck these IDs if the App ID changes. To use office identity links, set `oauth_providers.feishu.tenant_key` and enable linking in a realm with Feishu sign-in enabled. Employees establish links by signing in, and the application checks the address book before delivery. When both sources are configured, the dedicated directory attribute takes precedence. [Link office platform accounts](#link-office-platform-accounts)

This example is for a single directory realm. The dedicated LDAP attribute name must match your schema. Merge the configuration into your existing YAML and retain any existing office platform entries.

```yaml
notifications:
  expiry:
    base_dn: 'OU=Employees,DC=example,DC=com'
    days: [7, 3, 1]
  office:
    expiry:
      enabled: true
    feishu:
      recipient_attribute: 'officeFeishuOpenId'
```

With multiple directory realms, set the scan scope in `realms.<realm>.notifications.expiry.base_dn` and the recipient attribute under `realms.<realm>.notifications.office.feishu`. Keep the office expiry notification switch at the top level. Run a dry run for each realm to check the candidate count. Then send to a controlled test account from the Notification Center as needed. A successful dry run confirms that the application can find candidate accounts and recipient sources. If a test send fails, review its record and check the bot's publication status, messaging permissions, availability scope, `open_id` for the application in use, and the tenant key and address book scope required for identity linking. Once Feishu accepts the send, check delivery in Feishu. [Dry runs and live sends](#dry-run-and-send-expiry-reminders) · [Notification Center and delivery records](#notification-center-and-delivery-records)

### SMS before and after expiry

Set `enabled` under `notifications.expiry.sms` and configure the directory administrator-managed `mobile_attribute`. The provider selected in `sms.provider` must support `expiry`. When SMS is used only for password reminders, you can disable `sms.enabled` and omit the verification code template.

With Alibaba Cloud, Tencent Cloud, or Huawei Cloud, configure separate templates for upcoming expiry (`upcoming_template_id`), past expiry if enabled (`expired_template_id`), and test sends (`test_template_id`). Use wording that clearly identifies the test message. Providers with built-in messages select the wording for each type of reminder and use E.164 phone numbers with a country code. [SMS providers](providers.md#sms-providers)

The primary directory must supply a single managed phone number for the current employee. Provider-side templates receive one value, the expiry time formatted in the application time zone with an offset. Alibaba Cloud uses the variable `expires_at`. Tencent Cloud and Huawei Cloud use the first item in the template parameter list. [SMS provider configuration](providers.md)

### Approval notifications

In `notifications.approvals`, configure each realm's reviewers and its Teams or Slack channels. Card links open the management console, where reviewers use their existing directory roles and console verification to act on a request. [Teams and Slack approval cards](workplace-approvals.md)

## Dry run and send expiry reminders

Set the scan scope in `notifications.expiry.base_dn`. In deployments with multiple directory realms, set it in `realms.<realm>.notifications.expiry.base_dn`. The scope must match the realm's `ldap.base_dn` or be a descendant of it. You can use the OU for employees who should receive expiry reminders.

The command scans the directory in pages and rechecks each account's eligibility for operations, whether it falls within the permitted scope, and its stable identity. For AD, it reads the expiry time from a domain controller computed attribute. For OpenLDAP, it calculates expiry from the password lifetime in the readable ppolicy and the time when the password was last changed. It skips objects with unknown expiry times, passwords that never expire, disabled accounts, and accounts that have themselves expired.

- `notifications.expiry.days` defaults to `[7, 3, 1]` and schedules advance reminders by calendar day in the application time zone. `0` is the day of expiry while the password is still valid. Each entry must be an integer from 0 to 365.
- `notifications.expiry.expired_days` defaults to `[]`. Set it to select calendar days for post-expiry reminders separately. Here, `0` means the password has expired and it is still the same calendar day.
- The default `notifications.expiry.strategy: all` tries every available channel. `priority` tries channels in order and moves to the next one only after a confirmed failure before acceptance. It stops on pending confirmation, an unknown outcome, channel acceptance, or confirmed delivery. With the management database enabled, if the preferred channel has a recorded definitive failure in the same reminder window, a later scan can check the next channel. The default `channel_priority` order is `email`, `sms`, `wework`, `ding`, `feishu`, then custom channels that declare `expiry`. Explicitly listed channels come first. The rest follow in default order.

```bash
# Run a dry run in the application environment for a single realm and check candidate counts and channels.
python manage.py remind_expiry
```

The default is a dry run. You can also pass `--dry-run` explicitly. A dry run only reads data and summarizes results by account and channel. It omits recipient addresses. Live sends still require the office platform address book checks. If all expiry channels are disabled, the dry run counts accounts using email recipient criteria. In deployments with multiple directory realms, pass `--realm` for both dry runs and live sends. After checking the candidate count, enable the required expiry channels, configure shared Redis, and add `--send`.

```bash
# Send live reminders for the verified single-realm configuration.
python manage.py remind_expiry --send
# In a multi-realm deployment, specify the realm checked in the dry run. This example uses east.
python manage.py remind_expiry --realm east --send
```

Only one live send can run at a time in a directory realm. The application deduplicates reminders by directory realm, stable directory identifier, channel, expiry time, reminder day, and delivery mode. Pre-expiry and post-expiry windows are distinct. With `control.enabled` enabled, it writes a delivery record to the management database before sending and calls the channel only after the record commits. With the management database disabled, it deduplicates through shared Redis and keeps records for 48 hours. Both configurations use shared Redis to enforce the cross-process lock. Jobs in the same deployment should use the same Redis database and key prefix. The summary counts scanned and eligible accounts by account and delivery outcomes by channel.

Toggling `control.enabled` changes the deduplication store. Running another scan in the same reminder window after toggling it can duplicate deliveries. Pause scheduled and manual live sends first, wait for active jobs to finish, and check delivery outcomes. Change the setting and resume sends in the next reminder window.

## Daily scheduling

Configure shared Redis and choose a specific local time, IANA time zone, and directory realm for the schedule. Use `default` in a single-realm deployment. Scheduling is disabled by default. Check the scope with a dry run in each realm before enabling it. The schedule's time zone determines when it triggers. Reminder days still use the application's time zone.

```yaml
notifications:
  expiry:
    schedule:
      enabled: true
      time: '09:00'
      timezone: 'Asia/Shanghai'
      realms: [default]
```

Enable the scheduled job for your deployment method. Compose uses a persistent scheduler. Native Linux services can use a systemd timer. Enable only one scheduling method per directory realm. [Linux installation package](linux-install.md) · [Docker Compose](deployment.md)

```bash
# Read the scheduling status for each realm in the application's runtime environment for the same deployment.
python manage.py schedule_expiry --status
```

The built-in schedule triggers only in the configured minute. Each realm can claim one scheduled slot per calendar day in the schedule time zone. The claim stays on record even if execution is interrupted or the result remains unconfirmed. If you run `schedule_expiry --once --source cron` through cron, check every minute so the command can trigger according to the built-in schedule. The command records its source. Missed slots are never replayed automatically. After checking existing records, you can manually send the day's reminders for a specific realm.

After applying YAML and restarting, check the schedule and process reports under **Scheduled Jobs** (定时任务) in Notification Center. Native file mode uses the **Startup YAML** (启动 YAML) version label. In legacy database-managed mode, compare each process's loaded version with the published version under **Running Version** (运行版本). The web process, persistent scheduler, and external jobs report separately. External jobs report when they run. Check the relevant process if a report is missing or stale, or if versions differ. The page calculates the next run for the built-in schedule. Check the deployment system for the external cron schedule.

**Skipped Because Another Job Holds the Lock** (互斥忙，本次跳过) means a job in the same realm already holds the send lock. Check that job and its delivery records. **Execution Interrupted** (执行中断) means the process recorded an aborted run. External one-off jobs are timed from the send attempt. If there is still no completion record after 30 minutes, the status is **Execution Result Unconfirmed** (执行结果待确认). The persistent scheduler shows the same status when a job has no completion record and the original process's heartbeat has expired. For interrupted or unconfirmed runs, check the job in the deployment system and its delivery records before deciding whether to intervene. [Monitoring](monitoring.md#notification-job-status) · [Scheduling regression tests](../../tests/test_expiry_scheduler.py)

## Notification Center and delivery records

Site-wide system administrators can open `/console/notifications/` once Configuration Center and the migrated management database are available. Select a directory realm to open **Configuration and Dry Run** (配置与预演), **Delivery Records** (投递记录), **Scheduled Jobs** (定时任务), or **Office Identity Links** (办公身份关联). Revoking an office identity link requires recent MFA. With file writing enabled, preview and apply YAML changes in Configuration Center. You can also edit on the deployment host and restart. Deployments with legacy database overrides continue to use drafts and publishing. [File configuration](file-config.md) · [Legacy publishing](managed-config.md)

Register manual test accounts under `notifications.testing.accounts` in the deployment configuration. With multiple directory realms, use `realms.<realm>.notifications.testing.accounts` for each one. A test send requires a registered test account in the current realm. Key each entry by a safe alias and set the controlled test account's `username`, `stable_id`, and permitted test `channels`. The `label` is optional. Email and office platforms can use enabled operation or expiry channels. For SMS, enable expiry SMS and register a dedicated test template. After completing recent multi-factor verification, an administrator selects the test account and channel, checks the masked recipient, and confirms a single send. Before sending, the application rechecks the directory identity and recipient channel, rate-limits tests, and records an audit event.

In this single-realm example, replace the username and stable identifier with those of the directory test account. Enable only the channels this account needs for testing.

```yaml
notifications:
  testing:
    accounts:
      support-check:
        label: '通知验收账号'
        username: 'notice-test'
        stable_id: '00000000-0000-0000-0000-000000000000'
        channels: [email]
```

When the management database is enabled, immediate notifications for password changes, resets, and unlocks also appear in delivery records that you can query by realm. If the management database temporarily cannot record a delivery, the application still attempts to send the operation notification. Each delivery record includes the notification type, delivery mode, and outcome. Manual test sends have their own notification type. Testing a live channel sends a message to the registered test account.

Delivery modes are **Live** (正式), **Simulated** (模拟), and **Legacy Mode Unknown** (历史模式未知). When mock SMS is enabled in a development or test environment, simulated SMS reminder outcomes and live sends use separate deduplication. A job can record both simulated SMS and live sends through other channels. The priority strategy selects channels separately for each mode. An upgrade preserves older records as **Legacy Mode Unknown**. They still count toward same-channel deduplication for live reminders. The priority strategy still considers historical records for other channels with pending confirmation, accepted, delivered, or unknown outcomes. During migrations and upgrades, stop old sending processes before starting the updated ones to avoid concurrent deliveries. [Upgrade and rollback](upgrade.md)

Delivery outcomes include pending confirmation, accepted by the channel, delivered, definitive failure, and unknown outcome. A transport timeout, connection error, or incomplete response can leave channel acceptance unclear. The system retains the deduplication state. A manual retry requires that the reminder is still within its window and that the channel has explicitly failed to accept it. The directory object, recipient, expiry time, and delivery mode from the original attempt must still be verifiable. With the priority strategy, also check records for other channels with pending confirmation or prior delivery. The retry command excludes records whose legacy mode is unknown. [Delivery record regression tests](../../tests/test_notice_delivery.py) · [Expiry SMS regression tests](../../tests/test_expiry_sms.py)

```bash
# Retry a single eligible record for the specified realm in the application environment.
python manage.py retry_notice_delivery --realm default --id 00000000-0000-0000-0000-000000000000
# Preview how many records will be purged.
python manage.py purge_notice_delivery --realm default
# Purge after verifying the scope.
python manage.py purge_notice_delivery --realm default --execute
```

Replace the sample UUID in the retry command with the delivery record ID. Purging defaults to a dry run and uses the audit retention period. You can override the period with `--days`. A live purge records an audit event and retains records that are still within an active reminder window.

## Audit webhooks

Webhook subscriptions are empty by default. After enabling `control.enabled` and migrating the database, configure subscriptions under `notifications.webhooks.subscriptions`. For multiple directory realms, configure them under `realms.<realm>.notifications.webhooks.subscriptions`. Each subscription receives events from its own realm only.

```yaml
notifications:
  webhooks:
    subscriptions:
      - name: 'audit-sink'
        url: 'https://audit.example.com/events/password-platform'
        secret: '${AUDIT_WEBHOOK_SECRET}'
        events: ['ldap_operation', 'approval', 'mfa']
```

Configure a signing secret of at least 32 bytes for every subscription. The receiver URL must be a publicly routable HTTPS address with a valid certificate. The sender checks the DNS resolution and the destination host's certificate when delivering. A redirect ends that delivery. If you change a subscription URL, remove an event, or delete a subscription, queued entries that no longer match the new configuration are marked as stopped.

The event enters the delivery queue after the audit transaction commits. The request body contains only `event`, `event_id`, `realm`, and `created_at`. The receiver verifies and deduplicates requests as follows.

1. Take the ASCII bytes of `X-Webhook-Timestamp` and append a single `.` followed by the raw request body without re-encoding it.
2. Compute HMAC-SHA256 with the subscription secret and compare it with the hexadecimal value after `v1=` in `X-Webhook-Signature`.
3. Verify the timestamp and directory realm, then deduplicate with `Idempotency-Key`. Retries keep the same event ID.

```bash
python manage.py dispatch_webhooks --realm east --limit 100
```

You can schedule this command to run every minute. Each run processes entries due for delivery in the selected realm. `--limit` defaults to 100 and accepts values from 1 to 1000. Network errors and HTTP 408, 429, and 5xx responses trigger retries with backoff, for up to five attempts. Certificate validation failures, DNS results that resolve outside the public Internet, and other non-2xx responses stop delivery for that entry. Before scheduling dispatches, consider testing signature verification, realm filtering, and deduplication with a controlled receiver.

Periodically purge completed queue entries that have exceeded the retention period. The purge command defaults to a dry run. Entries awaiting delivery or retry are retained. [Webhook delivery record retention](audit.md#purge-expired-records)
