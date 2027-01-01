# Linux installation package

[简体中文](../linux-install.md) · **English** · [Documentation](README.md)

The Linux installation package runs the application and an HTTPS reverse proxy on a single host. Use the initial setup wizard to create a local system administrator, or supply an application YAML file. The deployment environment provides Redis, external PostgreSQL, LDAP, and any authentication or notification services you enable. To build from source, follow the [Docker Compose deployment guide](deployment.md).

## Prepare the host and deployment files

- Select a package that matches the host architecture. Verify the archive against the `SHA256SUMS` file from the same release and confirm that the archive is marked `OK` before extracting it.
- Prepare a Linux host that can run Docker and Compose 2.30.0 or later. Use a local operations account authorized to install and manage containers. An existing Docker engine can be reused. If you need to install dependencies, confirm the host meets the distribution and kernel requirements first.
- Prepare the HTTPS origin employees will use, along with its certificate chain and private key. Have the directory's LDAPS address, trust chain, and a dedicated directory service account ready. Use the actual HTTPS address when configuring external authentication callbacks. [Directory integration](directory.md) · [Authentication integration](platform-integration.md)
- Prepare a deployment environment file with mode `0600`. Put one `KEY=value` entry on each line and place comments on separate lines. Values pass through to the application as written. The [initial setup wizard guide](setup.md) lists the environment variables for directory credentials and optional features. If `DJANGO_SECRET_KEY` is absent at first install, the installer generates and saves one. For an existing deployment, keep using the original signing key and store it securely.
- The production service binds to `127.0.0.1` on the host by default. To serve other hosts, set `HOST_IP` in the environment file to the IP address of the interface serving application traffic. The default HTTP and HTTPS ports are 80 and 443. Set `HOST_HTTP_PORT` and `HOST_HTTPS_PORT` to override them, and keep the HTTPS entry port consistent with the public origin.

The following example uses the `amd64` package. Substitute your version and paths, then run the commands in a controlled directory.

```bash
sha256sum --ignore-missing --check SHA256SUMS
mkdir sspp-vX.Y.Z-linux-amd64
tar -xzf sspp-vX.Y.Z-linux-amd64.tar.gz -C sspp-vX.Y.Z-linux-amd64
cd sspp-vX.Y.Z-linux-amd64
sha256sum --strict --check SHA256SUMS
```

### Online and offline installation

The online package pulls the application and proxy images from the registry specified in the release configuration. If the deployment host cannot reach that registry, use the `-offline.tar.gz` package for the same version and architecture. It includes the application and proxy images and the archives needed to install Docker and Compose. Verify the archive before transferring it, then extract it on the target host and follow the same installation steps below.

Add `--install-deps` to the installation command only if the host needs Docker or Compose. The installer reuses a working local Docker Unix socket and a compatible Compose plugin. With network access, it obtains pinned dependency versions. Offline installations use `dependencies/docker/` in the package by default. For separately supplied dependencies, add `--dependency-dir /secure/path/docker-dependencies`. Installing the engine for the first time requires a running systemd and the Linux kernel and networking features Docker uses. The installer recognizes Ubuntu 22.04/24.04, Debian 12/13, and the 9/10 releases of Rocky Linux, AlmaLinux, and RHEL on both `amd64` and `arm64`.

The offline package supplies the images and installation dependencies. At runtime, the host still needs to reach the configured LDAP directory, database, cache, and any enabled authentication or notification services.

## Install

Run the installation command from the extracted package directory. These examples use `/opt/sspp`, the default installation directory. To install elsewhere, add `--prefix` on the first install and provide an absolute path with no symbolic links. Run later commands with `bin/sspp` from that directory. When installing multiple deployments on one host, give each deployment its own installation directory, listening ports, and `--project-name`, and run their one-time setup wizards in sequence.

Pass the HTTPS certificate and private key on the command line or place them at `certs/https/server.crt` and `certs/https/server.key` under the installation directory in advance. With a loopback bind address and no supplied certificate, the installer can generate a self-signed certificate valid for 30 days. For a non-loopback address, explicitly pass `--self-signed` to allow generation. Use a certificate trusted by clients for production deployments.

### Use the initial setup wizard

```bash
sudo bash ./install.sh --env /secure/path/deployment.env \
  --home-url https://pwd.example.com \
  --tls-cert /secure/path/server.crt --tls-key /secure/path/server.key \
  --setup
```

If LDAPS uses a private CA, add `--ldap-ca /secure/path/directory-ca.pem` on the first install. The installer imports the certificate to the host location mounted at `/run/sspp/ldap-ca/ca.pem`. If `LDAP_CA_CERTS_FILE` is absent, the installer sets it to that in-container path when it first creates the environment file.

The wizard is accessible only at `127.0.0.1:8765` on the deployment host. For remote administration, forward the port to your own loopback address over a controlled connection. Read the one-time setup token, open `http://127.0.0.1:8765/` in your browser, and enter the token in the form. Enter the site and directory settings, then run the read-only preflight check. Once the check passes, download the configuration as a backup before completing initialization with the local administrator password. [Initial setup wizard](setup.md)

```bash
sudo /opt/sspp/bin/sspp setup-token
```

Transfer the downloaded configuration securely to the deployment host and start the production service. Reuse the management database initialized by the wizard and the original environment file.

```bash
sudo /opt/sspp/bin/sspp install --config /secure/path/config.yaml
```

If the wizard has already initialized SQLite, the installer refuses to start the wizard again. Continue the deployment with the downloaded configuration or its backup.

The YAML generated by the wizard uses file configuration. The management database continues to store administrators, security methods, and audit records. When you finish this first installation with the downloaded YAML, the installer authorizes the file agent for this instance and starts it on compatible hosts. If the agent is unavailable, the local system administrator can view configuration at `/console/settings/` in read-only mode. Setting `SSPP_FILE_CONFIG=0` explicitly turns off the file configuration view.

### Use an existing YAML file

Fill out a copy of the [application configuration template](../../conf/config.en.yaml.example) with your LDAP settings, authentication entry points, management database, and in-container paths for existing certificates. Keep the application YAML and deployment environment file separate.

For a local SQLite management database, set `control.database.name` to `/var/lib/sspp/control.sqlite3`. The file is stored under `data/` in the installation directory. For PostgreSQL, enter the connection settings for the external management database. A private database CA can be stored under `certs/ldap/` in the installation directory. Set `control.database.sslrootcert` to the corresponding file under `/run/sspp/ldap-ca/`.

```bash
sudo bash ./install.sh --env /secure/path/deployment.env \
  --home-url https://pwd.example.com \
  --tls-cert /secure/path/server.crt --tls-key /secure/path/server.key \
  --config /secure/path/config.yaml
```

Check `/healthz` at the actual HTTPS entry point and confirm it returns `{"status":"ok"}`. If the management console is enabled, verify that the first administrator can sign in. Use an authorized employee account to test the enabled sign-in, password change, reset, and unlock flows, then review the corresponding directory audit records. [Employee guide](employee.md) · [Management console](console.md)

## Routine maintenance

Under the installation directory, `config/.env` holds deployment variables, `config/config.yaml` holds application configuration, `certs/` holds certificates, `data/` holds local management data, `releases/` holds release files, and `backups/` holds backups. To change a setting, edit the files in the installation directory, run preflight checks, and restart. Use the packaged examples to prepare the initial configuration.

| Subcommand for `sudo /opt/sspp/bin/sspp` | Purpose |
| --- | --- |
| `status`, `version` | Show service status or the current version. |
| `start`, `stop`, `restart` | Start, stop, or restart the service. At startup, the installer validates the configuration and HTTPS proxy, runs management database migrations as needed, and waits up to 120 seconds for the container health checks. |
| `logs --tail 100 app`, `logs --tail 100 proxy` | View application or proxy logs. Add `--follow` to stream logs. |
| `doctor`, `doctor --online` | Run static configuration checks, optionally with a read-only LDAPS probe. Add `--json` for structured output, or `--realm NAME` to check a specific realm online in a multi-realm deployment. [Deployment checks](doctor.md) |
| `config validate`, `config export` | Validate the deployment configuration or export a redacted summary to check its structure. Use a backup archive to restore the configuration. |
| `uninstall` | Stop and remove the service while retaining the configuration, data, backups, and installed releases in the installation directory. To bring the service back, run `install.sh` from the corresponding extracted package and reuse the original installation directory. |

When you supply existing YAML for an installation or upgrade, the installer keeps the instance's configuration mode and environment settings. In database overlay mode, `SSPP_MANAGED_CONFIG=0` or `1` takes precedence over YAML. Migrate published overrides before authorizing file writes on an older instance. Upgrades preserve the existing mode so operators can choose when to switch. [Switch from database overlay mode](file-config.md#switch-from-database-overlay-mode)

## Restart from Configuration Center

### Read and write file configuration

The host agent works only with `config/config.yaml` in this installation directory. It requires a running systemd, `/usr/bin/python3` version 3.9 or later, and an installation path and parent directories owned by root and protected from writes by other users. The installer generates service settings for this instance. Other installations retain their own permissions.

If you supplied existing YAML or the agent failed to start during first installation, verify `control.enabled: true` and migrate any existing database overrides. Set `SSPP_FILE_CONFIG=1` in `config/.env` under the installation directory. Once the application is running and healthy, run the following commands.

```bash
sudo /opt/sspp/bin/sspp doctor
sudo /opt/sspp/bin/sspp restart-control enable
sudo /opt/sspp/bin/sspp restart-control status
```

The enable command mounts the socket directory read-only in the application container and recreates the running container. When the status is `active`, verify that the configuration form and full YAML are editable in Configuration Center. If the current release directory lacks the agent, supply the original extracted package for the **same installed version**. The command validates the package against the installed version record.

```bash
sudo /opt/sspp/bin/sspp restart-control enable --package /path/to/extracted-release
```

When you save and apply a change, the agent backs up the previous file under `config/backups/`, writes the new configuration, and recreates the application container. If validation, startup, or the health check fails, the agent attempts to restore the previous file and restart the application. Use Configuration Center to check the result or restore a backup. To turn off web-based writes and restarts, disable the agent on the host. Keep the existing file mode setting to retain read-only access. Operators can still edit YAML on the host, run the preflight checks, and run `sspp restart`. [File configuration and recovery](file-config.md)

```bash
sudo /opt/sspp/bin/sspp restart-control disable
```

If the agent is unavailable, check `sspp restart-control status` first. The unit instance name depends on the installation path. For the default path, use the following commands to view the agent log.

```bash
sspp_restart_unit=$(systemd-escape --path --template=sspp-restart@.service -- /opt/sspp)
sudo journalctl --unit "$sspp_restart_unit" --lines 100 --no-pager
```

### Legacy database overlays

On an instance that still uses database overlays, use the same `restart-control` commands to enable or disable web-based restarts. Keep the existing database mode and `SSPP_FILE_CONFIG` setting. The agent handles restarts, and the Configuration Center publication and rollback flows let you check the running version. After disabling the agent, run `sspp restart` on the host to apply changes. [Restart the application to apply configuration](managed-config.md#restart-the-application-to-apply-configuration)

If a newly published configuration prevents startup, set `SSPP_MANAGED_CONFIG` to `0` in `config/.env` under the installation directory. Run `sspp doctor` to validate the YAML, then run `sspp restart` to restore access. This procedure retains the published version in the database.

Before re-enabling managed configuration, identify the application container for this installation. The following commands use the default installation path.

```bash
sspp_project=$(sudo cat /opt/sspp/.project-name)
sudo docker ps --filter "label=com.docker.compose.project=$sspp_project" \
  --filter "label=com.docker.compose.service=app" --format '{{.ID}} {{.Names}}'
```

Replace `APP_CONTAINER` with the application container ID from the previous step. Check the version with the status command, then adjust the rollback arguments to match your deployment. This example republishes version `2` while version `3` is still published. Both commands use `SSPP_MANAGED_CONFIG=1` for that management operation only.

```bash
sudo docker exec -e SSPP_MANAGED_CONFIG=1 APP_CONTAINER python manage.py managed_config_status
sudo docker exec -e SSPP_MANAGED_CONFIG=1 APP_CONTAINER python manage.py managed_config_rollback 2 --expected-version 3
```

After a successful rollback, restore the previous managed configuration setting in `config/.env`. Run `sspp restart`, then check the health endpoint and the running configuration version. [Rollback and startup recovery](managed-config.md#roll-back-and-recover-from-startup-failures)

## Scheduled password expiration reminders

Configure shared Redis, the scope of reminders, and the delivery channels for the selected directory realms. The wizard and older configurations leave scheduled delivery off. To check how many employees qualify for a reminder, do a dry run with `reminders run --realm default`. Replace `default` with the actual directory realm. [Password expiration reminders](notifications.md)

List the directory realms that may receive scheduled reminders in `notifications.expiry.schedule.realms` in the deployment YAML. Use Configuration Center to enable or disable scheduling and to set the time and IANA time zone. This example checks the `default` directory realm daily at 09:00 in the specified time zone.

```yaml
notifications:
  expiry:
    schedule:
      enabled: true
      time: '09:00'
      timezone: 'Asia/Shanghai'
      realms: ['default']
```

After publishing the configuration, restart the service, then install and enable the systemd timer.

```bash
sudo /opt/sspp/bin/sspp reminders enable
sudo /opt/sspp/bin/sspp reminders status
```

The timer checks once per minute and runs reminders only while the application is running. Scheduled runs are recorded by directory realm and local date to prevent repeat deliveries. If the application misses the scheduled minute, wait until the next day or have an administrator check delivery status before sending manually. Use `reminders run --realm default --send` for an explicit one-time send.

Stop the timer with `sudo /opt/sspp/bin/sspp reminders disable`. Run the same command before uninstalling.

## Backup and restore

```bash
sudo /opt/sspp/bin/sspp backup
sudo /opt/sspp/bin/sspp restore /secure/path/sspp-backup.tar.gz
```

By default, `backup` creates an archive with the version and a UTC timestamp under `backups/` in the installation directory. Use `--output FILE` to choose a different destination. The archive contains the application YAML, the deployment environment file, the HTTPS certificate and private key, the LDAP CA, and a consistent copy of the local SQLite management database when used. Schedule a maintenance window for a full SQLite backup. It briefly stops the application and proxy, then starts whichever services were running beforehand. Backup files have mode `0600`. Restrict access when copying them to other storage.

`restore` checks the archive format, checksums, and SQLite copy. The release recorded in the archive must already be installed, and the current database type and SQLite path or PostgreSQL destination must match the archive. You can restore the archive even if settings such as the directory configuration are wrong in the current YAML, provided the file parses and the restore tool can determine the database destination from it.

The tool validates the entire application configuration in the archive. It backs up the current configuration and local data, then switches to the archived release and starts the service. If restore fails, it attempts to recover the previous release and data and restarts only the services that were running before the restore. For a configuration-only backup, pass `--config-only` to both commands. This mode is required for external PostgreSQL. Use the database's own backup tools to preserve and restore the management database, and verify that it is compatible with the application release.

The archive excludes LDAP passwords and lockout state, as well as data stored in external Redis or other separate services.

## Upgrade and roll back

Prepare and verify the archive for the target release, then extract it into a new directory. Pause configuration publishing, password expiration reminders, webhooks, and standalone notification jobs, and let any running jobs finish. Confirm your backup is usable. Run the `sspp` command from the target package so the existing installation can use the new preflight checks. This example uses the default `/opt/sspp` path. If you installed elsewhere, add `--prefix` with the original installation directory. For external PostgreSQL, back up the database and check version compatibility first, then add `--ack-external-db` to the upgrade or rollback command.

```bash
PACKAGE=/secure/path/sspp-vX.Y.Z-linux-amd64
sudo bash "$PACKAGE/deploy/linux/sspp" upgrade "$PACKAGE"
```

The installer checks the currently published configuration version using the target image and the deployment's actual configuration. It stops the old services once preflight checks pass. It verifies the published version number after creating the backup and again between migration and startup. If the number changes, review the publishing history and choose another time to switch releases. If the upgrade fails, the installer attempts to restore the previous configuration and local data and start the previous release. With external PostgreSQL, check whether migrations changed the schema. If necessary, restore the database using its own recovery procedure before starting a compatible application release.

The rollback command selects an older installed release, keeps the current configuration and management data, and skips database migrations. If the older image includes `managed_config_preflight`, the command uses it to check the published configuration. Earlier images that support Configuration Center use their own startup validation. The installer checks the published version number again and attempts to start the older release. If the health check fails, it attempts to reinstate the release that was running before rollback. If the upgrade changed the database schema or wrote records in a new format, stop the application and notification jobs, restore the management data and matching configuration and keys from the pre-upgrade backup, and then start the older release. The version below is an example.

```bash
sudo /opt/sspp/bin/sspp rollback v1.0.0
```

Backup, upgrade, and restore pause the file agent for this instance during maintenance. If Configuration Center still shows a file apply or recovery in progress, wait for its result before starting maintenance. After switching to an older release that lacks Linux file agent support, the agent stays stopped. Maintain configuration from the host while running that release.

After switching releases, check the HTTPS health endpoint, the enabled employee authentication entry points, and the management console. Use the directory's procedures to handle password changes and lockout state already recorded there. [Upgrade validation and rollback](upgrade.md)

## Build distribution packages from source

Use the repository packaging script in an environment where you have already built the application and proxy images for the same release. Set `SSPP_RELEASE_APP_IMAGE` and `SSPP_RELEASE_PROXY_IMAGE` to the two image references for the target architecture. For an online release, pin the image references to digests so the installer pulls the same images.

```bash
bash deploy/linux/build-release.sh --version v1.0.0 --arch amd64 \
  --app-image "$SSPP_RELEASE_APP_IMAGE" --proxy-image "$SSPP_RELEASE_PROXY_IMAGE" \
  --output ./dist
```

For an offline package, add `--offline --dependency-dir ./docker-dependencies-amd64` and make sure the corresponding application and proxy images are present in the local Docker engine. Create the dependency directory on a packaging host with network access, or use `--source-dir` to supply files previously obtained at the pinned versions. The output directory in the next example must not exist yet.

```bash
bash deploy/linux/fetch-docker.sh --arch amd64 --output ./docker-dependencies-amd64
```

For ARM64 packages, use `--arch arm64` and supply the corresponding images and dependencies. Packages for the same release can share an output directory. Keep separate checksum files for each release.

| Distribution file | Contents |
| --- | --- |
| `sspp-vX.Y.Z-linux-<arch>.tar.gz` | Installer, management command, Compose configuration, example application and environment files, version, image references, license, and the internal checksum list. |
| `sspp-vX.Y.Z-linux-<arch>-offline.tar.gz` | The same installation files, plus `images/sspp-images.tar` and `dependencies/docker/`. |
| `SHA256SUMS` | The SHA-256 checksum file shipped alongside the release archives. |

The release workflow checks out a single tag, records the source commits for the application and proxy images, and verifies each archive by architecture. Release checks select the closest earlier officially published `vX.Y.Z` tag in this repository. To test against an earlier official release, set the repository variable `SSPP_PREVIOUS_RELEASE_TAG`. The workflow downloads that release's offline archive for each architecture and verifies the release checksum list and package version. A missing archive or failed verification causes the release check to fail. For the first release, when no previous archive exists, the workflow tests initial installation, backup, and restore.

When a previous archive exists, the release check installs the previous release with an isolated OpenLDAP directory and SQLite, upgrades it to the target release, and restores the previous images and data from the pre-upgrade backup. The exercise uses a test host already running Docker. Validate `--install-deps`, external database backup and restore, and live authentication integrations separately in staging. The deployment operator supplies production configuration, credentials, database backups, and certificate private keys separately.
