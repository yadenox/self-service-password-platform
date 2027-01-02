# Multiple directory realms and authentication entry points

[简体中文](../realms.md) · **English** · [Documentation](README.md)

Each directory realm has its own LDAP connection and employee search scope. Configure directory sign-in, external authentication, and recovery policies for each realm. A single-directory deployment can use the top-level `ldap` settings and has the realm name `default`. To connect multiple directories, add `realms` at the top level. A new session that has yet to select a directory uses the first realm in the list.

## Configure directory realms

A realm name starts with a lowercase letter or a digit. It can contain lowercase letters, digits, underscores, and hyphens, up to 63 characters. The name appears in realm-specific entry points, callbacks, and audit records. Employee pages display `label` when set and fall back to the realm name otherwise.

This example enables directory sign-in for the east realm and OIDC for the west realm. Site-wide `app`, `oauth.home_url`, cache, and password policy settings stay at the top level.

```yaml
auth:
  providers: []

realms:
  east:
    label: East
    providers: []
    directory_login: true
    ldap:
      type: ad
      host: east-ad.example.com
      domain: EAST
      login_user: svc_password
      login_password: '${EAST_LDAP_PASSWORD}'
      base_dn: 'OU=Employees,DC=east,DC=example,DC=com'
  west:
    label: West
    providers: [oidc]
    ldap:
      type: openldap
      host: west-ldap.example.com
      login_user: 'uid=svc-password,ou=Services,dc=west,dc=example,dc=com'
      login_password: '${WEST_LDAP_PASSWORD}'
      base_dn: 'ou=People,dc=west,dc=example,dc=com'
    oauth_providers:
      oidc:
        issuer: 'https://id.west.example.com/organization'
        client_id: 'password-service'
        client_secret: '${WEST_OIDC_CLIENT_SECRET}'
        allowed_email_domains: ['west.example.com']
```

Give each realm a complete `ldap` configuration. For a realm with external entry points, also set its `oauth_providers`. The realm's `providers` takes precedence over the top-level `auth.providers`. Use an empty list to disable external entry points for that realm. The legacy top-level `auth.provider` still supports a single external entry point. For a site-wide web-only default, set `auth.providers: []` and leave `auth.provider` blank or remove it. If the top-level preferred provider is unavailable in a realm, the application uses the first entry in that realm's list.

Set `realms.<realm>.ldap.scope` to specify a realm's allowed employee OUs, excluded subtrees, and groups whose direct members are allowed. If this setting is omitted, the realm uses its `ldap.base_dn`. [Restrict employees by OU and group](directory.md#restrict-access-by-employee-ou-and-group)

`realms.<realm>.directory_login` can override `auth.directory_login`. If neither is set, realms with external entry points disable directory sign-in by default, while web-only realms enable it. Configure a realm's `recovery` to override the top-level recovery policy and its `branding` to override its appearance. [Standalone account recovery](recovery.md) · [Branding settings](branding.md)

If you configure a realm-specific `realms.<realm>.oauth.user_identifier_mapping`, the application uses that realm's mapping in full. If omitted, the application uses the top-level mapping. Configure directory certificates, read-only replicas, and service account permissions per realm as well. [Directory permissions](directory.md) · [OIDC integration](oidc.md)

## Register and share entry points

Suppose the west organization uses OIDC exclusively and the east organization uses workplace usernames and passwords. At `/login?realm=west`, employees see west single sign-on and a password sign-in link labeled with the east organization's name. Selecting the east link opens `/login?method=directory&realm=east`, with the organization displayed above the password field. If several organizations allow password sign-in, verify or switch the organization before entering a password. Opening `/login?method=directory&realm=west` directly never selects the east directory automatically.

`oauth.home_url` and `oauth.redirect_url_prefix` are site-wide. The callback includes `entry=<realm>.<provider>` when there are multiple realms, when a realm has multiple external entry points, or when the provider requires an identifier. For example, register `https://pwd.example.com/resetPassword?entry=west.oidc` for OIDC in the west realm. Use that callback path for registration with the provider. Authorization started automatically from the home page leads to the service center when complete. Page menus can use `next` to direct employees to another enabled operation.

Changing the number of directory realms or external entry points can also change the callbacks for existing entry points. For example, if you add a second workplace entry point to a realm, the existing callback also needs `entry`. When editing YAML, review affected URLs using the target realms and entry point counts. In legacy database-managed mode, Configuration Center lists the changes under **Authorization callback changes** (授权回调变更). Register the URLs as required by the platform. Once the registrations take effect, use the employee entry points to verify the callbacks and account mapping. [Workplace platform integration](platform-integration.md)

Employees can use `/login` to select a realm that allows directory sign-in. Share an external authentication entry point such as `/auth/oidc?realm=west&next=serviceCenter` or use the generic `/auth?realm=west&provider=oidc&next=serviceCenter` entry point. Trusted custom authentication adapters use the generic entry point and include the realm and provider in the callback's `entry`. [Provider extensions](providers.md)

Pages show the operations available under the current realm's directory capabilities, recovery policy, and authorization. If employees browse another realm's entry point or try an authentication method or operation the realm has disabled, they can return to the original realm and continue using their existing sign-in. After successfully starting authentication for another realm, employees must finish verification in the same browser session. Callbacks, password resets, and unlocks use the realm bound to the current authorization. When changing a password directly or starting standalone recovery, verify the directory selected on the form. In a realm that offers only web verification and allows unlocks, starting an unlock opens the recovery flow for the same directory realm. [Account unlock capabilities](directory.md#account-unlock-support) · [Approvals](approvals.md)

## Verify the deployment

At production startup, the service checks the LDAP service account permissions for every realm. If a strict check fails in any realm, startup stops. Run `python manage.py doctor` to check the YAML. If the deployment retains legacy database overrides, also check the published version. An online check probes one directory realm at a time. For example, run `python manage.py doctor --online --realm east` from the application's runtime environment to verify the `east` realm's connection, bind, and search base. Then test the actual entry points with approved test accounts. If two directories have accounts with the same name, verify the selected realm, returned employee identity, and directory object in the audit records in both a new browser session and an existing signed-in session. [Deployment preflight checks](doctor.md)

For multiple application processes or instances, use shared Redis. If the management console, TOTP, or approvals are enabled, also set `control.database` and run `python manage.py migrate`. Use SQLite as the management database for a single application instance and PostgreSQL for multiple instances. [Deployment and storage](deployment.md)
