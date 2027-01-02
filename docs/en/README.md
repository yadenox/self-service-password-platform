# Documentation

[简体中文](../README.md) · **English**

[![Latest release][badge-release]][project-release]
[![Test][badge-test]][project-test]

The platform lets employees change passwords, recover access after forgetting a password, and unlock Active Directory (AD) or OpenLDAP accounts according to their directory realm's policies. [Deployment and upgrades](#deployment-and-upgrades) · [Directories and employee access](#directories-and-employee-access) · [Console and day-to-day operations](#console-and-day-to-day-operations)

[Project website][project-website] · [Try the local demo (source checkout required)](demo.md) · [Integration guides](#integration-guides) · [Interface languages](internationalization.md)

## Architecture

![Platform architecture. Solid blue lines show request and data paths. Dashed purple lines show how the platform applies and loads configuration in native file mode.](architecture.svg)

Nginx serves static assets and forwards dynamic requests to Gunicorn. The employee portal, management console, and adapters shown in the diagram all run in the same Django application. The cache stores sessions, verification state, and rate-limit counters. When management features are enabled, the management database stores roles, approvals, and audit records. The enterprise directory verifies employee directory passwords and applies account changes.

### How a password reset works

Alex opens the [Teams personal tab](teams-app.md), selects **Open in browser** and requests an AD password reset. [Watch the simulated reset and Slack unlock](screenshot/global-workplace-demo.mp4)

1. **Find the account.** The browser starts [Microsoft Entra ID sign-in](oidc.md#microsoft-entra-id) for the selected [directory realm](realms.md). The portal verifies the token, combines the tenant and object IDs, and checks that the binding identifies exactly one eligible directory account.
2. **Confirm reset permission.** The platform checks whether the realm allows password resets and requires any [additional verification](factors.md) specified by policy. If [approvals](approvals.md) are enabled, the employee submits a request and enters the new password once the request is approved. The approver never needs to handle the new password.
3. **Write the change to the directory.** When the employee submits the new password, the platform checks the reset authorization, any applicable approval records, and the password policy. The directory adapter submits the change to AD, and the page reports the result returned by the directory. With [audit](audit.md) and [notifications](notifications.md) enabled, the activity record is available for review and the platform can notify the employee according to the configuration.

Employees can also start a reset through [standalone account recovery](recovery.md). The platform then uses the current realm's `recovery.reset` verification methods. Unlocking an account uses its own `recovery.unlock` policy.

### How to add a module

To add an SMS provider, declare its capabilities and configuration fields in `plugins/sms/<id>/`, implement the adapter, and ship the directory with a trusted application build. The application discovers the plugin at startup. Administrators set `sms.provider` in `config.yaml` and can edit declared writable fields in Configuration Center. [Plugin development specification](plugins.md) · [Provider interfaces](providers.md)

The dashed purple lines in the diagram show [native file mode](file-config.md). After an administrator confirms the diff, the application uses a local socket to ask a restricted agent to back up and replace the configuration file. The service reloads its settings on restart. If the health check fails, the agent attempts to restore the backup and restart again. For deployments still using a database-managed configuration version, see the [migration instructions](file-config.md#switch-from-database-overlay-mode) first.

## Deployment and upgrades

| Scenario | Documentation |
| --- | --- |
| Install on a single Linux host with a prebuilt or offline package | [Linux installation package](linux-install.md) |
| Deploy from source using Docker Compose | [Deploy with Docker Compose](deployment.md) |
| Enter deployment settings in the browser for the first time | [First-time setup wizard](setup.md) |
| Check configuration, certificates, directory connections, and release compatibility | [Deployment preflight checks](doctor.md) |
| Back up, switch versions, or roll back | [Upgrade and rollback](upgrade.md) · [Security](../../SECURITY.en.md) |

## Directories and employee access

- [LDAP connections and directory permissions](directory.md) · [Account unlock capabilities](directory.md#account-unlock-support) · [Multiple directory realms](realms.md) · [Map employee accounts](platform-integration.md#map-employee-accounts)
- [Sign-in and callbacks](platform-integration.md) · [Microsoft Entra ID](oidc.md#microsoft-entra-id) · [Teams personal tab](teams-app.md) · [Slack](workplace-signin.md#set-up-slack) · [OIDC and Dex](oidc.md) · [SAML](saml.md)
- [Lark](platform-feishu.md#set-up-lark-international) · [WeCom](platform-wework.md) · [DingTalk](platform-ding.md) · [Feishu](platform-feishu.md)
- [Employee guide](employee.md) · [Standalone account recovery](recovery.md) · [Twilio SMS verification](recovery.md#send-sms-verification-codes-with-twilio) · [Additional verification and personal security methods](factors.md) · [Branding](branding.md)

## Integration guides

| Use | Documentation |
| --- | --- |
| Employee single sign-on | [SAML 2.0](saml.md) · [Slack and LINE WORKS employee sign-in](workplace-signin.md) |
| Additional verification after external sign-in | [RADIUS OTP](radius.md) |
| SMS verification and reminders | [Twilio](recovery.md#send-sms-verification-codes-with-twilio) · [AWS End User Messaging SMS and Azure Communication Services](cloud-sms.md) · [Vonage, Infobip, Sinch, and Bird](sms-networks.md) · [HTTP SMS gateway](http-sms.md) |
| Email verification and notifications | [SMTP](notifications.md#email) · [Microsoft Graph mail](graph-mail.md) |
| Personal workplace notifications | [Teams, Slack, Google Chat, and Lark](global-channels.md) · [LINE WORKS, Mattermost, Webex, and WhatsApp](regional-messaging.md) · [Teams app package](teams-app.md) |
| Workplace approval notifications | [Teams and Slack approval cards](workplace-approvals.md) |
| Develop plugins or install a language pack | [Plugin development specification](plugins.md) · [Internationalization](internationalization.md) |

## Console and day-to-day operations

- [Edit configuration in forms or YAML, preview diffs, and restore a backup](file-config.md) · [Example configuration](../../conf/config.en.yaml.example) · [Configuration field inventory](configuration-fields.md)
- [Management console, permissions, and administrator sign-in](console.md) · [Legacy database configuration](managed-config.md) · [Migrate published overrides](file-config.md#switch-from-database-overlay-mode)
- [Approvals](approvals.md) · [Audit](audit.md) · [Account lockout analysis](lockout.md)
- [Activity notifications, password expiry reminders, and webhooks](notifications.md) · [Monitoring](monitoring.md) · [Provider extensions](providers.md)

[badge-release]: https://img.shields.io/github/v/release/yadenox/self-service-password-platform
[project-release]: https://github.com/yadenox/self-service-password-platform/releases/latest
[badge-test]: https://github.com/yadenox/self-service-password-platform/actions/workflows/test.yaml/badge.svg?branch=master&event=push
[project-test]: https://github.com/yadenox/self-service-password-platform/actions/workflows/test.yaml
[project-website]: https://yadenox.github.io/self-service-password-platform/?lang=en
