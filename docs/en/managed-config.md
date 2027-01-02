# Legacy database-managed configuration

[简体中文](../managed-config.md) · **English** · [Documentation](README.md)

On an existing deployment that uses database-managed configuration, the application reads the deployment YAML and applies the current published overrides at startup. Administrators with the site-wide `system` role can open `/console/settings/` to manage legacy drafts and published versions. [Management console permissions](console.md#grant-roles-to-directory-accounts-or-groups)

New installations use `config.yaml` as the configuration source. Operators can edit the file locally or enable file editing through Configuration Center's form and YAML views. Deployments with published database overrides can rehearse an export before switching. [Native file mode](file-config.md) · [Migrate database overrides](file-config.md#switch-from-database-overlay-mode)

Use the [configuration field reference](configuration-fields.md) to find where to edit a setting. The reference comes from the configuration example shipped with the application. The page adapts to the current directory and installed modules.

## Enable Configuration Center

Use this procedure to retain or restore an existing deployment that uses database overrides.

1. Configure a persistent management database in the deployment YAML, set `control.enabled: true`, and run the migrations. For an existing deployment, back up the database, YAML, and associated keys first.
2. Set `control.managed_config: true` and turn off `control.file_config`. Make sure neither the application nor scheduled tasks enable `SSPP_FILE_CONFIG=1`. In this deployment mode, `SSPP_MANAGED_CONFIG` overrides YAML. Use `1` to enable managed configuration or `0` to disable it. An unset or empty value uses the YAML setting. After restarting, sign in as a system administrator and open **Configuration Center** (配置中心).
3. Check the running and published versions shown on the page. Until the management database has a published version, the application runs with the deployment YAML.

[Docker Compose deployment](deployment.md) · [Configuration preflight](doctor.md)

## Connect an application or SMS provider for the first time

Configuration Center maintains a single main configuration. The table of contents on the left follows the YAML keys. Find a platform you have yet to configure under **Add configuration section** (添加配置段). The available options come from public fields declared by installed modules. Enable sign-in options separately for each directory realm.

1. Find the platform in the main configuration. For example, look for `oauth_providers.entra` in a single-directory deployment. If the configuration is missing, expand **Add configuration section**, select the platform under the target directory realm, review the example, and click **Insert missing fields and jump to section** (补入缺少的字段并定位). For [Entra ID](oidc.md#microsoft-entra-id), enter the client ID, tenant ID and dedicated directory attribute. Enter the secret under **Update credentials** (更新凭据) and save the draft.
2. Add the new platform to `auth.providers` or `realms.<realm>.providers`, keeping the existing sign-in options. Review the changes and callback URL. Register the URL in the platform's administration console, then publish the draft and restart.

To connect SMS, enter the signature and template under `sms.<provider>`, fill in the credentials under **Update credentials**, then change `sms.provider`. You can change the region for Alibaba Cloud or Tencent Cloud and the HTTPS endpoint for Huawei Cloud. When changing a target that credentials are bound to, re-enter the affected credentials in the same draft.

Network proxies route outgoing requests, and webhook subscriptions determine where events are delivered. Manage both in the deployment configuration. Application settings can be edited independently of those deployment settings.

## Change authentication options

Keep at least one employee sign-in method for each organization where employee sign-in is enabled. Before disabling the last external platform, enable company account and password sign-in, or select a replacement platform as part of the same change. Employee sign-in requires its own method even when local administrator sign-in and account recovery are available. If sign-in is available only from workplace clients such as WeCom or Feishu, employees must open the service from the corresponding workspace.

Configuration Center checks sign-in options when you preview, save a draft, publish, or roll back. For files produced by the Deployment Change Tool, validation also checks the original and candidate configurations. Multi-organization deployments can keep sign-in disabled for organizations where it is already unavailable. At least one organization on the site must allow sign-in. If rolling back would remove every sign-in option for an organization that currently allows sign-in, recreate the settings you need on the current version and keep a working option.

1. Edit the target organization's platform list in the main configuration. Use `auth.providers` for a single directory or `realms.<realm>.providers` for multiple directories. To keep password sign-in, set `directory_login: true` at the same level.
2. Preview the changes. When the deployment YAML omits `directory_login`, the initial value depends on whether the organization has any external sign-in options. Adding or removing a platform can change that default. When needed, Configuration Center saves the existing setting and marks it **Keep the current setting and manage it separately** (保留当前开关，后续独立管理).
3. To return control of the sign-in setting to the deployment configuration, select the field under **Use deployment values for selected fields** (按字段沿用部署配置). Preview the changes and confirm that sign-in remains available.
4. After publishing and restarting, test sign-in from a regular browser and from each enabled workplace client. When editing the deployment file directly, set `auth.directory_login` explicitly. For multiple organizations, set `realms.<realm>.directory_login` for each organization. Existing managed overrides take precedence.

When comparing historical versions or rolling back, check effective values derived from other fields as well. For sensitive fields, the diff shows only their configuration status.

## Edit, publish, and apply configuration

The application applies published managed overrides on top of the deployment YAML. You can change the public origin and certificate paths in Configuration Center. Manage the management database, cache, reverse proxy, and certificate files at the deployment level. To find a site-wide, directory realm, or module setting, search by name, field path, or vendor. Page links use stable group IDs, so bookmarks with those IDs still work after a display name changes. Older links that use group titles still work when the title identifies a single group.

Open **Configuration Center** to edit the main configuration. Expand, collapse, or search the **Configuration index** (配置目录) on the left by key, path, or displayed field name. Click a key to jump to its line in the same editor. Unsaved changes elsewhere in the file stay in place. A dot beside a top-level key marks a section with text changes. In multi-directory deployments, expand `realms` and navigate by directory ID. Use **Find and replace** (查找与替换) to search within inline mappings.

The editor shows your draft if you have one. Otherwise, it shows the public settings explicitly set in the deployment file and published version. The editor leaves application defaults and inherited values implicit. **Add configuration section** inserts only the keys missing from the current example and keeps existing values, lists, and comments. If all keys are present, it jumps to the section. Convert an inline mapping to a multiline mapping before inserting keys into it. Inserting a section changes only the editor contents. Review the example values, remove additions you do not need, then preview and save. Use **Version history** (版本历史) to compare versions or roll back.

In the relevant directory realm, edit the corporate ID, AgentId, web authorization mode, and primary and fallback matching fields in `oauth_providers.wework` and `oauth.user_identifier_mapping.wework`. In the corresponding `feishu` sections, you can change the App ID, tenant identifier, and identity mapping. When switching to a different company or application, enter the new secret under **Update credentials** in the same draft.

In `oauth_providers.oidc`, you can edit the issuer, client ID, backend origin, CA file path, email domain, tenant conditions, token endpoint authentication method, and the setting for management console sign-in. Match directory accounts only against verified company email addresses. Enter the client secret again when changing the issuer, client, backend origin, CA file path, tenant conditions, or token endpoint authentication method. The CA file must be readable in the runtime environment.

If an application uses both a secret and a token, **Update credentials** shows each one's configuration status separately. To rotate only the token, leave the secret field blank. When switching applications or tenants, replace any credentials bound to the previous target in the same draft. An SMS provider's access identifier may also be a credential. For Alibaba Cloud, enter both the AccessKey ID and AccessKey Secret under **Update credentials** and replace both when changing the AccessKey ID.

The deployment YAML or environment variables can supply initial credentials. Configuration Center encrypts credential updates in configuration versions and leaves the deployment file untouched. See [Declare application credentials for Configuration Center](providers.md#declare-application-credentials-for-configuration-center) for the field declarations needed by new applications.

| Module | Examples of settings you can edit in the management console |
| --- | --- |
| Site and branding | Site title, home page options, organization name, theme, and public support information fields. |
| Directory and authentication | Directory type, host, port, replicas, Base DN, service account, query criteria, bind method, TLS, startup checks, and timeouts. Keep directory scope within deployment constraints. You can add protected entries. Enter the password under **Update credentials**. [Directory connection settings](directory.md#switch-ldap-servers-in-the-configuration-center) |
| WeCom | Web authorization mode and directory identity matching fields. Before using the UserID, verify its one-to-one mapping to the directory username. [WeCom authorization scope](platform-wework.md#choose-a-wecom-authorization-scope) |
| Passwords, sessions, and rate limiting | Password length and character requirements, employee session lifetime, rate-limit toggle, and default and per-entry-point attempt limits. Enable rate limiting in production. |
| Standalone recovery and approvals | Combine or disable reset and unlock verification methods per directory realm. Configure whether approvals are required, which realms and operations they cover, and how long they are valid. Configure the directory attributes for recovery email addresses and phone numbers, and whether verified personal contact details are allowed. |
| Email and SMS | Sender, SMTP timeout and authentication, live SMS provider and its application or template settings, plus SMS verification code and rate-limit settings for external authentication flows. You can change the SMTP host, port, and TLS mode, and toggle SMS verification. Update the existing password when changing the SMTP server, account, or transport mode. |
| Notifications | Toggles for operation notifications and changes to security methods, policies for reminders before and after expiry, channel priority, selected SMS templates, and scheduling. You can select the directory realms to schedule and each realm's base DN for expiry reminder queries. Keep the query scope within the employee search base DN. Manage the test account allowlist in the deployment configuration. [Notifications](notifications.md) |

If a legacy single-directory configuration still sets `auth.provider`, remove that field from the YAML before disabling all external authentication options in Configuration Center.

1. Edit the main configuration YAML. Enter passwords and secrets separately under **Update credentials**. Leave a field blank to keep its current value. To remove an existing override, select the field under **Use deployment values for selected fields**.
2. Select **Preview changes** (预览差异) to check the configuration changes and credential status, then **Save draft** (保存草稿). When the preview opens, the draft is still unsaved, and you need to re-enter any new credentials before saving. Each administrator has a separate draft. If you encounter a conflict, check the current published version and use the draft recovery procedure below.
3. Open **Confirm publication** (确认发布), review every change in the draft, and select **Publish draft** (发布草稿). Publishing, rolling back, and restoring the YAML baseline require recent management console multi-factor verification. Local administrators must re-enter their current console password. Directory administrators must enter an unused six-digit code from their management console authenticator. If you have already used the current code to sign in or verify again, wait for the authenticator to generate the next one. These three operations accept authenticator codes only for directory administrators. After publishing, record the version number and [restart the application to apply the configuration](#restart-the-application-to-apply-configuration).

Configuration Center validates the merged configuration before publishing. Validation runs offline and sends no email or SMS. Configuration Center encrypts drafts and published configurations in the management database. Keep the corresponding Django signing key when keeping database backups. Before an upgrade or a deployment baseline change, run `doctor` against the baseline, then use `managed_config_preflight` to check whether the target code can load the published version. [Deployment preflight](doctor.md)

A saved draft can reference fields removed by a new release or contain values for fields whose types changed. If a draft is incompatible with the current deployment, the page displays a message and still lets you view the published configuration. In the draft changes section, expand **Discard draft** (撤回草稿), select **Confirm discard** (确认撤回), then start editing again from the published version. The action applies only to the draft that was visible when you opened the page. If you saved a new draft in another tab, refresh and check it before discarding.

Change `oauth.home_url` and `oauth.redirect_url_prefix` to adjust the public origin and callback path. If you use an allowed-host list, add the new hostname there as well. The callback path can be `/resetPassword` or `/unlockAccount`. When changing authentication options, review current and proposed URLs for the affected platforms under **Authorization callback changes** (授权回调变更) in the draft diff. Register the URLs with each platform before applying the change. [Multiple directory realms](realms.md#register-and-share-entry-points)

Under **Directory connection check** (目录连接检查), confirm the target directory realm and select **Check current connection** (检查当前连接). The check uses the running settings to verify LDAPS, search bases, service account group membership, and protection rules. The result identifies a read-only replica when the check connects to one. Ask the directory administrator to check the ACLs for changing passwords, resetting passwords, and unlocking accounts, then verify the operations with an authorized test employee account. [Directory permissions](directory.md#account-protections-and-operational-checks)

To check unpublished LDAP changes, save your draft, complete recent management console multi-factor verification, and select **Verify draft connection** (验证草稿连接). Configuration Center validates the draft against the current version and connects only to the primary directory for the selected realm to check the Base DN and service account permissions. This is a read-only check that leaves the draft unpublished. Both connection checks share a rate limit. After publishing and restarting, you can check the running connection again. If the previous primary directory is unavailable and directory administrators cannot sign in, use the local emergency system account. [Administrator sign-in](console.md#activate-and-recover-administrator-sign-in)

### Edit managed YAML

The main configuration uses the same nested keys as the deployment YAML. You can add standalone comments, inline comments, and blank lines, and change indentation, quoting, and field order. When you reopen Configuration Center after saving a draft, the editor uses the saved text as long as it still matches the effective fields. After publishing comments or formatting changes alone, you can skip the restart if there are no previously published parameter changes waiting to be loaded.

When you first open the editor, it extracts the sections it can show from the startup file and overlays the published settings. Sections that had no comments in the source file appear without added source markers. If you merge settings across modules, switch directory types, restore deployment values, or change fields, the application reformats affected sections. Indentation, quotes, and comment positions can change. If it cannot safely keep the original text, the editor shows only validated public values.

Under **Update credentials**, search by application, directory, or field. New credentials you have entered remain visible during filtering. Leave fields blank to keep their current values. Keep passwords, tokens, personal information, and other sensitive details out of comments. The application blocks recognizable sensitive content and cannot reliably classify arbitrary text.

```yaml
branding:
  # Title on the employee sign-in page
  name: '账号自助服务'

  support:
    name: 'IT 服务台'
```

Submit one YAML document with a top-level mapping, text keys, and direct values. The editor rejects duplicate keys, anchors, and aliases. Each list is replaced in full. Use `[]` to clear a list if the field accepts an empty list. Submit the complete main configuration in the editor. Deleting or commenting out an overridden public field removes that override, and the preview lists each field affected. For fields supplied by the startup file without an override, you can edit their values, and validation rejects attempts to delete their lines. When public values are already configured, validation also rejects an empty document or mapping. Older group links still accept partial updates and retain values for omitted fields.

The editor shows the cursor's line and column. Enter continues the current indentation and adds two spaces after a mapping key ending in a colon. Use **Find and replace** to review and replace matches one at a time. Click **Expand editor** (展开编辑区) for more space, and press Esc to collapse it. Duplicate-key errors identify the line containing the duplicate.

Suppose the published configuration overrides `branding.name` and `branding.organization`, and you want to restore only the site name from the deployment file. Expand **Use deployment values for selected fields**, select `branding.name`, and either keep the existing site name in the editor or omit the line. After previewing, the editor omits the field to be restored and leaves the checkbox selected. Review the diff, save the draft, and publish. The organization name keeps its managed value. Validation rejects a new field value when the same field is selected for restoration. To restore a credential, select its field and leave the new credential input blank.

The application validates YAML field by field. For ordinary text, it trims surrounding whitespace and normalizes CRLF line endings to LF in multiline text. Fields declared to preserve whitespace keep leading and trailing spaces, and items such as disallowed password words and protected directory objects retain their existing whitespace. The YAML accepts only non-sensitive fields that support managed configuration. To replace credentials in the same change, expand **Update credentials** and use the separate inputs. The application uses credential inputs as entered and shows only their status in previews, exports, and reloaded pages.

The main configuration and branding preview share a personal draft, preview, version checks, and publishing workflow. If the draft is based on an old version or the deployment baseline has changed, follow the prompts to check the current version before editing again or discarding the draft. Use exported managed fields only as snippets for editing.

### Deployment Change Tool

In Configuration Center, choose **Advanced tools → Deployment Change Tool** (高级工具 → 部署变更工具) to open `/console/settings/deployment-yaml/`. The page requires a system administrator with multi-factor authentication enabled and a recent management console verification. You can access the URL directly to edit deployment files even when managed publishing is disabled.

1. Choose **Import local YAML** (导入本地 YAML) to open a UTF-8 file, or **Load official example** (加载官方样例). The browser imports, edits, and downloads the file within the current page and preserves existing environment variable references.
2. After editing the deployment settings, select **Download full YAML** (下载完整 YAML). **Submit for structure validation** (提交结构校验) sends the current text to the server. The full configuration check accepts one UTF-8 document of up to 512 KiB with a non-empty mapping. It rejects YAML directives, anchors, aliases, duplicate keys, and custom tags. The check treats deployment environment variable references as literal text and runs without connecting to external services. For files containing plaintext credentials, run `doctor` in the local deployment environment and store the files securely.
3. Back up the current configuration and associated keys. Check the candidate file in the target deployment environment using the steps below. Once it passes, replace the configuration and restart using the procedure for your deployment. Check the health endpoint and test the affected features. Published managed overrides keep their existing precedence. [Compose](deployment.md) · [Linux installation package](linux-install.md) · [Deployment preflight](doctor.md)

The deployment change file lets operators merge changes offline. The `sspp:preserve:` markers keep the original fields in place. Leave these markers as generated for routine edits. Choose **Load current deployment** (载入当前部署) to retrieve editable fields and validation information tied to the deployment source file. Markers stand in for sensitive values and unknown fields. Edit existing public fields or use the official example to add or remove public optional fields such as `app.auto_redirect_in_mobile`. Keep the fingerprints, existing groups, preservation markers, directory identifiers, and the number of entries in registered directory connection sets. Edit the complete source file at the deployment level to change redacted fields, directory realms, the number of connection sets, or the targets of extension credentials. [Configuration example](../../conf/config.en.yaml.example)

Before replacing a workplace messaging application, verify its directory realm and application identifier. If retained credentials are still bound to the previous target, changing or removing that target fails change-file validation and the merge command produces no candidate file. Replace the target and credentials together using editable managed fields, or have the deployment operator update the complete configuration. [Workplace messaging configuration](providers.md#standalone-office-messaging)

Choose **Download deployment change file** (下载部署变更文件). The downloaded `sspp-deployment-changes.yaml` uses format v2. Merge it on the deployment host using the command from the same application version. The merge preserves the original deployment's environment variable references. Existing v1 files can still be imported, validated, and merged. To add or remove public fields in a deployment represented by an older change file, load the current deployment again.

If the source file uses anchors or aliases, **Load current deployment** refuses to generate a change file. Use **Import local YAML** to edit the original, then run `doctor` in the deployment environment. To use structure validation in the browser, expand anchors and aliases into regular fields locally first. For an OIDC issuer with a URL path, the change file uses a preservation marker for the complete `issuer` value. To change it, import the complete deployment YAML or edit the source file in a controlled terminal.

```bash
# Merge the downloaded changes into a separate candidate file in the current application environment on the deployment host.
python manage.py merge_deployment_changes --changes ./sspp-deployment-changes.yaml --output ./config.candidate.yaml
```

Run the command with the current deployment's baseline file, environment variables, and Django signing key. If the source file or signing key changed, load the current deployment again from the page. After static startup validation passes, the merge writes a separate candidate file with mode `0600` and preserves both the original file and any existing output file.

Run the following commands in the target version's runtime environment. For a candidate file used in a container, make sure the relevant process can read it and use the path visible to that process. If the management database has a published version, both commands must pass. Check the published version number again before applying the candidate. [Published configuration preflight](doctor.md#published-configuration-preflight)

```bash
# Check the candidate deployment file and its environment.
APP_CONFIG_FILE=./config.candidate.yaml python manage.py doctor
# Check whether the candidate is compatible with the version currently published in the management database.
APP_CONFIG_FILE=./config.candidate.yaml python manage.py managed_config_preflight
```

If the service fails to start with the new deployment file, restore the original deployment file and its environment variables, then restart the service.

## Restart the application to apply configuration

Publishing writes the new version to the management database. Existing processes continue using their loaded configuration. Restart the application and long-running task processes to load the new version. By default, operators restart them using the procedure for their deployment. Configuration Center supports drafts, publishing, and rollback in the meantime.

On a single Linux host, you can configure an optional host restart agent and initiate restarts from Configuration Center. The agent receives requests only through a local Unix socket. It restarts services and checks their health using fixed commands registered on the host. Configuration Center also checks which version the application loaded. Grant permission to run service management commands only to the agent. Give the web process access to the agent socket alone. Keep the Docker management socket outside the web container. [Linux installation package](linux-install.md#restart-from-configuration-center) · [Docker Compose and systemd](deployment.md#optional-restarts-from-configuration-center)

When restart control is enabled, open **Publish and restart** (发布并重启) and submit the confirmation. To restart later, select **Publish draft** first. When ready, open **Restart and apply configuration** (重启并应用配置) under **Apply published configuration** (应用已发布配置), then select **Confirm restart** (确认重启). Restarting requires site-wide system administrator permissions and recent management console multi-factor verification. Local administrators re-enter their management console password. Directory administrators enter a fresh six-digit code from their management console authenticator.

Before restarting, the agent uses the deployment environment to check that the target is still the latest published version and that the application can load it. The preflight checks configuration only. To run the same check separately, use `python manage.py console_restart preflight 3` in a controlled terminal with the same application environment. Replace `3` with the actual published version.

Restarting can briefly interrupt access to the management console. When the page reports success, the health check has passed and both the published and running versions match the target. After the page returns, test the affected features and long-running tasks. In deployments that use an in-memory cache, sign in again after the restart. If publishing succeeds but the agent declines the restart request, the new version remains published. If the page reports a failure or timeout, check the host agent and application processes, confirm the restart job has ended, then decide whether to restart manually or roll back using the next section.

If the agent is disabled or temporarily unavailable, restart from a controlled terminal using the deployment guide. [Compose](deployment.md#5-enable-configuration-center) · [Linux installation package](linux-install.md#routine-maintenance)

## Roll back and recover from startup failures

If the application and management console are still accessible, open **Version history** and select **Roll back to this version** (回滚此版本) for a compatible version. Configuration Center identifies historical configurations the current release cannot load and explains why. To clear database overrides, select **Restore YAML baseline** (恢复 YAML 基线). Both actions validate the result against the current deployment configuration and create a new published version. Restart using the procedure for your deployment, then check that the application loaded the new version.

Managed credentials bind to the deployment target at publication time. Check the published version before changing an LDAP service account or directory address, external application, OIDC issuer, SMTP account, or SMS connection settings. Target changes can invalidate older versions and drafts. Restore a compatible version or clear the overrides, then enter credentials for the new deployment target.

If the application cannot start or the management console is inaccessible, run the recovery commands from a controlled terminal using the target release's application environment, original deployment YAML, environment variables, management database, and associated keys. Keep `SSPP_MANAGED_CONFIG=1`. Read `published_version` from the status command's JSON output, then replace the example version numbers with the actual values. Version `0` represents empty overrides, where the YAML supplies all settings.

```bash
# Read the published version and the current baseline status in the recovery environment.
python manage.py managed_config_status
# Republish version 2's overrides only if the current published version is 3.
python manage.py managed_config_rollback 2 --expected-version 3
```

The second command republishes version `2` only if the current published version is still `3`. If the command reports that the published version changed, check the current publication record before choosing a target. When the rollback completes, restart the processes and check their health.

With Configuration Center enabled, missing management tables or an invalid published version prevent normal startup. Run `doctor` with the YAML baseline, then use `managed_config_preflight` to check the database, published version, and credential targets. Apply the required migrations or perform a compatible rollback based on the error. To switch back to YAML first, pause writes and scheduled tasks, set `SSPP_MANAGED_CONFIG` to `0`, then recreate the application and task processes. Check the published state in the management database before re-enabling Configuration Center so the application can load a valid version.

## Retire extension modules

Open **Extension status** (扩展状态) to see module IDs, declared versions, configuration status, and diagnostics. For missing modules, import failures, or unmet dependencies, use the listed field paths to check the deployment file and published version. Once a module is discovered, administrators still need to configure and enable its features. Standard configuration modules that support retirement offer **Preview removal** (预演移除), a read-only view of the current published version number, deployment configuration that still references the module, dependencies, draft count, and historical versions. [Develop extensions](providers.md)

Site-wide and per-realm settings for standard configuration modules live under `extensions.<id>`. Deployment operators retire modules from a controlled terminal. For `example_module`, run the commands with an application release that still declares the module, using the actual deployment configuration, management database, and signing key. Replace `7` with the published version shown in the preflight report.

```bash
# Get the current published version and check that the current configuration is readable.
python manage.py managed_config_preflight --json
# Preview in read-only mode and review override paths and dependencies.
python manage.py managed_config_retire example_module --expected-version 7
```

If the report identifies configured modules that depend on this one or any validation issues, disable the dependent modules or fix the configuration. Then preview the retirement again using the latest published version. Once you confirm the scope of the cleanup, apply the change and record the new published version number.

```bash
# Remove this module's managed overrides only if the published version is still 7.
python manage.py managed_config_retire example_module --expected-version 7 --apply
```

Use the report to remove site-wide and per-realm settings from the deployment YAML. Before installing the target release, run `doctor` with the target code and candidate deployment YAML, then run `managed_config_preflight --expected-version <published_version>`. Check the published version number again before switching. If it changed, rerun the preflight. The management database retains old drafts and historical versions. Discard and recreate stale drafts. Before rolling back, check that the target release can load the selected historical configuration. If a module name, field type, or credential target changes, migrate the old configuration using a compatible release first. After a credential target changes, enter the credentials for the new target.

Disable OAuth, directory, and SMS adapters in their respective settings and remove references to them. Before switching application code, check the related directory realms, sign-in options, messaging channels, and credential fields. The retirement command above handles `extensions.<id>` overrides for standard configuration modules. [Provider extensions](providers.md) · [Upgrade and rollback](upgrade.md)

### Migrate renamed fields

A transitional release should declare both the old and new fields and be able to read the configuration before and after migration. Use `managed_config_migrate` to preview explicitly renamed fields within the same module and directory realm. This example migrates `caption` to `display_name`. In multi-directory deployments, use the full path `realms.<realm>.extensions.<module ID>.<field>` for per-realm fields. Repeat `--rename` for multiple field renames.

```bash
python manage.py managed_config_migrate example_module --expected-version 7 \
  --rename extensions.example_module.caption=extensions.example_module.display_name --json
```

Replace `7` with the current published version. Review the mappings and blockers in the report. Both field type and value validation must pass. If the target field already has a configured value, resolve it manually first. Migrate sensitive fields, JSON fields, and fields with changed types manually. If an automatic migration could change a credential's target, the command refuses to publish.

After confirming there are no blockers, add `--apply` to the same command. It checks the published version again, migrates the managed overrides according to the explicit mappings, and publishes the result. Other managed overrides and historical versions remain available. If an old field exists only in the deployment YAML, the report flags its path for the operator to migrate manually and leaves the published version number in place. Before switching, run `doctor` and `managed_config_preflight --expected-version <published_version>` with the target code and candidate deployment YAML.
