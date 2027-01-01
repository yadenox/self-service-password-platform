# Set up OpenID Connect

[简体中文](../oidc.md) · **English** · [Documentation](README.md)

The general OpenID Connect settings on this page apply to the `oidc` provider. In a web-only deployment, the application can verify directory credentials and provide independent recovery when configured. For single sign-on, create a confidential web app in your identity provider and enable the authorization code flow, PKCE `S256`, and `RS256` signatures. The general `oidc` provider requests `openid email`. Limit app access to employees who can use password self-service, and revoke access when an employee leaves or is disabled. The dedicated `entra` provider is also available for Microsoft Entra ID. [Employee access](employee.md) · [Independent recovery](recovery.md) · [Microsoft Entra ID](#microsoft-entra-id)

## Register the callback

The callback URL combines `oauth.home_url`, `oauth.redirect_url_prefix`, and the fixed `entry` parameter. Register the full URL with the identity provider. For a single directory realm, use `default`. For multiple directory realms, use the configuration key for the realm. If you use the default callback path, follow these examples.

| Entry point | Callback URL |
| --- | --- |
| Single directory realm | `https://pwd.example.com/resetPassword?entry=default.oidc` |
| Directory realm named `employees` | `https://pwd.example.com/resetPassword?entry=employees.oidc` |

Employees choose enterprise single sign-on in the portal. To share a direct sign-in link for a specific realm, use an address such as `/auth/oidc?realm=employees&next=serviceCenter`. After successful authentication, the application issues short-lived local authorization for the directory realm saved in the session when the request began. [Multiple Directory Realms](realms.md)

## Allow directory administrators to use single sign-on

By default, OIDC is available only for employee sign-in. To let directory administrators use single sign-on for the management console, verify the issuer, client, email domains, and tenant restrictions for your organization, then grant management roles to the directory users or groups. Set `oauth_providers.oidc.console_login` to `true` in the relevant realm. In native file mode, edit and apply the YAML directly. With managed configuration, enable **Allow directory administrators to authenticate with OIDC** (允许通过 OIDC 验证目录管理员身份) in the organization's OIDC settings, save the draft, publish, and restart. [Native file mode](file-config.md) · [Managed configuration](managed-config.md)

Start a new single sign-on attempt after enabling the setting. The verified email address must match the directory account and the directory role must still be active. Users must also complete separate multifactor authentication for the management console. Recheck management console access after switching the OIDC app, revoking a role, or disabling this setting. Keep a working local administrator account for emergency access.

## Configure the application

The example uses a single directory realm. For multiple directory realms, put the `oidc` section under the corresponding `realms.<realm>.oauth_providers` and enable `oidc` in the realm's `providers`.

```yaml
auth:
  providers: ['oidc']
  directory_login: true  # Also allow sign-in with company credentials. Set to false for SSO-only sign-in.

oauth:
  home_url: 'https://pwd.example.com'

oauth_providers:
  oidc:
    issuer: 'https://id.example.com/realms/employees'
    client_id: 'password-self-service'
    client_secret: '${OIDC_CLIENT_SECRET}'
    allowed_email_domains: ['example.com']
```

`issuer` must match the value published in the discovery document. The application reads the authorization endpoint, token endpoint, and JWKS URL from the issuer's `/.well-known/openid-configuration`. It authenticates the client with `client_secret_basic` by default. If the provider requires the client credentials in the token request body, set `token_endpoint_auth_method` to `client_secret_post`. To restrict the ID token by a tenant claim, set both `tenant_claim` and `tenant_value`. The claim value must match exactly. [OIDC Discovery Specification](https://openid.net/specs/openid-connect-discovery-1_0.html)

## Configure your identity provider

These settings follow the current application implementation and provider documentation. Verify sign-in in your own tenant or directory realm with an authorized employee account before rollout.

### Microsoft Entra ID

Use the dedicated `entra` provider for employee sign-in in a single Microsoft Entra tenant in the public cloud. The application requests `openid profile` from the tenant's v2.0 endpoint and uses `tid` and `oid` from the verified ID token to look up the employee in the directory. This sign-in grants employee access only. AD or OpenLDAP performs account operations under the directory realm's policies, so the Entra app requires only the sign-in scopes. [Entra ID token claims](https://learn.microsoft.com/en-us/entra/identity-platform/id-token-claims-reference) · [Claim validation](https://learn.microsoft.com/en-us/entra/identity-platform/claims-validation)

1. Register a web app for accounts in your organization only and create a client secret. In the enterprise application, turn on **Assignment required** and assign the users or groups allowed to use password self-service. [Application assignments](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/assign-user-or-group-access-portal)
2. Register the full HTTPS callback URL, including `entry`. With the default callback path, use `https://pwd.example.com/resetPassword?entry=default.entra` for a single directory realm or `https://pwd.example.com/resetPassword?entry=employees.entra` for a realm named `employees`. [Callback restrictions](https://learn.microsoft.com/en-us/entra/identity-platform/reply-url#query-parameter-support-in-redirect-uris)
3. Have a directory administrator populate a dedicated attribute, such as `entraAccountKey`, with one lowercase `tenant-guid:object-guid` value per employee. For example, `11111111-1111-1111-1111-111111111111:22222222-2222-2222-2222-222222222222`. The value must be unique under `ldap.base_dn` in the realm's primary directory. Grant the application service account read access and reserve write access for directory administrators or a controlled sync service. Use a separate attribute for Teams notifications, which store a single object ID. [Teams recipient attribute](global-channels.md#microsoft-teams)

The example configures one directory realm. For multiple realms, place `entra` under `realms.<realm>.oauth_providers` and add `entra` to the realm's `providers` list.

```yaml
auth:
  providers: ['entra']
  directory_login: true

oauth:
  home_url: 'https://pwd.example.com'

oauth_providers:
  entra:
    tenant_id: '11111111-1111-1111-1111-111111111111'
    client_id: '33333333-3333-3333-3333-333333333333'
    client_secret: '${ENTRA_CLIENT_SECRET}'
    directory_attribute: 'entraAccountKey'
```

Before rollout, run the deployment preflight, check the actual callback in **Application Integrations**, and start a test from `/auth?provider=entra&next=serviceCenter`. For multiple realms, include the realm in the entry URL, for example `realm=employees`. Verify that an assigned test employee sees the expected directory account. Check that unassigned users, users from other tenants, and users with missing or duplicate mappings are denied. The management console continues to use its separate authentication. Keep secrets and tokens in your controlled environment throughout verification. [Deployment preflight](doctor.md) · [Application Integrations](platform-integration.md#review-application-integrations-in-the-management-console)

The general `oidc` provider continues to require `email` and boolean `email_verified: true` for directory matching. If you connect Entra through a trusted OIDC broker, the broker must verify the user and tenant, independently confirm the company email address, and issue those claims. The direct `entra` provider matches directory identities using the signed `tid` and `oid` claims exclusively. [Entra optional claims](https://learn.microsoft.com/en-us/entra/identity-platform/optional-claims-reference)

### Google Workspace

Create a web application OAuth client in a Google Cloud project owned by your organization, set its audience to **Internal**, and register the full callback URL. Use `https://accounts.google.com` as `issuer`. Set `tenant_claim` to `hd` and set `tenant_value` to the Workspace hosted domain returned in the ID token. Set `allowed_email_domains` separately to the full email domains you allow for directory matching. Sign-in requires the hosted domain, a verified email address, and a matching directory account. [Create a web OAuth client](https://developers.google.com/identity/openid-connect/openid-connect) · [Google OIDC reference](https://developers.google.com/identity/openid-connect/reference) · [Manage app audience](https://support.google.com/cloud/answer/15549945?hl=en)

### Okta

Create an OIDC web app for the authorization code flow, register the full callback URL, and assign the app to authorized employees. An org authorization server typically uses `https://<your-okta-domain>` as `issuer`. For a custom authorization server, use the issuer from discovery, such as `https://<your-okta-domain>/oauth2/<authorization-server-id>`. Match the token endpoint authentication method to the client configuration, for example `client_secret_basic`. Check the primary email using the actual authorization code flow. If the application uses UserInfo, the response must contain `email` and boolean `email_verified: true`, with `sub` matching the ID token. [Okta authorization code flow](https://developer.okta.com/docs/guides/implement-grant-type/authcode/main/) · [Authorization servers](https://developer.okta.com/docs/concepts/auth-servers/) · [OIDC claims](https://developer.okta.com/docs/api/openapi/okta-oauth/guides/overview)

### Keycloak

Use the public realm issuer, for example `https://id.example.com/realms/employees`. Create an OIDC client, enable **Client authentication** and **Standard Flow**, set PKCE to `S256`, register the full callback URL, and verify that ID tokens are signed with `RS256`. With **Client ID and Secret**, choose Basic or POST to match the client configuration. Check the email mappers in the `email` client scope. To have Keycloak verify email addresses, configure email delivery and enable the realm's **Verify Email** setting. If discovery advertises callback `iss` support, the browser callback must include `iss` and its value must match the public `issuer`. [Keycloak OIDC endpoints](https://www.keycloak.org/securing-apps/oidc-layers) · [Client and email settings](https://www.keycloak.org/docs/latest/server_admin/) · [Callback issuer parameter](https://www.keycloak.org/docs/26.3.5/upgrading/)

### Use a separately deployed Dex instance

You can use Dex as the OIDC provider for this application. Install Dex separately and configure its `issuer`, identity connectors, and storage. The Docker Compose deployment guide covers this application and its reverse proxy. Use Dex's own configuration and release process for Dex. [Dex Configuration](https://dexidp.io/docs/configuration/)

In Dex's `staticClients`, register this application's client ID, secret, and full callback URL. Set the application's `issuer` to the Dex issuer and use the registered values for `client_id` and `client_secret`. If Dex connects to LDAP, configure a TLS connection with certificate verification and map the company email address. Confirm that the verified email returned by Dex matches the directory account. [Dex Client Configuration](https://dexidp.io/docs/guides/using-dex/#configuring-your-app) · [Dex LDAP Connector](https://dexidp.io/docs/connectors/ldap/)

## Use a private CA or connect directly to the backend

If your identity provider uses a private CA, mount the PEM CA file in the application container and set `ca_certs_file` in the corresponding `oidc` section. The path can be absolute or relative to the application root. The application uses the CA for discovery, token, JWKS, and UserInfo requests. At startup it checks that the file can be loaded as a CA certificate. If the setting is omitted, the default trust configuration applies.

If the application container cannot reach the issuer at its public address, set `backchannel_origin` to an address such as `https://sspp-proxy:8443`. This setting accepts an HTTPS origin with a hostname and optional port. When set, the token, JWKS, and UserInfo endpoints in the discovery document must share the origin of the public `issuer`. The application connects directly to the backend origin while preserving the path, query string, and public HTTP `Host`. TLS verification uses the backend hostname, which the server certificate's SAN must cover. The browser authorization URL, callback URL, and ID token issuer continue to use the public values.

## Verify sign-in and identity

1. Check discovery from the application runtime environment. The configured `issuer`, discovery `issuer`, and ID token `iss` must match. Check that the metadata supports `code`, `RS256`, and the configured token endpoint authentication method. If the metadata lists PKCE methods, it must include `S256`. The application always uses `S256` and requests the browser authorization response in query mode.
2. Copy the actual callback URL from **Application Integrations** and register it with the provider. Start a fresh sign-in from the employee portal. If authorization or token exchange fails, check the complete callback URL, client, authentication method, CA trust, and server certificate. For direct backend connections, also check the endpoint origins in discovery and the hostname on the backend certificate. If public endpoints use separate origins, as can occur with Google or Entra, leave `backchannel_origin` unset. [Application Integrations](platform-integration.md)
3. Inspect claims in a controlled environment. Keep tokens and secrets out of logs, support tickets, and online decoders. The application verifies the ID token signature, issuer, timestamps, and `nonce`. The audience `aud` must contain only the configured client ID, and `azp`, if present, must also match it. The email domain must match an entry in `allowed_email_domains` in full. If `email` or `email_verified` is missing, the application can use a bearer access token to query the discovered UserInfo endpoint. The `sub` must match the ID token, and any email claims already present in the token must agree. The final `email_verified` must be the JSON boolean `true`. [OIDC Core Authorization Code Flow](https://openid.net/specs/openid-connect-core-1_0.html#CodeFlowAuth)
4. Sign in with an authorized account and confirm the employee portal shows the expected directory identity. The application uses the email prefix to find a unique directory account within the allowed scope, then compares the full `mail` on the same object without regard to case. For example, `alice.smith@example.com` requires the directory username `alice.smith`. A directory user named `asmith` will fail to match even if the mailbox is the same. Check the employee search scope and `mail`, and verify that an unassigned account is unable to sign in. [Directory Permissions](directory.md)
