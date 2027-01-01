# Edit config.yaml directly

[简体中文](../file-config.md) · **English** · [Documentation](README.md)

New deployments use `config.yaml` as their configuration source. The deployment environment supplies any variables referenced by the file. The application resolves those references and loads its settings at startup. The management database continues to hold accounts, permissions, approvals, audit records, and other application data. Deployments with existing database overrides can export them before switching.

Site-wide system administrators with recent console MFA can open Configuration Center (配置中心) under **Platform settings** (平台设置), or go directly to `/console/settings/?mode=form`. The form requires JavaScript. With file writing disabled, the form shows registered public fields as read-only. After you configure the file agent and enable writing, the form and **YAML** tab (`?mode=yaml`) use the same file.

The form masks sensitive plaintext saved in the file. The mask appears as a placeholder in text or number inputs and next to the field status for other controls. Unset sensitive values remain blank. Certain secrets bound to an application target, such as `client_secret` and `app_secret`, can show the first and last four characters when they have at least 16 printable characters and contain no whitespace. Passwords, tokens, and other sensitive values that do not qualify for a partial hint are fully masked.

The form displays a single environment reference as `${NAME}`. Embedded defaults and resolved values stay on the server. Values that combine references or include additional text are masked. Form previews and backup comparisons use the same rules.

Site-wide system administrators with recent MFA can view the raw YAML and raw historical diffs. Those views show any plaintext secrets stored in the file or backups. Supply secrets through the restricted deployment environment and keep the variable references in YAML. Keep secrets out of change descriptions and screenshots.

## View field help

The **Configuration index** (配置目录) groups modules in collapsible categories. **Search names or keys** (搜索名称或配置键) expands categories with matching fields or modules. Clearing the search restores the previous expansion state. Filter modules by directory realm, or select **Show changed modules only** (只显示已修改模块) to review your edits. Use the realm menu in the console header to switch the scope of approvals, audit, and diagnostics.

On wide screens, the configuration index stays on the left while the fields scroll independently. On narrow screens, use **Configuration index** to open the drawer. Selecting a module closes the drawer and moves to that module. Press Esc to close the drawer and return to the button.

In the YAML editor, search the left sidebar by key or displayed field name to jump to the matching line. You can also place the cursor on a key to see its description above the editor. The bundled examples and module declarations describe units, options, list formats, and prerequisites. Viewing help leaves the file untouched. You can edit inline mappings, list items, and custom keys directly even when they lack individual hints. [Bundled example](../../conf/config.en.yaml.example)

For example, when changing expiration reminders, check these fields in the existing `notifications.expiry` section. Use one section per key.

```yaml
notifications:
  expiry:
    days: [7, 3, 1, 0]  # Remind 7, 3, and 1 day before expiration and on the day of expiration.
    schedule:
      enabled: false  # Set up shared Redis and the scheduler before enabling this setting.
      time: '18:30'  # Quote the time and use the 24-hour clock.
      timezone: 'Asia/Shanghai'
      realms: [default]  # In a multi-directory deployment, list the actual directory realms.
```

An example shows one way to write a value. A default describes what happens when a field is omitted. A recommendation is operational guidance. An empty string, an empty list, and an omitted field can behave differently. For example, when the SMTP port is omitted, the application selects it based on the TLS mode. Setting the port explicitly to `25` makes the application connect on port 25.

## Daily use

Labels in parentheses match the Simplified Chinese interface.

1. Open Configuration Center (配置中心), choose a group, and change the fields you need. Existing identifiers such as application IDs are masked by default. Values longer than eight characters can show the first and last four. Values of eight characters or fewer are fully masked. To see a non-sensitive identifier entered directly in the file, choose **Edit ID** (编辑 ID) on its writable field. The mask returns when you leave the input. For an identifier supplied through an environment variable, the input shows a placeholder. Enter a new value to replace the reference or leave the input blank to keep it. Unedited fields keep their values. Text fields that allow it can be set to an explicit empty string. If the binding target stays the same, leave a credential input blank to keep its value. The mask is a display hint. Applying the form saves values you enter and removals you request. **Restore default** (恢复默认) removes the key from the file so the application uses its inheritance rules or default. A missing required field prevents you from applying the changes.
2. Open the YAML editor to add a module or change a setting with a complex structure. To add SMS or enterprise application settings, open **Add Configuration Section** (添加配置段), check the example, and insert missing fields. Existing keys stay in place. The editor inserts credential fields as empty values. Supply the credentials in the deployment environment and reference them in YAML. Configuration determines which modules are active.
3. Choose **Preview diff** (预览差异) and review edits and deletions across the groups you changed. The form preview shows differences in pages when there are more than 10 entries. Validation checks field types, module requirements, and conditions the application needs to start. Use the separate read-only directory connection check when you need to verify connectivity. File validation sends no SMS messages and makes no directory writes. The preview expires after 10 minutes. Preview again after making changes.
4. Choose **Apply and restart** (确认应用并重启) to apply all changes in the preview at once. The agent backs up the current file, replaces it atomically, and restarts the application and any running reminder scheduler. The page shows progress. If someone saves a newer file first, the application rejects the overwrite and keeps your edits in the current tab. Review the latest disk version and merge changes you need to keep.
5. If the restart or health check fails, the agent attempts to restore the backup and restart again. If an external process replaces the file in the meantime, the agent keeps that change and reports the conflict. If the restore fails, check the service and backup on the deployment host. After the health check passes, test directory connections, third-party sign-in, and notification channels as applicable.

The footer shows how many fields have unsaved edits. Use **Discard changes** (放弃修改) to clear all edits in the form, or choose **Discard changes in this module** (放弃本模块修改) next to the module heading to clear its edits. Both actions ask for confirmation. **Pending changes** (待应用修改) in the page header means the file on disk differs from the configuration the app has loaded. Review the file before applying it again.

With JavaScript enabled, the current page keeps unsaved edits in memory while you check the configuration, preview the diff, or apply changes. If verification expires, follow the prompt to verify with the same account in a new tab. Return to the original page and retry. If the network drops after submission, check the apply status in a new tab before submitting again. Refreshing or closing the original page discards unsaved edits.

Use **Backups and restores** (备份与回档) to back up the file on disk. The form's backup list shows only file names and UTC timestamps. Open the YAML tab's backup list to see the account, notes, and raw diff. In the form, **Compare and restore** (对比并回档) shows field-level changes with the same masking rules as the form preview. It flags any changes it cannot safely show. To review the raw differences before confirming, compare the same backup from the YAML tab.

The `backups/` directory beside the file keeps the last 20 raw copies. A restore backs up the current file first and applies the complete YAML from the selected backup. Handle environment variables, certificates, databases, and other external files separately. The repository ignores `conf/backups/` and local configuration copies by default. If you use a custom path, keep its backups outside the source repository.

### Choose multiple options and enter list values

For sign-in methods and the directory realms that use approvals, use **Choose options** (选择选项) to open the search and checkboxes. The selected values appear as tags in configuration order. Remove them one at a time or use **Clear selections** (清除所选项) to remove all enabled selections. Press Esc to close the panel and return to the button.

For `app.allowed_hosts` and `oauth_providers.oidc.allowed_email_domains`, enter one value and press Enter or select **Add tag** (添加标签). Each entry appends the full value to the list. For `login.order` and recovery verification combinations, use their list controls to preserve the order.

### File format and preservation

The form edits selected fields and preserves untouched source text, including comments, key order, and variable references. Replacing a list, inline mapping, or multiline value can change its formatting. If the application cannot verify that the result matches the requested changes, it rejects the form edit. Use the YAML editor to review and edit the source. The form shows field-level changes and only flags the existence of changes it cannot display safely.

The file editor accepts one UTF-8 YAML mapping up to 512 KiB. Validation rejects duplicate keys, anchors, aliases, and custom tags. Submitting a file as-is preserves line endings. Edits follow the file's consistent LF or CRLF convention. To disable the management console, use the deployment configuration. While it is disabled, use the deployment host for file restores.

## Edit YAML in an IDE

Keep the bundled schema beside the YAML file. When you use the Red Hat YAML extension for VS Code, the first line of either language's sample associates it with the local schema. Copy the line to the top of an existing YAML file, adjusting the relative path if you move the file. [config.schema.json](../../conf/config.schema.json) · [Red Hat YAML extension instructions](https://github.com/redhat-developer/vscode-yaml#using-a-modeline)

```yaml
# yaml-language-server: $schema=./config.schema.json
```

The IDE can suggest keys, data types, and enumeration values. Module capabilities and deployment settings determine whether the full configuration is valid. Run preflight before applying changes to check credential references and cross-field requirements. [Deployment preflight checks](doctor.md)

## Switch from database overlay mode

1. Back up the previous deployment's YAML, environment file, management database, associated keys, old images, and agent configuration. Rehearse in an isolated environment first. In the maintenance window, pause configuration publishing and scheduled writes, then resolve unpublished drafts. Drafts are outside the running configuration.
2. Use an application version that provides the export command. Keep legacy database management enabled and run the read-only rehearsal with the old environment's YAML, variables, and management database. It reports the published version, the draft count, how many values need environment references, and whether the resolved configurations match. It omits configuration values and checks the startup settings for file mode. Version `0` indicates that no configuration has been published.

   ```bash
   # Rehearse in the application's runtime environment and check the version and equivalence result.
   python manage.py managed_config_export
   ```

3. After the configurations match, create a `0700` output directory that the command's runtime user owns. For containers, provide a writable mount owned by that user. Replace `7` with the published version from the rehearsal. If unpublished drafts remain, back them up and handle them separately. Add `--allow-drafts` only after confirming that the candidate should use the published configuration alone.

   ```bash
   # Generate candidate files in a restricted directory.
   mkdir -m 0700 ./sspp-migration
   python manage.py managed_config_export --expected-version 7 --output-dir ./sspp-migration
   ```

4. The command writes `config.candidate.yaml` and, if needed, `candidate.env` with permissions `0600`. The candidate YAML can retain plaintext credentials from the old file, so protect it to the same standard. Keep the existing environment variables and file mounts. If the command produces `candidate.env`, add it as a `format: raw` `env_file` for the application and scheduler in Compose. For native systemd, import the variables using `EnvironmentFile` quoting rules. The candidate environment file contains data. Keep it out of the source repository and avoid executing it with a shell.
5. Test the candidate YAML with the target release. Set `SSPP_MANAGED_CONFIG=0` in the candidate environment and run `doctor` using a file path readable from the application process. After checking equivalence, verify the sign-in methods, directory realms, and scheduler settings. For read-only forms, set `control.file_config: true` in YAML. To enable console writes, set `SSPP_FILE_CONFIG=1` and configure the matching version of the agent. Check the published version again before cutover. If it has changed, repeat the rehearsal.
6. Use the candidate as the running configuration. Recreate the application and long-running tasks, then run the health checks and verify the live operations. Keep the original YAML, environment, management database, and agent configuration together for rollback. If you roll back, restore the old file and its original database overrides together. [Upgrade and rollback](upgrade.md)

## Configure the host agent

Use the matching release's `agent.py`, `file_agent.py`, and `wrapper.py` and install the file agent drop-in for your deployment type. The agent handles only the absolute path specified at startup. The web process requests operations through a restricted socket and requires read access to the file. [Standard Docker Compose](deployment.md#standard-docker-compose) · [Native systemd](deployment.md#native-systemd)

For a standard Compose installation at `/opt/sspp-dev`, add the following option to the existing restart service's `ExecStart` before the `--` argument separator. The path must match the host file bind-mounted at `/run/sspp/config.yaml` inside the container.

```text
--config-file /opt/sspp-dev/conf/config.yaml
```

If the service uses `ProtectSystem=strict`, add the following lines to `[Service]`. The directory must be owned by root and writable only by root. The recommended permissions for the configuration file are `0640`, with root as the owner and read access for the application group. Use `0700` for the backup directory and `0600` for the backup files.

```ini
ReadWritePaths=/opt/sspp-dev/conf
TimeoutStopSec=300
```

After changing the service, run `systemctl daemon-reload` and restart the corresponding agent unit. Switch the application and agent together. If the file agent is unavailable, the management console reports that the file cannot be read or written. The application still loads its configuration from disk.

The Linux installation package uses `config/config.yaml` under its installation directory. The installer configures the file agent for eligible first-time wizard installations. When installing from existing YAML or migrating an older instance, check its configuration source before enabling the agent as described in the package guide. Use `sspp restart-control status` to check the agent. [Configuration Center restarts on packaged Linux deployments](linux-install.md#restart-from-configuration-center)
