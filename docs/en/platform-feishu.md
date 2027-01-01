# Set up Feishu

[简体中文](../platform-feishu.md) · **English** · [Documentation](README.md)

Set `oauth.home_url` to the HTTPS origin employees use. This guide uses `https://pwd.example.com` and the default callback path `/resetPassword`. Replace the example hostname and port with your own. Check the full URLs under **Application Integrations** (应用集成) in the management console. [Entry Points and Callbacks](platform-integration.md#configure-entry-points-and-callbacks)

## Configure the enterprise app

Create a custom enterprise app in the Feishu developer console. Find the App ID and App Secret under **Credentials & Basic Info** (凭证与基础信息). Add a web app and configure the following settings. [Feishu Developer Console](https://open.feishu.cn/app)

| Setting in Feishu | Requirement |
| --- | --- |
| Web app home page | Set the desktop and mobile home pages to `https://pwd.example.com/auth/feishu?next=serviceCenter`. For multiple directory realms, specify the realm with `?realm=east&next=serviceCenter`. |
| Security Settings → Redirect URLs | Required. Register the full URL the application uses to start OAuth, including the actual port and the fixed `entry` parameter when present. |
| H5 trusted domain | Leave this blank if you only use the standard web redirect. If you need to register it, enter the site origin `https://pwd.example.com` without a path or query string. |
| IP allowlist | If the organization enables an allowlist, register the actual egress IP that the application server uses to call the Feishu API. If requests pass through NAT or an HTTP proxy, use the IP that Feishu sees. |
| App availability and address book permission scopes | Include the employees who will use this service in both scopes. App availability controls who can open the app. Address book permissions control whose information the server can read. |

Web sign-in uses a standard OAuth redirect and needs no H5 JSAPI, event subscriptions, or bot. After changing app features, permissions, and scopes as needed, create a version, submit it for review, and publish it. [Feishu Web Sign-In and User Information](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get)

| Deployment | Example redirect URL to register |
| --- | --- |
| Single directory realm with only Feishu enabled | `https://pwd.example.com/resetPassword` |
| Single directory realm with Feishu and another external sign-in method | `https://pwd.example.com/resetPassword?entry=default.feishu` |
| Multiple directory realms, with Feishu enabled in `east` | `https://pwd.example.com/resetPassword?entry=east.feishu` |

If the deployment uses `/unlockAccount` as the callback path, replace the path in the examples. When a platform is added to a single realm with one external entry point, update the registered callbacks for the existing enabled platforms as the realm moves to multiple entry points. [Multiple Directory Realms](realms.md)

## App permissions and employee mapping

The application uses the web sign-in user token to get the `open_id`, then uses the custom app's tenant token to look up the same address book member. Grant the app read-only access to basic contact information (`contact:contact.base:readonly`) and employment information (`contact:user.employee:readonly`). The member status must explicitly contain `is_activated: true` and return `false` for `is_frozen`, `is_resigned`, `is_exited`, and `is_unjoin`. [Get User Information](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get) · [Get an Address Book Member](https://open.feishu.cn/document/server-docs/contact-v3/user/get)

Choose the mapping field with `oauth.user_identifier_mapping.feishu.primary`. The default field, `email`, requires `contact:user.email:readonly`. Feishu web sign-in returns the enterprise email as `enterprise_email`, which you can use here by setting the mapping field to `biz_mail`. This requires Feishu enterprise email to be enabled and the relevant employment information permission to be granted. Use organization-managed email addresses that are unique within the realm. The application looks up the directory login by the email prefix and checks the full `mail` value on the same account. Consider `employee_no` or `user_id` only if the directory uses organization-managed employee numbers or identifiers as login names. Request read access to the field you use. Use verified, organization-managed identifiers for mapping. Unverified phone numbers and personal email addresses are unsuitable. [Mapping Rules](platform-integration.md#map-employee-accounts) · [Feishu Account Fields and Permissions](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get)

## Configure the password self-service application

```yaml
auth:
  providers: [feishu]

oauth_providers:
  feishu:
    app_id: '${FEISHU_APP_ID}'
    app_secret: '${FEISHU_APP_SECRET}'

oauth:
  user_identifier_mapping:
    feishu:
      primary: email
      fallback: []
```

When a realm uses multiple platforms, append `feishu` to the existing `auth.providers` list and keep the credentials and mappings for the other platforms. For multiple directory realms, place the app settings and mapping in the corresponding `realms.<realm>` section. In [native file mode](file-config.md), enter the credential environment variable references shown above directly in `config.yaml`. In legacy database-managed mode, find `oauth_providers.feishu` in the target realm's main configuration in Configuration Center. Enter the App ID, then enter the App Secret under **Update Credentials** (更新凭据). Leave the secret field empty if the app is the same and its secret is already configured. Once the credentials are complete, enable the Feishu entry point, publish, and restart the application. [Configuration Center](managed-config.md)

## Verify the integration

1. In **Application Integrations** (应用集成), select the directory realm and check the workspace home page and full callback URL. A system administrator can test whether the app can get a tenant token.
2. Sign in from the Feishu workspace as an authorized test member. Complete the web callback in the same browser session, open the service center, and check the directory account shown there.
3. If the platform rejects the callback URL, check the scheme, domain, port, path, and `entry`. If the app obtains a tenant token but an employee cannot sign in, check the published version, app availability, address book permission scope, and member status. For email mapping, check the selected field and the full LDAP email address. [Troubleshooting](platform-integration.md#troubleshooting)

If **Test Connection** (测试连接) returns `21001`, check the app's organization and look up the request in the Feishu developer console logs. The code indicates that a platform policy rejected the tenant token request. Use the logs to investigate the specific reason. If you contact Feishu support, provide the request timestamp and the log ID from the console.

To send password expiry reminders, enable the bot feature in the custom app and configure recipients. [Feishu Password Expiry Notifications](notifications.md#feishu-expiry-notifications)

## Set up Lark International

Create a custom enterprise app in the Lark International developer console, add a web app, and limit app availability and Contacts access to employees who need password self-service. This integration uses the separate `larksuite` provider. Set its workspace home page to `https://pwd.example.com/auth?provider=larksuite&next=serviceCenter`. With multiple directory realms, include `realm`, for example `https://pwd.example.com/auth?provider=larksuite&realm=east&next=serviceCenter`. Existing automatic detection of the `Lark/` client still follows the Feishu route. Start Lark sign-in from the dedicated link. [Lark Developer Console](https://open.larksuite.com/app) · [Lark Access Token Guide](https://open.larksuite.com/document/server-docs/getting-started/api-access-token/app-access-token-development-guide)

Set `oauth.home_url` to the HTTPS origin employees use. Register the full redirect URL under Security Settings in Lark. For a single directory realm, use `https://pwd.example.com/resetPassword?entry=default.larksuite`. For a multi-realm deployment with Lark enabled in `east`, use `https://pwd.example.com/resetPassword?entry=east.larksuite`. Use the actual port and callback path. The callback requires `entry` even if Lark is the only enabled provider. Employees must authorize and complete the callback in the same browser session. [Register Trusted Domains and Callbacks](platform-integration.md#register-trusted-domains-and-callbacks)

Grant the app read access to basic Contacts data (`contact:contact.base:readonly`), employment information (`contact:user.employee:readonly`), and User ID (`contact:user.employee_id:readonly`). Web authorization requests sign-in only, without user scopes for business data or offline access. The application uses PKCE `S256` and submits the verifier with the authorization code to the Lark OAuth v3 token endpoint. It checks `tenant_key` in UserInfo and uses the custom app's tenant token to look up the same `open_id` in Contacts. The member must be activated, with frozen, resigned, exited, and unjoined states explicitly false. [Lark Authorization Code API](https://open.larksuite.com/document/common-capabilities/sso/api/obtain-oauth-code) · [Lark Contacts API](https://open.larksuite.com/document/server-docs/contact-v3/user/get)

Map employees by their enterprise-managed Contacts `user_id`. Confirm that every permitted `user_id` corresponds one-to-one to a login name in the current directory realm before enabling `trust_user_id_mapping`. The application looks up the full `user_id` and accepts 1 to 64 characters drawn from ASCII letters, digits, periods, underscores, and hyphens. Obtain `tenant_key` from the known enterprise tenant. Lark uses a fixed mapping with no email, phone, or other fallback fields. [Lark User Identifiers](https://open.larksuite.com/document/home/user-identity-introduction/introduction) · [Lark Tenant Identifier](https://open.larksuite.com/document/server-docs/getting-started/terminology)

```yaml
auth:
  providers: [larksuite]

oauth:
  home_url: 'https://pwd.example.com'

oauth_providers:
  larksuite:
    app_id: '${LARKSUITE_APP_ID}'
    app_secret: '${LARKSUITE_APP_SECRET}'
    tenant_key: '${LARKSUITE_TENANT_KEY}'
    trust_user_id_mapping: true
```

Append `larksuite` and keep your existing providers and mappings. For multiple directory realms, enable it in the target realm's `providers` list and place the app configuration under that realm's `oauth_providers`. In native file mode, add the credential environment variable references to `config.yaml`. In legacy database-managed mode, add a Lark section in Configuration Center and enter the App ID, tenant identifier, and secret in the same draft. Check the callback URL, then publish and restart. [Native File Mode](file-config.md) · [Configuration Center](managed-config.md)

The first-time setup wizard reads the three variables in the example from the deployment environment. Confirm the User ID mapping before setting `LARKSUITE_TRUST_USER_ID_MAPPING=true` and selecting Lark. [First-Time Setup Wizard](setup.md)

Before enabling Lark in production, publish the custom app in a test Lark tenant and authorize an eligible test employee from the registered home page. Confirm the callback URL and the directory account shown in the service center. Check that users from another tenant, inactive members, and members without a directory mapping cannot obtain authorization. If Lark returns `20049`, pause rollout. Verify the test app's App ID and Secret, the full HTTPS callback URL, and that the browser finishes the callback in the session that started authorization. Keep PKCE `S256` enabled and proceed only after sign-in succeeds. This integration passed offline flow tests. It has yet to be verified against a live Lark tenant.
