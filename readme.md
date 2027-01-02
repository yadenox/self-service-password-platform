# Self-Service Password Platform

[简体中文](README.zh-CN.md) · **English**

---

[![Latest release][badge-release]][project-release]
[![Test][badge-test]][project-test]
[![Integration labs][badge-lab]][project-lab]
[![License][badge-license]][project-license]
<a href="https://linux.do" alt="LINUX DO"><img src="https://shorturl.at/ggSqS" /></a>


A self-hosted employee portal for Active Directory (AD) or OpenLDAP. Employees can change their password, reset a forgotten password, or unlock their account where their organization's policy allows. With WeCom or Feishu enabled, they can sign in to the portal with their existing workplace account without re-entering their directory password. The provider may ask for authorization, and recovery can require additional verification or approval.

[Project website][project-website] · [Try the local demo (source checkout required)](docs/en/demo.md) · [Deploy on Linux](docs/en/linux-install.md) · [Deploy with Docker Compose](docs/en/deployment.md) · [Security](SECURITY.en.md)

[Documentation](docs/en/README.md) · [Integration guides](docs/en/README.md#integration-guides) · [Interface languages](docs/en/internationalization.md)


## How employees recover access

- **Forgotten password.** Employees start a reset from the recovery page and complete one set of checks offered by their directory realm. Administrators can configure SMS codes, email codes, authenticator codes (TOTP), personal recovery codes, and passkeys.
- **Recovery from a workplace app.** Employees open the service from the WeCom or Feishu workbench, check their account in the service center, and choose an available reset or unlock operation.

**How Feishu sign-in matches a directory account**

With email mapping enabled, the portal takes `lin.xia` from Feishu's `lin.xia@example.com` and looks it up in the selected realm. By default, it uses `sAMAccountName` in AD or `uid` in OpenLDAP. Sign-in requires a unique, eligible account with the full address in `mail`. If `mail` contains only `lin.xia@example.net`, the portal rejects sign-in. [Map employee accounts](docs/en/platform-integration.md#map-employee-accounts)

The screenshots and recordings use simulated identities in a local test environment. [Illustrated employee guide](docs/en/employee.md#choose-an-account-operation)

[SMS demo](docs/en/screenshot/sms-recovery-demo.mp4) · [Email demo](docs/en/screenshot/recovery-demo.mp4) · [Authenticator, recovery code, and passkey demo](docs/en/screenshot/recovery-factors-demo.mp4) · [WeCom password reset and Feishu account unlock demo](docs/en/screenshot/workplace-demo.mp4)

| SMS recovery | WeCom employee service center |
| --- | --- |
| <a href="docs/en/screenshot/sms-request.png"><img src="docs/en/screenshot/sms-request.png" alt="SMS verification step in password recovery" width="360"></a> | <a href="docs/en/screenshot/wecom-center.png"><img src="docs/en/screenshot/wecom-center.png" alt="Employee service center after simulated WeCom sign-in" width="360"></a> |

## Architecture

The employee portal and the management console run in the same Django application. The platform verifies identities, checks permissions, and records outcomes. The enterprise directory manages employee accounts and passwords.

![Platform architecture. Employees and administrators reach Django through Nginx and Gunicorn. The application enforces policy by directory realm and uses adapters to connect to enterprise directories, identity providers, and messaging services.](docs/en/architecture.svg)

- **Separate headquarters and branch policies.** Put headquarters AD and a branch OpenLDAP directory in separate realms. Each realm can define its employee OU and group scope, sign-in methods, and recovery policies. Signed-in employees need an explicit role grant and separate verification to enter the management console. [Configure directory realms](docs/en/realms.md#configure-directory-realms)
- **Connect external services as needed.** The application discovers adapters shipped with the image. Field declarations supply form labels and validation. Administrators can also insert a module's example in the YAML editor.
- **Investigate repeat lockouts.** Import AD event 4740 and filter the lockout analysis by realm. Operators who have access to the original logs can use the account or source identifier shown in the console to find the corresponding records. [Match a source to its original event](docs/en/lockout.md#match-a-source-to-its-original-event)
- **Review configuration before applying it.** The application loads `config.yaml` and resolves its environment variable references at startup. With the host file agent enabled, administrators can edit it through a form or the YAML editor, review a diff, then apply and restart. The agent keeps file backups for restores. The web container requires no Docker socket. [Configuration Center workflow](docs/en/file-config.md#daily-use)

[Open the architecture diagram](docs/en/architecture.svg) · [Follow a password reset](docs/en/README.md#how-a-password-reset-works) · [Plugin development](docs/en/plugins.md)

## Access points

| Path | Purpose |
| --- | --- |
| `/`, `/login` | Employees use their enterprise account or single sign-on. Local administrators can choose **Local administrator login** (本地管理员登录) under **Other sign-in methods** (其他登录方式). [Set up sign-in methods](docs/en/console.md#configure-sign-in-methods) |
| `/changePassword` | Change a password using the current directory password. |
| `/forgotPassword`, `/recover?operation=unlock` | Verify your identity using a recovery method enabled for your directory realm, then reset your password or unlock your account. |
| `/serviceCenter`, `/security`, `/history` | View your account status, manage security methods, and review your activity. Available features depend on deployment settings. |
| `/integrations/teams/` | Open the employee portal from a Teams personal tab using the realm's Entra sign-in. [Teams app package](docs/en/teams-app.md) |
| `/console/` | Authorized employees open the console from the account menu, complete separate console multifactor verification, and work within their assigned roles. Local administrators open the [console login page](docs/en/console.md#activate-and-recover-administrator-sign-in) at `/console/login/`. |
| `/console/settings/` | System administrators can view available configuration. With file editing enabled, they can change settings through forms or YAML, preview diffs, and restore file backups. [Edit config.yaml](docs/en/file-config.md) |
| `/console/notifications/` | System administrators using the Configuration Center can review notification settings, run previews, and view delivery results. |

[Documentation](docs/en/README.md) · [Employee guide](docs/en/employee.md) · [Security](SECURITY.en.md)

## Choose a deployment method

| Scenario | Deployment method |
| --- | --- |
| Install and maintain the platform on one Linux host | Use the Linux package to load the application and Nginx reverse proxy images. Start with the setup wizard or an existing YAML file, then use `sspp` to manage services, backups, and version changes. [Linux installation package](docs/en/linux-install.md) |
| Deploy on one host or build directly from source | Use Docker Compose to build the application and Nginx images. Generate configuration with the wizard or maintain the YAML directly. [Deploy with Docker Compose](docs/en/deployment.md) |
| Upgrade an existing deployment | Back up deployment settings and management data. Check the target version before cutover. Deployments with database overrides can rehearse exporting their effective configuration to YAML. [Upgrade and rollback](docs/en/upgrade.md) · [Migrate database overrides](docs/en/file-config.md#switch-from-database-overlay-mode) |

Before you start, prepare the HTTPS address and certificate employees will use, the directory's LDAPS address and trust chain, and a dedicated directory service account. If you use external authentication, prepare the corresponding enterprise application or OIDC client.

For production, serve the portal over HTTPS and verify certificates and hostnames on LDAPS connections. Give directory service accounts only the permissions needed for the enabled operations. Set recovery policies and rate limits before opening access, require approval for operations that need review, and enable auditing so outcomes can be traced.

### First-time setup with the wizard

The setup wizard runs on a restricted local port. Enter the site, directory, and authentication settings, then create the first local system administrator after the read-only LDAP preflight check passes. Save the one-time administrator activation code and the `config.yaml` file that references environment variables. Start the application using your chosen deployment method and enroll the administrator's authenticator. [First-time setup wizard](docs/en/setup.md)

### Install with Docker Compose and YAML

On a host that supports `docker compose up --wait`, open the source repository root. For a first-time installation, create configuration files from the templates.

```bash
# In the project root, create initial config files with permissions restricted to the current user.
umask 077
cp .env.example .env
cp conf/config.en.yaml.example conf/config.yaml
```

1. In `.env`, set `HOME_URL` to the actual HTTPS origin employees will use. To allow access from other hosts, set `HOST_IP` to the address of the appropriate network interface. If HTTPS uses a non-default port, include it in `HOME_URL` and set `HOST_HTTPS_PORT` to that port.
2. In `conf/config.yaml`, enter the directory, sign-in methods, and account mapping. Use `openssl rand -hex 32` to generate a Django signing key, then set `DJANGO_SECRET_KEY` in `.env` to the result. The template injects the directory password and platform secrets through environment variables. [Application configuration template](conf/config.en.yaml.example)
3. Put the HTTPS certificate and private key in `run/nginx/certs/` and check the filenames in `.env`. If the directory uses a private CA, put the CA file in `run/ldap/certs/` and reference it in the application YAML under the container path `/run/sspp/ldap-ca/`. Set read permissions for configuration files, certificates, and private keys as described in the deployment guide. [Configuration paths and file permissions](docs/en/deployment.md)

Build the application and run a read-only preflight check.

```bash
# Validate the Compose configuration, build the application image, and check the deployment YAML.
docker compose config --quiet
docker compose build password-self-service
docker compose run --rm --no-deps password-self-service python manage.py doctor
```

If the management database is enabled, complete its migrations before starting the service. [Management database and migrations](docs/en/console.md#enable-the-console-and-run-migrations)

```bash
# Start the services after any required database migrations and check their status.
docker compose up -d --build --wait
docker compose ps
```

Open `/healthz` at the configured HTTPS address. Once it returns `{"status": "ok"}`, open the home page to verify the tools and sign-in methods. Then use an approved account to verify directory reads and writes. [Deployment preflight checks](docs/en/doctor.md)

## Configure directories and identity

### Connect an LDAP directory

Under `ldap`, set the directory type, LDAPS address, employee search base `base_dn`, and service account credentials. Signing in to the directory and changing a password with the current password verify each employee's own directory credentials. Password resets and account unlocks use a delegated service account for writes. Restrict the service account to employee OUs or subtrees and grant only the permissions needed for the enabled features. Production deployments require certificate and hostname verification and strict service account permission checks at startup.

| Directory | Configuration details |
| --- | --- |
| Active Directory | Set `ldap.type` to `ad`. The default is `ntlm`, and `simple` is also supported. AD NTLM automatically enables LDAPS channel binding when the client meets the requirements. The platform checks directory objects using `objectGUID`. [Configure channel binding](docs/en/directory.md#ad-ntlm-channel-binding) |
| OpenLDAP | Set `ldap.type` to `openldap` and use `simple`. The platform checks directory objects using `entryUUID`. Configure lockout detection, password changes, and unlock permissions according to the directory schema, ppolicy, and ACLs. A realm without lockout rules can still support password changes and resets. [Account unlock capabilities](docs/en/directory.md#account-unlock-support) |

Multiple employee OUs can share a directory realm. Use `ldap.scope` to allow or exclude specific OUs. You can also require employees to be direct members of at least one of the specified groups. Deployment operators can check whether an individual account is in scope within their authorized directory realms. [Directory connections and employee scope](docs/en/directory.md) · [Account diagnostics](docs/en/console.md#account-diagnostics)

### Use web-only sign-in

Use the following settings for a single-directory deployment. Leave the legacy `auth.provider` setting empty or remove it from the existing configuration.

```yaml
auth:
  providers: []
  directory_login: true
```

If the realm has no external sign-in methods, `directory_login` defaults to `true`. If you configure external sign-in, it defaults to `false` and you can explicitly enable directory login. Use `oauth.home_url` to set the site's public HTTPS origin. Employees with a directory login session can view and manage their own accounts. A password reset or account unlock still requires the corresponding recovery flow. [Multiple directory realms](docs/en/realms.md) · [Standalone account recovery](docs/en/recovery.md)

### Connect workplace platforms

Enable `ding`, `wework`, `feishu`, `larksuite`, `oidc`, or `entra` under `auth.providers` and enter the corresponding configuration under `oauth_providers`. For multiple directories, use `realms` to configure a directory, credentials, and sign-in methods for each realm. Microsoft Entra ID requires app assignment and a dedicated directory attribute for employee sign-in. [Workplace sign-in and callbacks](docs/en/platform-integration.md) · [WeCom](docs/en/platform-wework.md) · [DingTalk](docs/en/platform-ding.md) · [Feishu](docs/en/platform-feishu.md) · [Lark](docs/en/platform-feishu.md#set-up-lark-international) · [OIDC and Dex](docs/en/oidc.md) · [Microsoft Entra ID](docs/en/oidc.md#microsoft-entra-id)

Configure `slack` or `lineworks` with an authorized workspace or tenant for employee sign-in. To use a SAML 2.0 identity provider, enable `saml` and register the realm's dedicated callback. For Teams, configure Entra employee sign-in before installing the personal app package. [Slack and LINE WORKS sign-in](docs/en/workplace-signin.md) · [SAML 2.0](docs/en/saml.md) · [Teams app package](docs/en/teams-app.md)

- Set `oauth.home_url` to the HTTPS origin that employees use. Set `oauth.redirect_url_prefix` to `/resetPassword` or `/unlockAccount`. The address registered in the provider's admin interface must exactly match the callback the application uses.
- If a single directory uses one legacy workplace platform, you can register `https://pwd.example.com/resetPassword`. With multiple directories, multiple sign-in methods in one realm, or a provider such as OIDC, Lark, or Entra, the callback includes a fixed `entry`, for example `https://pwd.example.com/resetPassword?entry=employees.wework`. Without a named realm, OIDC uses `entry=default.oidc` and Entra uses `entry=default.entra`.
- Before adding or removing a directory realm or sign-in method, check the old and new callback addresses for each affected platform and register the addresses as required. Trusted custom authentication adapters can use the generic employee entry point, with callbacks distinguished by realm and provider. [Multiple directory realms](docs/en/realms.md#register-and-share-entry-points) · [Provider extensions](docs/en/providers.md)
- Choose identity fields controlled by the organization that map uniquely to directory accounts. The application tries a fallback field when the preceding field is absent or empty. [Map employee accounts](docs/en/platform-integration.md#map-employee-accounts)

## Features and requirements

A single instance with one worker process can use the `memory` cache. Deployments with multiple processes or instances use shared Redis for sessions, one-time authorizations, and rate-limit state. When the management database is enabled, a single instance may use SQLite. Use PostgreSQL for multiple instances.

| Feature | Configuration and operation |
| --- | --- |
| Standalone recovery for forgotten passwords and locked accounts | Configure `recovery.reset` or `recovery.unlock`. Both are disabled by default. Choose one or more sets of verification methods for each operation. [Recovery channels and policies](docs/en/recovery.md) |
| Additional employee verification | Enable SMS, email, or TOTP as needed. RADIUS OTP can add a check after external sign-in for password reset or account unlock. Employee TOTP requires a management database and a dedicated encryption key. [Verification methods](docs/en/factors.md) · [SMS providers](docs/en/providers.md#sms-providers) · [RADIUS OTP](docs/en/radius.md) |
| Management console access | Enable the management database and explicitly grant roles to directory accounts or groups. Employee authentication alone grants no console privileges. Administrators must enroll a separate console authenticator using a one-time activation code. Keep a local emergency administrator account available. [Role grants and console sign-in](docs/en/console.md#grant-roles-to-directory-accounts-or-groups) |
| Approvals for password resets or unlocks | Enable the management database and `approvals.enabled`, then choose the operations and directory realms that require approval. Approvers must hold the `approver` role in that realm and use their own verifiable directory identity. Teams and Slack can send approval cards that link to the management console. [Approvals](docs/en/approvals.md) · [Approval cards](docs/en/workplace-approvals.md) |
| Activity records and lockout trends | Enable the console and management database, then assign roles by responsibility. Audit records can be filtered by directory realm and exported as CSV. Lockout analysis uses imported directory events. [Management console](docs/en/console.md) · [Audit](docs/en/audit.md) · [Lockout analysis](docs/en/lockout.md) |
| Configuration from the console | The form and YAML editor use the same `config.yaml`. A configured host agent applies changes after a preview, keeps backups, and can restore a previous file. [File configuration](docs/en/file-config.md) · [Legacy database configuration](docs/en/managed-config.md) |
| Account notifications and password reminders | Send notifications through configured email and workplace channels. Email supports SMTP and Microsoft Graph. SMS reminders require a provider with expiry support. Scheduled delivery requires shared Redis. The notification center provides previews, controlled tests, and delivery records. Audit webhooks use a separate delivery task. [Notifications and webhooks](docs/en/notifications.md) · [Microsoft Graph mail](docs/en/graph-mail.md) · [Workplace channels](docs/en/notifications.md#standalone-office-messaging-channels) |
| Operational metrics | Enable `/metrics` and collect metrics using a dedicated Bearer token on a restricted network. [Prometheus](docs/en/monitoring.md) |
| Organization branding and support information | Set the site name, logo, theme color, and support contacts. Each directory realm can override these settings. [Branding](docs/en/branding.md) |

Before opening access, verify password changes, password resets, account unlocks, and account status checks across the enabled directory realms and sign-in methods. If the application reports an unknown write outcome, check the directory audit records before taking further action. [Deployment security and incident handling](SECURITY.en.md)

For plugin layout, configuration, translations, and installation, see the [plugin development specification](docs/en/plugins.md). The [provider guide](docs/en/providers.md) covers adapter behavior and compatibility with existing integrations.

## Interface preview

![Employee portal home page](docs/en/screenshot/home-desktop.png)

<details>
<summary>Employee sign-in, service center, password changes, recovery, and unlock</summary>

![Employee sign-in on desktop](docs/en/screenshot/login.png)

![Employee service center on desktop](docs/en/screenshot/employee-desktop.png)

![Change password on desktop](docs/en/screenshot/change-password.png)

<img src="docs/en/screenshot/login-mobile.png" alt="Employee sign-in on mobile" width="310">
<img src="docs/en/screenshot/employee-mobile.png" alt="Employee service center on mobile" width="310">
<img src="docs/en/screenshot/reset-password.png" alt="Reset a password on mobile" width="310">

<img src="docs/en/screenshot/recovery.png" alt="Select a recovery verification method on mobile" width="310">
<img src="docs/en/screenshot/unlock.png" alt="Select a verification method for account unlock on mobile" width="310">
<img src="docs/en/screenshot/security.png" alt="Personal security center on mobile" width="310">

</details>

<details>
<summary>Management console, directory realms, and approvals</summary>

![Management console overview](docs/en/screenshot/management.png)

![Directory realm connection settings in Configuration Center](docs/en/screenshot/realms.png)

![Approvals in the management console](docs/en/screenshot/approval.png)

</details>

## License

This project is licensed under [Apache-2.0](LICENSE). Third-party components and assets distributed with the project are subject to their respective licenses and copyright notices.

[badge-release]: https://img.shields.io/github/v/release/yadenox/self-service-password-platform
[project-release]: https://github.com/yadenox/self-service-password-platform/releases/latest
[badge-test]: https://github.com/yadenox/self-service-password-platform/actions/workflows/test.yaml/badge.svg?branch=master&event=push
[project-test]: https://github.com/yadenox/self-service-password-platform/actions/workflows/test.yaml
[badge-lab]: https://github.com/yadenox/self-service-password-platform/actions/workflows/lab.yaml/badge.svg?branch=master
[project-lab]: https://github.com/yadenox/self-service-password-platform/actions/workflows/lab.yaml
[badge-website]: https://github.com/yadenox/self-service-password-platform/actions/workflows/website.yaml/badge.svg?branch=master&event=workflow_dispatch
[project-website-workflow]: https://github.com/yadenox/self-service-password-platform/actions/workflows/website.yaml
[badge-license]: https://img.shields.io/github/license/yadenox/self-service-password-platform
[project-license]: LICENSE
[badge-stars]: https://img.shields.io/github/stars/yadenox/self-service-password-platform
[project-stars]: https://github.com/yadenox/self-service-password-platform/stargazers
[project-website]: https://yadenox.github.io/self-service-password-platform/?lang=en
