# Workplace sign-in

[简体中文](../workplace-signin.md) · **English** · [Documentation](README.md)

Employees can sign in with Slack or LINE WORKS. The application verifies the identity issued by the provider and looks up the employee's preconfigured directory binding. Sign-in requests only `openid`. Approval messages use their own app credentials and settings. [Workplace approval messages](workplace-approvals.md)

## Prepare directory bindings

Create a dedicated LDAP attribute for each provider you plan to use, such as `ssppSlackIdentity` and `ssppLineWorksIdentity`. Have directory administrators populate the bindings using the provider's identity records. The directory service account needs read access. Restrict writes to the administrators who maintain the bindings. Each binding must identify a single directory object across the realm's search base, including objects outside the employee sign-in scope. Store one value per account and preserve its case. The application requires an exact match and applies the existing OU, group, and account status checks. [Directory permissions](directory.md)

Set `oauth.home_url` to the HTTPS origin employees use and include any non-default port. Register the full callback URL with the provider. Every callback includes `entry`, even in a single-realm deployment. These examples use the default callback path.

| Sign-in method | Employee entry point | Callback URL |
| --- | --- | --- |
| Slack | `https://pwd.example.com/auth?provider=slack&next=serviceCenter` | `https://pwd.example.com/resetPassword?entry=default.slack` |
| LINE WORKS | `https://pwd.example.com/auth?provider=lineworks&next=serviceCenter` | `https://pwd.example.com/resetPassword?entry=default.lineworks` |

With multiple directory realms, include `realm` in the employee entry point, for example `/auth?provider=slack&realm=east&next=serviceCenter`. Use `entry=east.slack` in its callback. If your deployment uses `/unlockAccount`, register that path in the callback. Check for changes to the callbacks of existing providers before enabling a new one. [Register trusted domains and callbacks](platform-integration.md#register-trusted-domains-and-callbacks)

## Set up Slack

Create a Slack sign-in app for the target workspace. Under **OAuth & Permissions**, add the full redirect URL, grant the user scope `openid`, and enable PKCE. Get the Client ID and Client Secret from **Basic Information** and confirm the workspace ID. For an app created from a manifest, set `oauth_config.pkce_enabled: true`. [Sign in with Slack](https://docs.slack.dev/authentication/sign-in-with-slack/) · [Enable Slack PKCE](https://docs.slack.dev/authentication/using-pkce/)

For each authorized employee, store `slack:<workspace ID>:<signed sub>` in the directory binding attribute, for example `slack:T0123ABCD:U0123ABCD`. Verify the member's identity in the target workspace and use the `sub` in the Slack sign-in ID token. The application checks the RS256 signature, issuer, client, token lifetime, session nonce, and the signed `https://slack.com/team_id` claim. It exchanges the authorization code using S256 PKCE. [Slack ID tokens and workspace claims](https://docs.slack.dev/reference/methods/openid.connect.token/) · [Slack workspace and member identifiers](https://docs.slack.dev/enterprise/)

```yaml
auth:
  providers: [slack]

oauth:
  home_url: 'https://pwd.example.com'

oauth_providers:
  slack:
    workspace_id: '${SLACK_SIGNIN_WORKSPACE_ID}'
    client_id: '${SLACK_SIGNIN_CLIENT_ID}'
    client_secret: '${SLACK_SIGNIN_CLIENT_SECRET}'
    directory_attribute: '${SLACK_SIGNIN_DIRECTORY_ATTRIBUTE}'
```

## Set up LINE WORKS

Create a confidential app for web user authentication in the target tenant's LINE WORKS Developer Console. Set the redirect URL and the OAuth scope `openid`. Get the Client ID and Client Secret, and confirm the Tenant ID with your LINE WORKS administrator. The Tenant ID selects the discovery document and signing keys. Use a dedicated application in one tenant and limit access to authorized members. [LINE WORKS user authentication](https://developers.worksmobile.com/en/docs/auth-oauth) · [LINE WORKS tenants and domains](https://developers.worksmobile.com/en/docs/appendix)

Store `lineworks:<tenant ID>:<signed sub>` in the binding attribute, for example `lineworks:1234567:9012345678`. The `sub` in the signed ID token is the LINE WORKS member identifier. The documented web authorization endpoint omits PKCE parameters. This adapter uses the confidential authorization-code flow. It accepts the ID token from the token endpoint and requires the transaction nonce saved in the browser session that started sign-in. It verifies the RS256 signature against the configured tenant's keys and checks the issuer, client, and token lifetime. The directory binding combines the configured tenant and signed subject. [LINE WORKS ID tokens](https://developers.worksmobile.com/en/docs/auth-oidc) · [Nonce verification for confidential OIDC clients](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.5.3.2)

```yaml
auth:
  providers: [lineworks]

oauth:
  home_url: 'https://pwd.example.com'

oauth_providers:
  lineworks:
    tenant_id: '${LINEWORKS_SIGNIN_TENANT_ID}'
    client_id: '${LINEWORKS_SIGNIN_CLIENT_ID}'
    client_secret: '${LINEWORKS_SIGNIN_CLIENT_SECRET}'
    directory_attribute: '${LINEWORKS_SIGNIN_DIRECTORY_ATTRIBUTE}'
```

## Enable and verify sign-in

1. Set the environment variables in the example. Use the attribute name prepared by your directory administrator. If other sign-in methods are already enabled, append `slack` or `lineworks` to the list. For multiple directory realms, enable the provider in the target realm's `providers` and put its app configuration under that realm's `oauth_providers`.
2. In native file mode, edit `config.yaml`. In legacy database-managed mode, add the provider's section in Configuration Center. Enter the app identifiers, binding attribute, and secret in the same draft. Check the callback URL, then publish and restart. The first-time setup wizard reads the example variables from the deployment environment. [Native file mode](file-config.md) · [Configuration Center](managed-config.md) · [First-time setup wizard](setup.md)
3. Before production use, register the actual callback in a test workspace or tenant. Start sign-in as an approved test employee and complete the callback in the same browser session. Check that the service center displays the account from the directory binding. Verify that sign-in fails with missing or duplicate bindings and from an unauthorized workspace or tenant. The flows have passed offline tests. Complete these checks in a live Slack workspace or LINE WORKS tenant before rollout.
