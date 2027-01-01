# Management console

[简体中文](../console.md) · **English** · [Documentation](README.md)

The management console is available at `/console/`. Directory employees with an explicit role can open it from the employee account menu and complete separate management console multi-factor authentication (MFA). A local administrator can grant access during initial setup and handle emergencies such as a directory service outage. Access to approvals, audit, lockout analysis, and configuration diagnostics depends on the user's directory realm and role. When enabled, Configuration Center is available to site-wide system administrators. [Employee self-service portal](employee.md)

## Enable the console and run migrations

Enable `control.enabled` in the YAML configuration used by the application and configure the management database. A single-instance Compose deployment can use a SQLite file under `/var/lib/sspp`. A deployment volume persists the database directory.

```yaml
control:
  enabled: true
  database:
    engine: sqlite
    name: /var/lib/sspp/control.sqlite3
```

Use shared PostgreSQL and Redis for multi-instance deployments. Configure the database credentials, TLS, and CA for your deployment. Access the management console over HTTPS and restrict administrative access at the reverse proxy or network ingress. [Container deployment](deployment.md)

After enabling the console, run the database migrations with the application's configuration and environment before starting the service. For a Compose deployment, use the following command.

```bash
# Initialize or migrate the management database from the Compose deployment directory.
docker compose run --rm --no-deps password-self-service python manage.py migrate --noinput
```

The management commands below also use the application's configuration, database, and signing key. In Compose deployments, prefix them with `docker compose run --rm --no-deps password-self-service`. In direct deployments, run `python manage.py` from the application directory.

## Create an administrator and grant roles

If you deployed with the initial setup wizard, use the local system administrator and activation code created by the wizard. If you maintain the YAML file directly, initialize the roles, create the first local system administrator, and issue an activation code. The terminal hides password input when you create an account. [Initial setup wizard](setup.md)

```bash
# Initialize roles in the application environment, then create the platform administrator.
python manage.py console_roles
python manage.py console_user platform-admin
# Grant the site-wide role and issue a one-time activation code.
python manage.py console_roles --grant platform-admin --role system
python manage.py console_mfa --activate platform-admin
```

In **Permissions** (权限管理), system administrators can grant or revoke roles for existing local accounts in specified directory realms. A system administrator's own permissions are managed by another system administrator or an authorized operator. Use the command line to grant or revoke the local account's `system` role.

| Role | Scope | Permissions |
| --- | --- | --- |
| `system` | Site-wide | Manage directory realm roles for other local accounts, view configuration, and manage notifications by realm. With file editing enabled, edit YAML and restore file backups. Legacy database-managed mode supports publishing and rollback. |
| `approver` | Specified directory realm | View approval requests in the realm and approve, deny, or revoke requests that are still eligible for the action. Local approvers must link their own directory account. |
| `auditor` | Specified directory realm | Filter, browse, and export audit events. |
| `analyst` | Specified directory realm | View sources and trends for imported account lockout events. |
| `operator` | Specified directory realm | View app integrations and configuration diagnostics, and look up individual accounts by directory username. |

Deployments without named directory realms use `default`. Multiple-realm deployments use the realm names in the configuration file. [Multiple directory realms](realms.md)

## Grant roles to directory accounts or groups

Directory accounts have no management console access by default. A system administrator can explicitly grant roles to directory accounts or groups. The `system` role applies site-wide, with the grant tied to the account or group's identity in its directory realm. Other roles apply only in the realm where they are granted. A grant is bound to the stable identifier of the directory object. If an object is deleted and recreated under the same name, grant the role again.

The application checks the primary directory to confirm that the employee still meets the OU and group requirements, that the account is enabled, unexpired, and unlocked, and that it is outside the set of protected objects. AD supports security groups in the same domain. OpenLDAP supports `groupOfNames` and `groupOfUniqueNames` under `ldap.groups_base_dn`. For OpenLDAP group grants, set the actual group search base and give the service account permission to read group identifiers and check direct membership. Only direct members qualify. The check excludes nested groups, AD primary groups, and members listed only through OpenLDAP `memberUid`. [Directory scope](directory.md#restrict-access-by-employee-ou-and-group)

In the management console, go to **Permissions → Manage AD / LDAP directory grants** (权限管理 → 管理 AD / LDAP 目录授权). After a recent management console MFA check, select a realm, an account or group, and a role, then choose **Find directory object** (查找授权对象). Verify the object returned by the directory and select **Grant role** (授予角色). For a group, enter the exact group name or its full DN.

On the same page, under **Issue an activation code for first sign-in** (签发首次登录激活码), look up a directory user with an active grant. Verify the user before issuing the code. For group grants, issue a code individually to each member who needs management console access. To revoke a grant, select the corresponding entry under **Granted directory roles** (已授予的目录角色), review it, and confirm the revocation.

You can also use management commands. The example grants an approval role to an account in the `staff` realm and an operator role to a directory group in the same realm.

```bash
# Grant roles to the specified account and group in the staff realm from the application environment.
python manage.py console_directory grant user employee.review approver --realm staff
python manage.py console_directory grant group 'CN=SSPP Operators,OU=Groups,DC=example,DC=com' operator --realm staff
# Check the grants, then issue an activation code for the approver's first sign-in.
python manage.py console_directory list --realm staff
python manage.py console_directory activate employee.review --realm staff
```

Granting a role and issuing an activation code are separate steps. For a group grant, issue a code individually to each administrator who needs one. Before revoking a grant, check the directory realm and grant ID in the list, then run `python manage.py console_directory revoke <grant_id> --realm staff`, replacing `<grant_id>` with the grant ID. Replace `staff` with the actual realm name when working in another directory realm. Changes to a role or direct group membership invalidate existing management sessions. An account with another active grant can reenter from the employee menu under its current roles. Directory sign-in to the management console requires an enabled, unlocked account whose status can be verified against the primary directory.

## Configure sign-in methods

With file writing enabled, system administrators can edit sign-in settings in the Configuration Center form or YAML editor. Preview the diff, then apply and restart. Operators can also edit and apply YAML from the deployment host. With legacy database-managed configuration, save a draft, publish it, and restart. This example assumes that the deployment uses OIDC and allows enterprise account sign-in. [File configuration](file-config.md) · [Legacy publishing](managed-config.md#edit-publish-and-apply-configuration)

```yaml
login:
  primary: auto
  order: [directory, oidc]
  show_local_admin: true
  labels:
    oidc: 公司统一登录
```

- `primary` sets the preferred method. With automatic selection, the current organization displays OIDC first by default, followed by enterprise account sign-in. If the selected method is unavailable, the page falls back to an available one.
- `order` sets the order of the other buttons. Enter one identifier per line in the form and list each only once. Leave a button label blank to restore the module's default label. These settings control how enabled authentication methods are displayed.
- `show_local_admin` controls the local administrator option at the bottom of the shared sign-in page. If you turn the option off, you can still open `/console/login/` directly. Disabling the management console hides the local administrator option.
- Grant management roles separately. If your organization enables OIDC sign-in and wants directory administrators to enter the management console through single sign-on, first verify the [management console trust settings](oidc.md#allow-directory-administrators-to-use-single-sign-on).

The service center, shared sign-in page, and account switcher use the same sign-in names and order. The service center highlights the preferred method. The account switcher groups methods by organization. The local administrator option appears only on the shared sign-in page and the dedicated management console sign-in page. The account recovery page lists only the verification methods available for the current operation.

If enterprise account password sign-in is disabled, employees can still use the recovery and unlock methods their organization supports through the shared sign-in page. When you switch to local administrator sign-in, the page hides employee self-service actions.

## Activate and recover administrator sign-in

Local administrators can open `/login` and select **Local administrator sign-in** (本地管理员登录) under **Other sign-in methods** (其他登录方式). Verify that the page heading and button have switched, then enter your local administrator username and the password set separately for the management console. Select **Sign in to the management console** (登录管理台). Use the local administrator form for your management console password. You can also open `/console/login/` directly. If you open `/console/` while signed out, it redirects you to that page.

Directory administrators select **Go to employee sign-in** (前往员工登录) on the same page and sign in with their enterprise account. They then open **Management Console** (管理控制台) from the account menu. They can also sign in to the employee portal through WeCom, DingTalk, or Feishu if their organization has enabled the corresponding workbench. Only authorized accounts see the management menu. Temporary authorization for password recovery or account unlock is limited to that operation.

Both sign-in paths require management console MFA.

On your first visit to the management console, enter the one-time activation code issued by the setup wizard or an authorized management command. A code is valid for 30 minutes and is consumed as soon as it is entered correctly. Use your authenticator to scan the QR code generated by this deployment or enter the secret manually, then submit the current code from the authenticator. After enrollment, save the backup recovery codes shown on the page. They are displayed only once.

Activation codes are visible only when issued. In a Docker Compose deployment, you can issue a new code for a local administrator who has yet to enroll, using a controlled terminal. Replace `platform-admin` with the actual local administrator username. Run the command, sign in again at `/console/login/`, and complete enrollment with the new code.

```bash
docker compose exec password-self-service python manage.py console_mfa --activate platform-admin
```

An authorized system administrator can issue a code for a directory administrator from the directory grants page or a controlled terminal. Send the code to the intended administrator through a private channel approved by your organization. Issuing a new code invalidates any pending sign-in flow for that account. Administrators who have yet to enroll after an upgrade must enable management console MFA before signing in. [Prepare for the upgrade and switchover](upgrade.md)

Once an administrator has enrolled an authenticator, they can add a management console passkey on the **Account Security** (账号安全) passkeys page (`/console/security/passkeys/`). This requires a browser and device that support passkeys and a production HTTPS endpoint configured with a domain name. Adding or removing a passkey requires the current management console authenticator code. The management console and employee portal each manage their own authenticators, passkeys, and backup recovery codes.

If the authenticator is unavailable, use an unused administrator backup recovery code to sign in. Each code is valid for one use. Audit exports, approval decisions, directory grant changes, and similar operations require MFA again if the last verification was more than five minutes ago. Access to Configuration Center in native file mode also requires recent MFA. In legacy database-managed mode, directory administrators must submit the current six-digit console authenticator code to publish or roll back a version or restore the YAML baseline. [File configuration](file-config.md) · [Legacy publishing](managed-config.md#edit-publish-and-apply-configuration)

When backing up the management database, keep the deployment's Django signing key. Management console authenticators need the same key to stay usable.

If a local administrator loses all sign-in methods, an authorized operator verifies their identity and starts recovery in an environment that uses the same management database and application key as the management console.

```bash
# Reset management console MFA in the application environment after verifying the administrator's identity.
python manage.py console_mfa --reset platform-admin
```

The command removes the enrolled authenticator, backup recovery codes, and management console passkeys, revokes the account's management console sessions, and outputs a new activation code. To revoke only the sessions, use the following command. The administrator can use their existing verification methods on the next sign-in.

```bash
# Revoke only this account's management console sessions from the application environment.
python manage.py console_mfa --revoke-sessions platform-admin
```

If a directory administrator loses all verification methods, an operator verifies their identity and resets their management console MFA in the realm where the role was granted. If the administrator only needs to be signed out of all management sessions, keep the existing verification methods and revoke the sessions.

```bash
# From the application environment, choose either an MFA reset or session revocation.
python manage.py console_directory reset employee.review --realm staff
python manage.py console_directory revoke-sessions employee.review --realm staff
```

`reset` confirms that the directory identity and roles are still valid, removes the administrator's enrolled management console authenticator, backup recovery codes, and passkeys, revokes management sessions, and returns a new activation code. `revoke-sessions` revokes management sessions while allowing the administrator to sign in again with their existing roles and verification methods. To remove access, revoke the directory grant separately.

## Configure approvers

Approvers can sign in with a directory account for routine work. Grant the `approver` role in the applicable realm to their account or to a directory group they belong to directly. Then issue the activation code to the approver. After signing in to the employee portal and completing management console MFA, they can switch to the request's realm and process it. When they submit a decision, the application rechecks the role, directory identity, and approval policy for the operation. [Grant roles to directory accounts or groups](#grant-roles-to-directory-accounts-or-groups) · [Approval rules](approvals.md)

If you need to keep a local approver, link their own directory account in the same realm. This example configures a local approver for the `staff` realm.

```bash
# Create a local account in the application environment and link the approver's own staff realm identity.
python manage.py console_user password-reviewer
python manage.py console_bind password-reviewer staff --directory-user employee.review
# Grant approval permissions in the same realm and issue a code for first sign-in.
python manage.py console_roles --grant password-reviewer --role approver --realm staff
python manage.py console_mfa --activate password-reviewer
```

`console_bind` queries LDAP in the specified realm and saves the stable identifier after confirming the directory object. Before running it, verify that the local management console account and the directory account belong to the same person. Each employee can be linked to only one management console account per realm. Approvers cannot review their own requests.

Use the respective command to revoke approval permissions or remove the directory account link.

```bash
# Revoke the approver role in the staff realm, then unlink the directory identity from the local account.
python manage.py console_roles --revoke password-reviewer --role approver --realm staff
python manage.py console_bind password-reviewer staff --remove
```

## Sessions and passwords

The management console uses a separate session cookie scoped to `/console/`. A sign-in is valid for 30 minutes after the administrator completes MFA. A management session opened through the employee portal also depends on the original employee session. Signing out of the employee portal, switching accounts, or letting the employee session expire invalidates the associated management session. The server rechecks the account status and roles on each request. When a role is revoked or the account is disabled, existing sessions lose the affected permissions on subsequent requests. Local emergency accounts can sign in to the management console independently.

After signing in, a local administrator can select **Change sign-in password** (修改登录密码) in the page header. Enter the current management console password, then enter the new password twice. The application enforces Django's password policies and rate-limits submissions. A successful change invalidates all existing management console sessions for the account. Sign in again with the new password. The application writes the outcome to the redacted audit log. Administrators who enter through the employee portal change their directory password through employee self-service.

## Day-to-day operations

Use **Overview** (概览) in the header to return to the console home page. **Operations** (运维) contains approvals, audit, and lockout analysis. **Diagnostics** (诊断) contains configuration diagnostics, account diagnostics, and any enabled test tools. **Platform settings** (平台设置) contains application integrations, Configuration Center, notification management, plugin management, and role management. Legacy database-managed deployments can also open the separate branding settings. Each menu shows the entries allowed by the current role and configuration. On narrow screens, use **Menu** (菜单) to open the same navigation.

The directory realm control in the upper right sets the scope for operations such as approvals, audit, and diagnostics. Selecting another accessible realm opens its Overview. When only one named realm is accessible, the header shows its name. The control is omitted when `default` is the only accessible realm. Configuration Center's form filter only narrows the fields shown. [File configuration](file-config.md) · [Select an interface language](internationalization.md#select-an-interface-language)

![Approvals workspace](../screenshot/approval.png)

- **Approvals** (审批). Search by requester or reviewer, or filter by action and status in the current directory realm. Review each request before approving, denying, or revoking it. Employees request password resets and account unlocks on the self-service page. [Approval for password operations](approvals.md)
- **Audit** (审计). Filter, view, or export events in the current directory realm. **Export CSV** includes every event in that realm that matches the current filters. Handle exported CSV files under your organization's access and retention policies. [Audit and data retention](audit.md)
- **Lockout analysis** (锁定分析). View trends and pseudonymous caller identifiers from imported lockout events. Use the source logs to verify individual records if you have access. [Lockout analysis and imports](lockout.md)
- **Application Integrations** (应用集成). Check employee entry points, public addresses, and authorization callbacks in the current directory realm. Expand **Preview callback URLs after enabling** (预览启用后的回调) or **Preview callback URLs after disabling** (预览停用后的回调) to see which URLs a change to one entry point affects. Update the provider registration with the new URLs before enabling or disabling the entry point. System administrators can also check supported application token endpoints. [Check app integrations in the management console](platform-integration.md#review-application-integrations-in-the-management-console)
- **Configuration diagnostics** (配置诊断). View a configuration summary for the current directory realm. It omits connection addresses, credentials, and private keys. Use `doctor` to check the configuration and certificates. Add `--online` to include the read-only LDAP bind in the preflight check. [Deployment preflight](doctor.md)
- **Configuration Center** (配置中心). Site-wide system administrators can search and view configuration. With file editing enabled, they can edit settings through a form or YAML, preview diffs, and restore file backups. Legacy database-managed mode supports personal drafts, publishing, version checks, and rollback. Maintain database, cache, and certificate settings on the deployment side. [File configuration](file-config.md) · [Legacy database configuration](managed-config.md)
- **Notification Center** (通知中心). When Configuration Center is enabled, site-wide system administrators can review channels and policies by realm, preview coverage, send test messages, view delivery and scheduling records, and revoke workplace identity links. [Notification channels and delivery records](notifications.md)

Enter a search term or choose filter options above lists such as audit events and plugins, then select **Filter** (筛选). **Clear filters** (清除筛选) resets that table's search and filters. Lists show 10 rows per page by default. When there are more than 10 results, use **Rows per page** (每页条数) above or below the table to choose 25, 50, or 100, then select **Apply** (应用). Changing pages or page size keeps your search and filters. The notification channel preview updates as you type or change an option.

### Plugin status and configuration links

Site-wide system administrators can open **Platform settings → Plugin management** (平台设置 → 插件管理) to see installed packages and the current process's loading results. Search by name, ID, or version, or filter by kind, status, and configured selection. Select a plugin name to open **Basic information** (基本信息) and see its ID, kind, version, status, selection, capabilities, and diagnostics. **Loaded** means the adapter is registered or the language pack is available. **Discovered** means the app read the manifest and is waiting to confirm registration of that kind. For **Not loaded** or **Failed to load**, follow the reported issue and check the package, adapter interface, or schema and the startup logs. **Not installed** means the running configuration still references the ID. Restore the plugin or remove the reference on the deployment side.

**Plugin fields** (插件字段) opens the visible configuration module. **Selection settings** (选用设置) opens the settings that select an authentication method, directory type, SMS provider, or notification channel. The links depend on deployment mode, directory realm, and permissions. In native file mode, complete recent MFA in Configuration Center to see the applicable field links. Maintain deployment-only settings on the deployment side. Users select an installed language pack from the language menu. After installing or removing package files, restart the application processes and check the status. [Plugin installation and verification](plugins.md#install-verify-and-remove)

## Account diagnostics

With the `operator` role in the current directory realm, open **Configuration Diagnostics → Account Diagnostics** (配置诊断 → 账号诊断) at `/console/diagnostics/#account-diagnostics`. Confirm the realm shown on the page, enter an employee's directory username, and select **Diagnose account** (诊断账号).

The page reports whether the directory search base is readable and whether the account matches exactly one object. It reports any account status it can confirm, including disabled, expired, locked, or protected status and whether the account meets the OU and direct group membership requirements. If an account is outside the allowed OUs, the application can search within the current realm's `base_dn` to confirm that it is out of scope. A missing result means there was no match within the current search scope. The summary shows any status the application could not confirm.

Diagnostics use read-only directory access and require no password in the form. They leave employee credentials and service account write permissions untested. Diagnostic requests are rate-limited and recorded in the redacted audit log. [Restrict employee access by OU and group](directory.md#restrict-access-by-employee-ou-and-group)

Back up the management database regularly. Follow your organization's policy for [purging audit, approval, and delivery records](audit.md#purge-expired-records) and [purging lockout records](lockout.md#import-and-retain-lockout-events). Use the target version's migration commands during an upgrade. Before rolling back, verify that the management database schema is compatible with the older version. [Upgrade and rollback](upgrade.md)
