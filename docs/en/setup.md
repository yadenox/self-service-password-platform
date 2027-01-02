# First-time setup wizard

[简体中文](../setup.md) · **English** · [Documentation](README.md)

For a first deployment, use the browser wizard to enter the site, LDAP directory, and authentication settings. Once the preflight checks pass, create the first local system administrator. Download `config.yaml` from the wizard for the application to use. Configure additional directory realms and advanced recovery configurations in the deployment YAML. If the deployment already has a management database, use the YAML deployment and migration procedure. [Multiple directory realms](realms.md) · [Standalone account recovery](recovery.md)

| Deployment | How to start |
| --- | --- |
| Linux package | Start the one-time wizard with the installer command. Download the configuration and keep the management database initialized by the wizard. [Linux package](linux-install.md) |
| Docker Compose | Start the one-time wizard from the Compose project. After downloading the configuration, start the application from the same project. [Compose deployment](deployment.md) |

## Before you start

- Prepare the HTTPS address employees will use and the certificate for the public endpoint. Obtain the primary directory's LDAPS address, trust chain, and a dedicated directory service account. Delegate the required permissions within the employee search scope. [Directory connection and permissions](directory.md)
- Give the wizard and the application the same deployment variables. The minimum set is `DJANGO_SECRET_KEY`, `LDAP_LOGIN_USER`, and `LDAP_LOGIN_PASSWORD`. If you use a private CA, mount the trusted certificate and set `LDAP_CA_CERTS_FILE` to the path visible to the process. For external authentication, prepare the workplace application or OIDC client credentials as well. [Authentication integration](platform-integration.md) · [OIDC](oidc.md)
- Initial setup requires a dedicated, empty management database. The wizard and the application must use the same persistent database. For SQLite, keep the same volume and file path. For PostgreSQL, use the same database and connection settings. For an existing deployment, use the standard migration and management console commands. [Management console](console.md)
- The wizard generates a single-process in-memory cache configuration by default. If you run multiple workers or replicas, set `REDIS_URL` to a shared Redis instance before running the preflight checks.

For [Microsoft Entra ID](oidc.md#microsoft-entra-id) or [Slack](workplace-signin.md#set-up-slack), follow the provider guide to configure the application and directory binding. For the [Teams personal tab](teams-app.md), verify Entra sign-in in a browser first.

Add the variables for each feature to your restricted deployment environment file or Secret before enabling it in the wizard. Supply external authentication credentials through the same environment.

| Feature | Deployment variables |
| --- | --- |
| OIDC | `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_ALLOWED_EMAIL_DOMAINS`. Enter complete email domains separated by commas. For a private CA, set `OIDC_CA_CERTS_FILE`. |
| WeCom | `WEWORK_CORP_ID`, `WEWORK_AGENT_ID`, `WEWORK_AGENT_SECRET` |
| DingTalk | `DING_CORP_ID`, `DING_AGENT_ID`, `DING_APP_KEY`, `DING_APP_SECRET` |
| Feishu | `FEISHU_APP_ID`, `FEISHU_APP_SECRET` |
| Email recovery | `SSPP_RECOVERY_EMAIL_ATTRIBUTE`, `SMTP_HOST`, `SMTP_FROM_EMAIL`, and any required `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_USE_TLS`, and `SMTP_USE_SSL` settings. |
| SMS recovery | `SSPP_RECOVERY_SMS_ATTRIBUTE`, `SSPP_SMS_PROVIDER`, and the `SSPP_SMS_<provider>_<field>` variables, named for the provider and field. For [Twilio](recovery.md#send-sms-verification-codes-with-twilio), `sms.twilio.account_sid` uses `SSPP_SMS_TWILIO_ACCOUNT_SID`. [SMS provider fields](providers.md#sms-providers) |
| TOTP recovery | `SSPP_TOTP_FERNET_KEY`, with a dedicated Fernet key. |

For Huawei Cloud, set `SSPP_SMS_PROVIDER` to `huawei` and provide `SSPP_SMS_HUAWEI_APP_KEY`, `SSPP_SMS_HUAWEI_APP_SECRET`, `SSPP_SMS_HUAWEI_SENDER`, and `SSPP_SMS_HUAWEI_TEMPLATE_ID`. To specify the SMS application's HTTPS endpoint, set `SSPP_SMS_HUAWEI_API_URL`. The application appends the send path. If the variable is omitted, the address in the configuration template applies. If the SMS application requires a signature, set `SSPP_SMS_HUAWEI_SIGNATURE`. [SMS providers](providers.md#sms-providers)

### Deployment variables for custom authentication plugins

Install the same authentication plugin for the application and the wizard, then give both the same deployment variables. The wizard uses environment names already declared by the plugin. For schema fields without a declared name, use `SSPP_AUTH_<PLUGIN_ID>_<RELATIVE_FIELD_PATH>` in uppercase, replacing dots and hyphens with underscores. For example, `oauth_providers.example.client_secret` uses `SSPP_AUTH_EXAMPLE_CLIENT_SECRET`. The wizard writes text and secrets as environment variable references. It writes public integers, booleans, and comma-separated string lists as typed YAML values. Enter any required complex settings directly in the deployment YAML. [Authentication plugin specification](plugins.md#adapters-and-configuration)

### Parameter types for custom SMS providers

When SMS recovery is selected, the wizard reads parameters according to the provider's declarations. Suppose the module ID is `example`, the public field `options.timeout` is declared as an integer, `retry` as a boolean, and `token` as a credential.

| Environment variable | Example input | Exported YAML value |
| --- | --- | --- |
| `SSPP_SMS_EXAMPLE_OPTIONS_TIMEOUT` | `10` | Integer `10` |
| `SSPP_SMS_EXAMPLE_RETRY` | `false` | Boolean `false` |
| `SSPP_SMS_EXAMPLE_TOKEN` | Supplied by the deployment environment | `${SSPP_SMS_EXAMPLE_TOKEN}` |

Boolean fields accept `true`, `false`, `1`, or `0`. The wizard writes public integers and booleans into the generated file. If you change these variables, regenerate the YAML and run the preflight checks again. The wizard identifies any variables that need to be corrected. Maintain complex lists and mappings in YAML.

## Choose the OpenLDAP account disablement policy

After selecting OpenLDAP, use the **OpenLDAP account disablement** field (OpenLDAP 禁用状态) to select the rule your directory uses to identify disabled employee accounts. Ask your directory administrator which schema is active and how employee account status is maintained.

| Option | When to use it |
| --- | --- |
| Account expiration (`shadowExpire`) | Employee accounts use `shadowExpire` to indicate expiration. The application marks an account as expired when its positive date value reaches the expiration date. |
| Account disabled (`nsAccountLock`) | The directory defines `nsAccountLock` and uses it to mark disabled accounts. The application matches `true` or `1`. Some OpenLDAP deployments lack this attribute. |
| Custom disablement attribute | The directory uses another attribute to mark disabled accounts. Enter the schema attribute name and the actual values that indicate disablement, separated by commas. Any match marks the account as disabled. Matching is case-insensitive. |

The wizard uses the template's ppolicy settings and checks `pwdAccountLockedTime` to determine whether an account can be unlocked. The directory schema must provide the lockout, disablement, and password policy attributes used by the configuration. If the directory has no ppolicy or uses another lockout mechanism, deploy with YAML and set `ppolicy`, `account_status.lock_detection`, and `account_status.disable_detection` to match the directory. [OpenLDAP configuration](directory.md#openldap)

## Configure and install

1. Start the one-time wizard for your deployment. Running `python -m apps.setup` directly listens on `127.0.0.1:8765` by default. With a container deployment, open the wizard via the host's loopback address. Keep the port out of the public reverse proxy and any externally accessible service.
2. Read the setup token from `/tmp/sspp-setup.token` in the environment where the wizard runs. Open `http://127.0.0.1:8765/` and submit the token in the form. The wizard removes the token from the file after one use. The setup session expires no later than 30 minutes after the token was issued. Keep the token out of URLs, command-line arguments, and support tickets.
3. Enter the HTTPS address employees will use, the directory settings, the sign-in and recovery methods, and the first administrator's local username. To restrict employee access, enter the allowed OUs, excluded OUs, or allowed groups, with one full DN per line. Keep at least one sign-in method. You can select multiple verification methods for each of password reset and account unlock. An employee must complete every method selected for the operation. Select **Run preflight** (运行预检) and review the results. [Restrict employees by OU and group](directory.md#restrict-access-by-employee-ou-and-group)
4. After the preflight checks pass, select **Back up config.yaml** (备份 config.yaml) to save the configuration. Enter a password for the first administrator and finish initialization. The wizard migrates the management database and creates a local account with the `system` role. The success page displays a one-time administrator activation code. Store it securely. The downloaded file contains only the deployment configuration.
5. Follow the deployment guide to put the file where the application reads its configuration. Keep the same management database and deployment variables. The generated configuration references passwords and keys through environment variables. Start the application, check the health endpoint, and sign in to the management console to enroll an authenticator within 30 minutes of code issuance. [Activate and recover administrator access](console.md#activate-and-recover-administrator-sign-in)

### What the wizard checks

The wizard validates the application configuration first. It then uses LDAPS to verify the primary directory's server certificate and hostname, bind with the service account, check that the employee search base is readable, and verify the service account's group membership permissions. For OpenLDAP, it reads the schema to confirm that it defines the required attributes for employee lookups, account status, groups, and recovery. The service account needs permission to read the schema. The wizard skips employees' personal attribute values. If it reports a missing attribute, check the directory's definitions and the rules selected in the wizard.

The preflight checks only read from the directory. They neither verify that all employee entries have these attributes nor attempt to write passwords or lockout state. Test any enabled external identity providers and verification-code delivery after deployment.

## After installation

Confirm that the one-time setup process and its port forwarding have stopped. Then use the production HTTPS endpoint for acceptance testing. With an approved directory account, check sign-in, password changes with the current password, and any enabled recovery or unlock flows. [Deployment security](../../SECURITY.en.md)

The wizard generates `config.yaml` with the management console enabled, `control.file_config: true`, and `control.managed_config: false`. After verifying their console sign-in, system administrators can view supported fields in Configuration Center. For standard Compose or native systemd deployments, set up the host file agent and set `SSPP_FILE_CONFIG=1` in the deployment environment to allow saving and applying changes. With the Linux installation package, follow the installation guide to check the agent status. The field view is read-only when write access is disabled or the agent is unavailable. [Native file mode and the host agent](file-config.md) · [Linux installation package](linux-install.md)

If you install manually from the [application configuration example](../../conf/config.en.yaml.example), enable `control.enabled`, configure and migrate the management database, then create a system administrator to use the console. The example already sets `control.file_config: true`. Keep `config.schema.json` beside the example so the VS Code YAML extension can load the schema referenced on its first line. [Management console](console.md)

If the token expires and the management database is still empty, restart the one-time wizard. If the final submission timed out or the download did not arrive, check whether the management database and administrator account were initialized. A database with existing tables prevents the wizard from repeating initialization. Keep that database and use the backed-up configuration with the standard deployment and migration procedure. If the activation code is lost or expires, use the restricted maintenance command to issue a new one for an administrator who has yet to enroll an authenticator. [Create and authorize administrators](console.md#create-an-administrator-and-grant-roles)
