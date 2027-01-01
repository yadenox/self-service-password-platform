# Deployment preflight checks

[简体中文](../doctor.md) · **English** · [Documentation](README.md)

Run `doctor` before startup to check the configuration the application will use. The command uses `APP_CONFIG_FILE` when set. Otherwise, it reads `conf/config.<APP_ENV>.yaml` if `APP_ENV` is set, or `conf/config.yaml` by default. Run it with the application's environment variables, mounts, and runtime account to verify the actual read permissions.

`doctor` checks the deployment YAML and environment variables. Deployments that retain legacy database overrides also run the [published configuration preflight](#published-configuration-preflight) with the target application version before upgrades, YAML replacements, or extension retirement. The first-time setup wizard checks the primary directory and service account permissions before creating the administrator. For OpenLDAP, it also checks the schema attributes required by the configuration. [What the wizard checks](setup.md#what-the-wizard-checks)

## Static checks

After building the image, run the preflight check before starting the Compose services.

```bash
# Run from the Compose deployment directory to check the YAML with the application image and deployment mounts.
docker compose run --rm --no-deps password-self-service python manage.py doctor
```

If a Python runtime is already available, run the check from the project root with the deployment environment.

```bash
# Run from the project root with the application's Python environment to check the YAML.
python manage.py doctor
```

By default, the command checks the configuration format, Django startup settings, authentication entry points, recovery policies, cache, outbound proxy, LDAP TLS, and local path permissions. Web-only realms need no external provider credentials. In a deployment with multiple directory realms, the command checks each realm in turn and prefixes its check IDs with `realms.<realm>.`. If email, SMS, or personal security methods are enabled, the command checks the corresponding fields and management database requirements. To confirm verification-code delivery or employee enrollment, test those flows after deployment. [Standalone recovery](recovery.md)

Startup configuration validation reports the first error it encounters. Independent proxy, path, and LDAP checks continue. Fix the reported error and rerun the command.

The AD channel binding check is `ldap.ad.ntlm_channel_binding`. For NTLM, the static report checks the client mode, LDAP library capabilities, and LDAPS certificate verification settings. If a prerequisite is missing, `auto` reports a `warning` and `required` reports an `error`. Explicitly disabling channel binding reports a `warning`. Configuring SIMPLE with `required` reports an `error`. [AD NTLM channel binding](directory.md#ad-ntlm-channel-binding)

When the management database is enabled, the SQLite check verifies the database file and parent directory permissions. The PostgreSQL check verifies the connection settings and any explicitly configured CA file. Static checks leave external services untouched and create no application logs, cache directories, or database tables. Verify the Redis and database connections during deployment and migration. [Docker Compose deployment](deployment.md)

On a controlled host that can read the proxy certificate, add `--tls-dir` to check the certificate and private key formats and verify that they match. The default filenames are `server.crt` and `server.key`. Override them with `CERT_FILE_NAME` and `KEY_FILE_NAME` in the command's environment. In Compose, the proxy mounts the HTTPS private key separately, so the application container needs no mount for it.

```bash
# Run on a deployment host that can read the reverse proxy's certificate and key to verify that they match.
python manage.py doctor --tls-dir ./run/nginx/certs
```

## Published configuration preflight

Before replacing the old service, run the checks with the target application version, candidate deployment YAML, actual environment variables, management database, and existing Django signing key. `managed_config_preflight` reads the management database and checks configuration fields, module dependencies, and credential targets referenced by the published version, historical versions, and drafts. It reads configuration state without contacting LDAP or messaging services. Run the following commands in the target application's runtime environment. If you are using a candidate YAML file, set `APP_CONFIG_FILE` to the path visible to the target process.

```bash
# Check the candidate deployment file and correct any error before continuing.
python manage.py doctor
# Verify that the target version can load the database's published configuration and record published_version.
python manage.py managed_config_preflight --json
```

The command exits with a failure if the currently published configuration is incompatible. Incompatibilities in historical versions and drafts appear as `warning` entries with the affected versions and fields. The published configuration check can still pass. For a rollback, choose a compatible historical version. Withdraw and recreate stale or incompatible drafts. The output omits configuration values and credentials. With managed configuration disabled, the report shows `skip` and version `0`. Version `0` also applies when managed configuration is enabled but no version has been published. On a first install, use `--allow-uninitialized` to check a database that has not yet been initialized, then run migrations. On an existing deployment, run the preflight directly.

Check again against the recorded version immediately before replacing the service. Replace `7` in the example with the `published_version` from the first check. If a new version was published before cutover, recheck the candidate application version and the recovery procedure.

```bash
# Confirm that the current published version still matches the version you checked.
python manage.py managed_config_preflight --expected-version 7
```

[Retire an extension module](managed-config.md#retire-extension-modules) · [Upgrade and rollback](upgrade.md)

## Read-only LDAPS probe

After the static checks pass, use `--online` from the application's network to verify the directory connection. In a deployment with multiple directory realms, each probe checks one configured realm and requires `--realm`. In a single-realm deployment, you can omit it.

```bash
# Run from the Compose deployment directory to probe the east realm's LDAPS connection from the application network.
docker compose run --rm --no-deps password-self-service python manage.py doctor --online --realm east --json
```

The command binds over LDAPS with the selected realm's service account and reads the base object at `ldap.base_dn`. It verifies the server certificate and hostname and issues a read-only query without requesting application attributes. The directory service may log the bind and query. If the initial network connection to the primary directory fails, the command can try a configured read-only replica. A successful probe against a replica returns a `warning`. Write operations still require the primary directory to be available.

The online probe shows whether the application can connect to the primary directory and bind with the service account using the configured client mode. Ask your directory administrator to verify whether the domain controller enforces CBT. At service startup, review the service account permission check. When first going live, use a dedicated employee account to verify the search scope and the directory sign-in flow or external callback. Check the directory audit log to confirm that password changes and unlocks affect the intended account. [Directory configuration](directory.md) · [Microsoft LDAP channel binding documentation](https://learn.microsoft.com/en-us/windows-server/identity/ad-ds/ldap-channel-binding)

## Read the report

Add `--json` so automation can read the report from standard output. The report's `mode` is `offline` or `online`, and `ok` indicates whether the checks passed. Each entry in `checks` contains `id`, `status`, and `message`. The report identifies problems by configuration key and omits credentials, raw configuration, and remote error details.

| Exit code | Meaning |
| --- | --- |
| `0` | Passed. The report can include `warning` or `skip` entries. |
| `1` | The report contains an `error`. Fix the issue and try again. |
| `2` | Invalid command-line arguments. |
