# Deploy with Docker Compose

[简体中文](../deployment.md) · **English** · [Documentation](README.md)

New deployments load settings from `config.yaml`. With the management database enabled, Configuration Center can display the fields. To write YAML from the browser, configure the host file agent. Deployments with existing database overrides should migrate before switching. [Native file mode](file-config.md)

Compose builds the application and Nginx images from source. Nginx serves public HTTPS traffic and static assets. The Gunicorn application is reachable only inside the Compose network. The Compose service names are `password-self-openresty` and `password-self-service`, respectively. During an upgrade, keep the previous release directory and use the same Compose project name and data volume to verify the target release and the published configuration. [Upgrade and rollback](upgrade.md) · [Linux installation package](linux-install.md)

The built-in gateway hides the Nginx version and filters the upstream response headers `Server`, `X-Powered-By`, `X-Version`, `X-App-Version`, and `X-Runtime-Version`. The product name may still appear in gateway responses. The setup wizard and development server hide their Python and WSGI versions. The web service disables Django's technical error pages even when you enable `app.debug` in development. Check the service logs when troubleshooting. If a load balancer or another gateway sits in front, check the response headers, redirects, and error pages it generates.

## 1. Prepare the environment and certificates

Prepare the environment file in the project root for the new deployment. Use a Docker Compose version that supports `docker compose up --wait`.

```bash
umask 077
cp .env.example .env
```

1. Keep `ENABLE_HTTPS=true` in `.env` and set `HOME_URL` to the HTTPS origin employees will use. If the public HTTPS port differs from 443, include it in `HOME_URL` and set `HOST_HTTPS_PORT` to the actual listening port. The default is `HOST_IP=127.0.0.1`. If other hosts need access, specify the address the service should bind to on the deployment host and check the firewall.
2. Save `DJANGO_SECRET_KEY`, directory credentials, and other credentials referenced by the application configuration in `.env` with mode `0600`. You can generate an application signing key with `openssl rand -hex 32`. If you use the setup wizard, supply both `LDAP_LOGIN_USER` and `LDAP_LOGIN_PASSWORD`. Scope the dedicated service account's search permissions to the employees it serves and delegate write permissions as needed. [Directory connection and permissions](directory.md)
3. Place the HTTPS certificate chain and private key in `run/nginx/certs/`. The default filenames are `server.crt` and `server.key`. The certificate must cover the host name in `HOME_URL`, and Nginx must be able to read the private key without prompting. If you use different filenames, set `CERT_FILE_NAME` and `KEY_FILE_NAME` in `.env`.
4. If LDAP uses a private CA, place the PEM CA file in `run/ldap/certs/`. Allow the application group to traverse the certificate directory and read the CA file. Use an LDAP host name that matches the directory certificate. The wizard reads the in-container path from `LDAP_CA_CERTS_FILE`, for example `/run/sspp/ldap-ca/company-ca.pem`. When editing the YAML directly, set that path in `ldap.ad.tls.ca_certs_file` or `ldap.openldap.tls.ca_certs_file`.

## 2. Obtain the application configuration

### Download from the wizard

Use the wizard for new deployments only. Run the wizard and production Compose files from the same project directory so they use the same management database. SQLite defaults to `/var/lib/sspp/control.sqlite3` on the `control-data` volume. For PostgreSQL, set `SSPP_DB_ENGINE=postgresql` in `.env` and supply `SSPP_DB_NAME`, `SSPP_DB_USER`, `SSPP_DB_PASSWORD`, `SSPP_DB_HOST`, and any required port and TLS settings. If you use external authentication, supply the corresponding credentials before starting the wizard. [Initial setup wizard](setup.md)

If PostgreSQL uses a private CA, place the CA file in the mounted `run/ldap/certs/` directory. Set `SSPP_DB_SSLROOTCERT` to the file's in-container path and set `SSPP_DB_SSLMODE=verify-full`.

```bash
docker compose -f docker-compose.setup.yaml up --build setup
```

Read the one-time token in another terminal from the same project directory.

```bash
docker compose -f docker-compose.setup.yaml exec -T setup cat /tmp/sspp-setup.token
```

Open `http://127.0.0.1:8765/` in a browser on the deployment host. For remote administration, use SSH or another controlled connection to forward the loopback port to your workstation and keep the wizard port accessible only locally. Enter the token and configuration in the form, then run preflight checks. The site's HTTPS address should match `HOME_URL` in `.env`. After the checks pass, back up the configuration before submitting the administrator password. Save the downloaded file as `conf/config.yaml`, or use the path specified by `SSPP_CONFIG_FILE` if set. After the wizard exits, remove the one-time container and keep the management data volume.

```bash
docker compose -f docker-compose.setup.yaml rm -f setup
```

### Edit YAML directly

```bash
cp conf/config.en.yaml.example conf/config.yaml
```

Configure the directory in `conf/config.yaml` and make sure `oauth.home_url` matches `HOME_URL`. For a web-only deployment, set `auth.providers` to `[]` and leave `auth.provider` empty or remove it. When enabling an external platform, configure its credentials and callback. [Directory settings](directory.md) · [Authentication integration](platform-integration.md) · [Multiple directory realms](realms.md)

### Set read permissions

The application container runs as `10001:10001` and the proxy container as `101:101`. On Linux hosts that use these UID/GID pairs directly, use the following commands to set permissions on the default paths. With rootless Docker or a user namespace, set permissions for the actual host mappings.

```bash
sudo chgrp 10001 conf/config.yaml
sudo chmod 0640 conf/config.yaml
sudo chgrp 101 run/nginx/certs run/nginx/certs/server.crt run/nginx/certs/server.key
sudo chmod 0750 run/nginx/certs
sudo chmod 0640 run/nginx/certs/server.crt run/nginx/certs/server.key
```

Set `SSPP_CONFIG_FILE`, `SSPP_TLS_DIR`, and `SSPP_LDAP_CA_DIR` in `.env` to use different host paths. The application mounts the YAML and directory CA read-only. Nginx mounts the HTTPS certificates separately, also read-only. Keep the LDAP CA mount directory even if the system already trusts the CA. The Compose reverse proxy overwrites forwarding headers. The application YAML can retain the example's reference to `TRUST_PROXY_HEADERS`.

## 3. Choose a cache and management database

| Deployment | Cache | Management database |
| --- | --- | --- |
| One application instance and one Gunicorn worker | You can keep `cache.backend: memory`, `APP_REPLICAS=1`, and `GUNICORN_WORKERS=1`. Users need to sign in again after the application process restarts. | If management features are enabled, use SQLite or external PostgreSQL. |
| Multiple application instances or Gunicorn workers | Use shared Redis. Use the same `cache.key_prefix` across instances and a distinct prefix for each environment. | Use a shared external PostgreSQL database when running multiple instances with management features enabled. |

For Redis, set `cache.backend` to `redis` and specify the service address in `cache.redis.url` or through the `REDIS_URL` variable referenced in the example. Verify that the application container can reach Redis and the external database. The Compose file defines the application and proxy services. The deployment environment provides Redis and PostgreSQL.

For the management console, approvals, personal contact details, TOTP, personal recovery codes, or passkeys, enable `control.enabled` and migrate the management database. For SQLite, you can set `control.database.name` to `/var/lib/sspp/control.sqlite3`. Compose mounts the `control-data` volume at `/var/lib/sspp` and reuses it when recreating containers. Configure PostgreSQL under `control.database` with a dedicated management database and its own backup plan. Include the management database and its encryption keys in the same backup process. [Management console](console.md) · [Recovery policies](recovery.md) · [Personal security methods](factors.md)

## 4. Build, run preflight checks, and start

```bash
docker compose config --quiet
docker compose build
docker compose run --rm --no-deps password-self-service python manage.py doctor
```

Fix any errors in the preflight report. To verify that LDAPS is reachable, run a read-only probe with the same application container settings. [Deployment checks](doctor.md)

If `control.enabled` is on, use the application image you just built to initialize or migrate the management database. If the wizard already migrated the same database, proceed to startup. Use the administrator created by the wizard or create the first administrator from the command line. [Create an administrator and grant permissions](console.md#create-an-administrator-and-grant-roles)

```bash
docker compose run --rm --no-deps password-self-service python manage.py migrate --noinput
```

After starting the service, access the health endpoint on the actual public domain. Replace the domain and port in the example as needed.

```bash
docker compose up -d --wait
docker compose ps
curl -fsS https://pwd.company.example/healthz
```

A response of `{"status": "ok"}` confirms that the HTTPS request reached the application through the proxy. Use a dedicated account to verify directory sign-in or external callbacks, password changes with the current password, resets, and unlocks, according to your configuration. Check standalone recovery, approvals, and notifications if enabled. Use the directory audit records to confirm the target, operation, and result of each write. [Employee entry points](employee.md)

### Mount one plugin

With an application image that supports plugins, operators can mount a reviewed plugin directory read-only. This example uses an SMS plugin named `example`. The host directory must already exist, and container user `10001` needs read access. The target directory's kind and ID must match `manifest.json`. Each mount covers one plugin and leaves the other plugins in the image available. Provide credentials through the deployment environment as usual. [Plugin development specification](plugins.md)

Save `compose.plugin.yaml` in the project root. If you already use other override files, preserve their order and append this file. If you use the restart agent, set `COMPOSE_FILE` in the project's `.env` to the full file list so the mount survives container recreation. The commands below assume this is your only override. Run them from the existing project directory.

```yaml
services:
  password-self-service:
    volumes:
      - &example-plugin
        type: bind
        source: /opt/sspp-plugins/sms/example
        target: /opt/project/plugins/sms/example
        read_only: true
        bind: {create_host_path: false}
  expiry-scheduler:
    volumes:
      - *example-plugin
```

```bash
# Check the merged files and run the application preflight with the same mount.
docker compose -f docker-compose.yaml -f compose.plugin.yaml config --quiet
docker compose -f docker-compose.yaml -f compose.plugin.yaml run --rm --no-deps password-self-service python manage.py doctor
# Recreate the web container and wait for it to pass its health check.
docker compose -f docker-compose.yaml -f compose.plugin.yaml up -d --force-recreate --wait password-self-service
```

If the expiration scheduler is already running, recreate it using the same files so the background jobs load the same plugin.

```bash
# Run this only if the project already uses the expiration scheduler.
docker compose -f docker-compose.yaml -f compose.plugin.yaml --profile expiry up -d --no-deps --force-recreate --wait expiry-scheduler
```

If the first-time setup wizard also needs the plugin, save a separate `compose.setup.plugin.yaml` with the same mount under the `setup` service.

```yaml
services:
  setup:
    volumes:
      - type: bind
        source: /opt/sspp-plugins/sms/example
        target: /opt/project/plugins/sms/example
        read_only: true
        bind: {create_host_path: false}
```

```bash
# Check the wizard configuration from the existing project, then recreate its container.
docker compose -f docker-compose.setup.yaml -f compose.setup.plugin.yaml config --quiet
docker compose -f docker-compose.setup.yaml -f compose.setup.plugin.yaml up --build --force-recreate setup
```

Use the same two files when reading the wizard's token and removing its container after setup. After updating the plugin, run the preflight again with the same overrides and recreate the containers that use it.

## 5. Enable Configuration Center

New templates and wizard downloads set `control.file_config: true` and `control.managed_config: false`. The wizard initializes the management database. When editing YAML directly, set `control.enabled: true` and run the database migrations before signing in at `/console/settings/?mode=form` on the production HTTPS origin. The form is read-only until you enable file writing.

After editing the YAML on the host, run preflight and recreate the containers to load the file. If the reminder scheduler is running, use the same Compose profile you used to start it.

```bash
# In the deployment directory, check the YAML the application will load.
docker compose run --rm --no-deps password-self-service python manage.py doctor
# Recreate the services and wait for the health checks to pass.
docker compose up -d --force-recreate --wait
```

Deployments retaining database overrides continue with the legacy publishing workflow. `SSPP_MANAGED_CONFIG=1` keeps legacy mode active when `SSPP_FILE_CONFIG=1` is absent. To switch to file mode, rehearse the export, generate the candidate, and check equivalence before setting `SSPP_MANAGED_CONFIG=0`. For browser-based editing, also set `SSPP_FILE_CONFIG=1` and configure the agent below. This flag disables database overrides. [Migrate database overrides](file-config.md#switch-from-database-overlay-mode) · [Legacy publishing and recovery](managed-config.md)

### Optional restarts from Configuration Center

On a single Linux host, a host agent lets system administrators confirm and apply changes and request a restart from Configuration Center. To restart after a legacy publish, use the ordinary service unit. Browser-based file writing also requires the file agent drop-in with paths that match the deployment. Follow the installation package guide for packaged Linux deployments. [Linux installation package](linux-install.md#restart-from-configuration-center)

Both standard Compose and native systemd use the local Unix socket `/run/sspp-restart/control.sock` by default. Choose one deployment method per host. Have root maintain the agent, the scripts and systemd units it uses, and the fixed project paths. Restrict write access to these files. The example units create the runtime directory, and the web process accesses the socket through a dedicated group. If you customize the location, set `SSPP_RESTART_SOCKET` in the application environment to an absolute path the web process can access and point it to the socket the agent actually listens on. Keep the Docker management socket out of the web container.

#### Standard Docker Compose

The example uses the system Docker binary at `/usr/bin/docker` and the local Docker service. From the source directory for the running release, install the agent scripts at the path in the service unit, then install the unit.

```bash
sudo install -d -o root -g root -m 0755 /usr/local/lib/sspp/restart
sudo install -o root -g root -m 0644 deploy/restart/agent.py deploy/restart/file_agent.py deploy/restart/wrapper.py /usr/local/lib/sspp/restart/
sudo install -o root -g root -m 0644 deploy/restart/sspp-restart-compose.service /etc/systemd/system/
sudoedit /etc/systemd/system/sspp-restart-compose.service
```

The example service unit uses `/opt/sspp-dev` as the Compose project directory. Set the project directory and `.env` path in the command to their actual absolute paths. Root must manage the project directory, `.env`, all referenced Compose files, and their parent directories. Restrict write access for non-root users. If you specify files with the agent's `--compose-file` argument, pass an absolute path for each one and repeat the argument in load order. Use the same Compose project and file list for subsequent manual operations.

Set the following file list in the project's `.env`. If files are already listed in `COMPOSE_FILE`, preserve their order and append the restart override file. The override mounts the host socket directory `/run/sspp-restart` read-only in the web container.

```dotenv
COMPOSE_FILE=docker-compose.yaml:deploy/restart/compose.override.yaml
```

For browser-based file writing, install the following systemd drop-in and adjust its paths for the actual project. Its `--config-file` must match the host file mounted at `/run/sspp/config.yaml` in the web container. Also set `SSPP_FILE_CONFIG=1` in the project's `.env`. Keep the ordinary service unit on its own if you only need restarts.

```bash
# Install the file agent's systemd drop-in from the matching source release.
sudo install -D -o root -g root -m 0644 deploy/restart/file-config-compose.conf \
  /etc/systemd/system/sspp-restart-compose.service.d/file-config.conf
# Set the YAML path, project directory, application group, and fixed agent command.
sudoedit /etc/systemd/system/sspp-restart-compose.service.d/file-config.conf
```

Start the agent, then use the same Compose project to run preflight checks and recreate the web container. The agent also restarts `expiry-scheduler` if it is already running in the same project.

```bash
sudo systemctl daemon-reload
sudo systemctl enable sspp-restart-compose.service
sudo systemctl restart sspp-restart-compose.service
docker compose config --quiet
docker compose run --rm --no-deps password-self-service python manage.py doctor
docker compose up -d --force-recreate --wait password-self-service
sudo systemctl status sspp-restart-compose.service
```

Sign in to Configuration Center and confirm that the form can preview changes. If the agent is unavailable, check the status and logs for `sspp-restart-compose.service` and verify the file path, socket mount, and application group. To disable file writing, remove `SSPP_FILE_CONFIG=1` and recreate the application in the same project. To also disable the agent, remove its override from `COMPOSE_FILE`, recreate the web container, and run `sudo systemctl disable --now sspp-restart-compose.service`.

#### Native systemd

For an existing native Python deployment, use `deploy/restart/sspp-app.service` as a reference to ensure the application runs as a dedicated non-root user. Install `agent.py`, `file_agent.py`, and `wrapper.py` from the same release as described above. Use `deploy/restart/sspp-restart-systemd.service`. Edit the unit as root to set the actual application working directory, environment file, Python path, service unit, user, and group. The health probe uses the application's own loopback port and an allowed HTTP Host. With an HTTPS reverse proxy, configure trusted forwarding headers in the application environment. For development deployments that use HTTP only, pass `--health-scheme http` to the wrapper.

Match the agent's `--gid` to the application's group ID, `10001` in this example. For SQLite, make sure the application account can write to the management database file and its data directory. If you use a long-running scheduler unit, specify its fixed name with `--scheduler-unit`. The agent restarts the scheduler only if it is already running.

```bash
sudo install -o root -g root -m 0644 deploy/restart/sspp-restart-systemd.service /etc/systemd/system/
sudoedit /etc/systemd/system/sspp-restart-systemd.service
```

For browser-based file writing, install the systemd drop-in below. Set `APP_CONFIG_FILE` and `SSPP_FILE_CONFIG=1` in the application and scheduler environments. `APP_CONFIG_FILE` must point to the file configured for the agent. The example uses `/etc/sspp/config.yaml`. Give the application user read access to the file.

```bash
# Install the file agent's systemd drop-in from the matching source release.
sudo install -D -o root -g root -m 0644 deploy/restart/file-config-systemd.conf \
  /etc/systemd/system/sspp-restart-systemd.service.d/file-config.conf
# Check the YAML path, writable directory, and application unit.
sudoedit /etc/systemd/system/sspp-restart-systemd.service.d/file-config.conf
```

Run `python manage.py doctor` in the actual application environment. Once preflight passes, reload systemd and start the agent. If you changed application or scheduler environment variables, restart the corresponding units as well.

```bash
sudo systemctl daemon-reload
sudo systemctl enable sspp-restart-systemd.service
sudo systemctl restart sspp-restart-systemd.service
sudo systemctl status sspp-restart-systemd.service
```

Check that the form permits edits in Configuration Center. To disable the agent, first remove file writing from the application environment and restart the application, then run `sudo systemctl disable --now sspp-restart-systemd.service`. When you apply YAML manually, restart the application unit and related long-running tasks. [Native file mode](file-config.md)

## 6. Schedule password expiration reminders

Configure shared Redis, the reminder scope for each directory realm, and the delivery channels. Run `python manage.py remind_expiry --realm default` in the application container for a dry run. Replace `default` with the actual directory realm. [Password expiration reminders](notifications.md)

`notifications.expiry.schedule` is disabled by default. Before enabling it, specify which directory realms should receive scheduled reminders in the YAML `realms` list. Use `HH:MM` for `time` and an IANA time zone such as `Asia/Shanghai` for `timezone`. You can also enable or disable scheduling and change the time and time zone through Configuration Center.

```yaml
notifications:
  expiry:
    schedule:
      enabled: true
      time: '09:00'
      timezone: 'Asia/Shanghai'
      realms: ['default']
```

Use the `expiry` profile to start a separate scheduler. It reuses the application's configuration, CA, and management database and records completed runs by directory realm and local date. After publishing or changing the configuration, use the same command to recreate the application and scheduler containers.

```bash
docker compose --profile expiry up -d --build --force-recreate --wait
docker compose exec -T expiry-scheduler python manage.py schedule_expiry --status
```

Use `docker compose --profile expiry stop expiry-scheduler` to stop the scheduler while the application continues running. To retire the scheduler, you can also disable the schedule in YAML and apply the change.

## 7. Operations and maintenance

If startup or requests fail, check container status and the application and proxy logs first.

```bash
docker compose logs --tail 100 password-self-service password-self-openresty
```

Access logs record the method, path, and status and omit URL query strings and request bodies. The application also writes redacted audit records. Compose rotates up to 10 log files per container at 30 MB each by default. Set up separate collection and access controls for long-term retention. [Audit](audit.md) · [Monitoring](monitoring.md)

After changing YAML, `.env`, or certificates, recreate the containers to apply the changes and check the health endpoint and affected entry points again. If the deployment uses an in-memory cache, let employees know they need to sign in again.

```bash
docker compose up -d --force-recreate --wait
```
