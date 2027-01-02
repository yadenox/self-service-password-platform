# Workplace sign-in and directory integration

[简体中文](../platform-integration.md) · **English** · [Documentation](README.md)

Choose the sign-in method employees already use. Each method needs a way to identify exactly one eligible account in the selected directory realm.

| Where employees start | What to configure |
| --- | --- |
| Microsoft Teams personal tab | Set up [Microsoft Entra ID](oidc.md#microsoft-entra-id) first. Install the [Teams app](teams-app.md) to launch the same browser sign-in. |
| Portal sign-in page with Slack | Register [Sign in with Slack](workplace-signin.md#set-up-slack) for one workspace and provision the workspace and member binding. |
| Organization’s SSO page | Configure [OIDC](oidc.md) with [Google Workspace](oidc.md#google-workspace), [Okta](oidc.md#okta) or [Keycloak](oidc.md#keycloak), or use [SAML 2.0](saml.md). |
| Another workplace client | See [LINE WORKS](workplace-signin.md), [Lark](platform-feishu.md#set-up-lark-international), [WeCom](platform-wework.md), [Feishu](platform-feishu.md) or [DingTalk](platform-ding.md). |

[Employee walkthroughs](employee.md#recover-your-account-in-a-workplace-app) · [Standalone recovery](recovery.md)

## Configure entry points and callbacks

### Prepare the deployment and employee entry points

Set `oauth.home_url` to the HTTPS origin employees actually use, including the port if it differs from the default. Enable the appropriate directory realm and sign-in methods, then configure the custom enterprise app's credentials in `oauth_providers`. For multiple directory realms, use `realms.<realm>.providers` and `realms.<realm>.oauth_providers` in each realm. Supply credentials through the deployment environment. [Linux Installation Package](linux-install.md) · [Docker Compose Deployment](deployment.md)

For a single directory realm with one platform, select the provider in `auth.providers`. When adding a platform, append its provider to the list and keep the existing providers, their credentials, and their mappings. If your current configuration uses the legacy `auth.provider` setting, include the existing provider when you switch to a nonempty `auth.providers` list. Custom adapters are installed with the application image. Each adapter declares its platform ID and configuration fields. [Developer Integration Guide](providers.md#oauth-providers)

After configuring the application, run the deployment preflight check and verify the employee portal at its actual HTTPS address. Then register the workspace home pages and callbacks. [Deployment Preflight](doctor.md)

Set `app.landing_page` to `index` and keep `app.auto_redirect_in_mobile: false` to show the portal at `/` in a standard browser. Share `/login` for browser sign-in. For example, with `auth.providers: [entra, slack]`, an employee can choose Microsoft Entra ID or Slack. The Teams tab opens the Entra flow in a browser. Use the Teams tab URL only as the launcher. Register the callback with Entra ID.

WeCom, DingTalk and Feishu have client-specific entry points. Standard browsers hide these buttons. When the portal recognizes a single supported client, it shows that client’s entry point. Client detection affects navigation only.

| Use | Home page to share or register |
| --- | --- |
| Standard web portal | `https://pwd.example.com/` |
| Microsoft Entra ID employee sign-in | `https://pwd.example.com/auth?provider=entra&next=serviceCenter` |
| Teams personal tab | `https://pwd.example.com/integrations/teams/` |
| Slack employee sign-in | `https://pwd.example.com/auth?provider=slack&next=serviceCenter` |
| WeCom custom app | `https://pwd.example.com/auth/wework?next=serviceCenter` |
| DingTalk H5 micro-app | `https://pwd.example.com/auth/ding?next=serviceCenter` |
| Feishu web app | `https://pwd.example.com/auth/feishu?next=serviceCenter` |
| Lark International browser sign-in | `https://pwd.example.com/auth?provider=larksuite&next=serviceCenter` |
| Custom OAuth entry point, using `fifth` as the adapter ID | `https://pwd.example.com/auth?provider=fifth&next=serviceCenter` |

For multiple directory realms, include `realm` in the workspace URL, for example `https://pwd.example.com/auth?provider=entra&realm=east&next=serviceCenter`. Enable the corresponding platform in that realm. Employees must complete the callback in the browser session in which they started authorization. [Multiple Directory Realms](realms.md)

The WeCom, DingTalk, and Feishu home pages open the employee service center by default when `next` is omitted. When someone opens the generic `/auth` URL directly without `next`, the callback path determines the default action as usual. You can explicitly include `next=serviceCenter` when sharing office platform entry points or custom OAuth URLs.

`app.auto_redirect_in_office_clients` is enabled by default. If a signed-out employee opens the root page in the WeCom, DingTalk, or Feishu client, the application can identify the client and start the corresponding authorization flow. With multiple directory realms, the realm must be selected explicitly or the platform must be enabled in exactly one realm. If the application cannot determine the entry point, employees can select it manually. Opening the root page while signed in uses the existing authorization. Opening a platform-specific home page from the workspace verifies the employee's identity again.

Set `app.auto_redirect_in_office_clients` to `false` to disable automatic routing by office platform client. The public home page still follows `app.landing_page` and `app.auto_redirect_in_mobile`. Authorization started automatically from the home page uses `next=serviceCenter` and opens the service center on success. Platform callbacks still use the registered `oauth.redirect_url_prefix`. Platform-specific workspace home pages can still start authorization directly.

### Register trusted domains and callbacks

Entra ID and Slack each need the full HTTPS redirect URL, including `entry`. In the default realm, register one URL ending in `default.entra` and another ending in `default.slack`. For SAML, register the [assertion consumer service URL](saml.md).

| Sign-in method and realm | URL with the default callback path |
| --- | --- |
| Microsoft Entra ID in the default realm | `https://pwd.example.com/resetPassword?entry=default.entra` |
| Slack in the default realm | `https://pwd.example.com/resetPassword?entry=default.slack` |
| Microsoft Entra ID in the `east` realm | `https://pwd.example.com/resetPassword?entry=east.entra` |
| Single realm with only one of WeCom, DingTalk or Feishu enabled | `https://pwd.example.com/resetPassword` |
| Feishu alongside another provider in the default realm | `https://pwd.example.com/resetPassword?entry=default.feishu` |
| Feishu in the `east` realm | `https://pwd.example.com/resetPassword?entry=east.feishu` |
| Single directory realm with an adapter that requires `entry`, such as `fifth` | `https://pwd.example.com/resetPassword?entry=default.fifth` |

For WeCom, enter the trusted domain for web authorization. For DingTalk, enter the H5 JSAPI security domain. Feishu requires the full OAuth redirect URL. Enter an HTTPS origin only if you also need an H5 trusted domain.

The format of `entry` is `<realm>.<provider>`. Use `default` when `realms` is absent. You can set `oauth.redirect_url_prefix` to `/unlockAccount` and update the callbacks registered with the platforms. The callback scheme, hostname, port, path, and query parameters must match the URL the application uses to start authentication. The `realm` and `next` parameters in the home page URL specify the directory realm and the page that opens after sign-in.

Before adding, disabling, or migrating an entry point, check the callback changes in the candidate configuration. In legacy database-managed mode, use the draft preview. When a realm gains a second platform, the original platform's callback also gains an `entry` parameter. When a realm goes from multiple entry points to one, its remaining platform may return to a URL without `entry`. Register the candidate URLs according to the platform's requirements before applying the configuration and restarting. In native file mode or a YAML-only deployment, load the candidate configuration in an isolated environment and open **Application Integrations** (应用集成) to verify each platform's URLs.

### Review Application Integrations in the Management Console

System administrators and operators authorized for the current directory realm can open **Application Integrations** (应用集成) at `/console/integrations/`. Expand the platform and copy the workspace home page, trusted domain, or callback to the corresponding field named on the page. You can also retrieve URLs for menus such as password change, password reset, and account unlock. System administrators can switch between deployed directory realms.

**Check Configuration** (检测配置) checks the running configuration. When the WeCom, DingTalk, or Feishu credentials are complete, a system administrator can also select **Test Connection** (测试连接). The server calls the platform's application token endpoint and the page displays only the result. Once the connection test passes, open the employee entry point from the corresponding client to verify the actual authorization callback, member status, and directory account mapping.

For a first-time setup in [native file mode](file-config.md) or a YAML-only deployment, enter the app identifiers and credential environment variable references directly in `config.yaml` and add the platform to the corresponding `providers` list. In legacy database-managed mode, open **Add Configuration Section** (添加配置段) in Configuration Center, select the platform in the target directory realm, add the section, and fill in the application identifiers. Enter the secret in **Update Credentials** (更新凭据), then add the platform to the corresponding `providers` list. You can add a built-in platform without first editing the deployment YAML. When switching to another app, update the secret in the same draft, check the callback URL, then publish and restart. [Management Console](console.md) · [Configuration Center](managed-config.md)

### Verify and disable an entry point

1. Open the candidate entry point in a controlled test realm, finish authorization in the same browser session, and verify the realm and linked account in the service center. Complete a callback for each existing office platform entry point as well. If test accounts have the same name in two realms, verify that each authorization links to a directory object in its own realm.
2. Confirm that the application rejects disabled members, callbacks for a different directory realm, and expired authorization requests. For a custom adapter, you can run offline regression tests first, then check organization, application, and WebView access on the actual platform. [Custom OAuth Regression Tests](../../tests/test_oauth_extensions.py) · [Built-in Office Platform Entry Point Regression Tests](../../tests/test_office_entry_journey.py)
3. Before disabling an entry point, provide an alternative for employees in the same realm and check whether a notification channel shares the app credentials. Update the enabled providers and related settings, then apply the changes. Confirm that the service has reloaded the configuration before revoking the platform app or removing the adapter. Before removing the code, run the deployment preflight check with the target release and candidate configuration. [Deployment Preflight](doctor.md) · [Office Platform Notification Settings](notifications.md#wecom-dingtalk-and-feishu)

## DingTalk

[DingTalk Setup](platform-ding.md)

## WeCom

[WeCom Setup](platform-wework.md)

### Choose a WeCom authorization scope

[Configure private or silent authorization](platform-wework.md#choose-a-wecom-authorization-scope)

### Verify ownership of a WeCom trusted domain

[Deploy the domain verification file](platform-wework.md#verify-ownership-of-a-wecom-trusted-domain)

## Feishu

[Feishu Setup](platform-feishu.md)

## Map employee accounts

### Bind an identity to a dedicated directory attribute

Microsoft Entra ID, Slack, LINE WORKS, and SAML each use `directory_attribute` to select the binding attribute. A directory administrator stores one external identifier per employee in that attribute, such as Entra's lowercase `tenant-guid:object-guid`. After verifying the external identity, the application looks for one exact match under `ldap.base_dn` in the realm's primary directory, then applies the employee access rules. Restrict writes to administrators or a controlled sync service and grant the application's service account read access. Missing, duplicate, or invalid bindings prevent sign-in. [Entra binding example](oidc.md#microsoft-entra-id) · [Slack and LINE WORKS binding examples](workplace-signin.md) · [SAML binding example](saml.md)

General OIDC uses a company email address verified by the identity provider and allowed by the configured domain list, then checks the directory login name and full `mail`. Lark International checks the tenant and uses the complete address book `user_id` as the directory login name. Confirm that the values match one-to-one before enabling it. [General OIDC](oidc.md) · [Lark International](platform-feishu.md#set-up-lark-international)

Sign-in mapping establishes the employee's directory identity. If trusted office links are enabled, successful WeCom, DingTalk, or Feishu sign-ins can establish links for password expiry reminders after the identity is rechecked. Configure notification permissions and recipient sources separately. [Link office platform accounts](notifications.md#link-office-platform-accounts)

### Match a Feishu email address to an AD or OpenLDAP account

Suppose Feishu returns the company email address `lin.xia@example.com`. Make sure the Feishu app can read `email` and the employee's membership status, then merge this mapping into the existing configuration. For DingTalk, WeCom private authorization, and Feishu, use `oauth.user_identifier_mapping.<provider>` to choose the mapping fields. The primary field defaults to `email`. Choose fields your organization maintains and can map to a unique directory account. [Feishu app permissions](platform-feishu.md#app-permissions-and-employee-mapping)

```yaml
oauth:
  user_identifier_mapping:
    feishu:
      primary: email
      fallback: []
```

Feishu also has a setting named `oauth_providers.feishu.user_identifier_mapping`. It selects the Feishu-side user identifier and defaults to `open_id`. The example above uses `oauth.user_identifier_mapping.feishu` to select the field used to find the employee's directory account.

The application takes `lin.xia` from before the `@`, looks up a unique login name in the current directory realm, and checks that the same directory entry has the full address `lin.xia@example.com` in `mail`. The email comparison ignores case.

| Directory | Default login attribute | Example directory entry | Setting for a custom login attribute |
| --- | --- | --- | --- |
| Active Directory | `sAMAccountName` | `sAMAccountName = lin.xia`, `mail = lin.xia@example.com` | `ldap.ad.attributes.username` |
| OpenLDAP | `uid` | `uid = lin.xia`, `mail = lin.xia@example.com` | `ldap.openldap.attributes.username` |

If AD has `sAMAccountName = lxia`, a matching `mail` or `userPrincipalName` alone will not find `lin.xia`. If the login name matches but `mail` is `lin.xia@example.net`, is missing, or is unreadable by the service account, sign-in fails. Resolve duplicate matches before enabling sign-in. Use **Account diagnostics** in the sign-in realm to verify that `lin.xia` is unique and falls within the allowed OU and group scope. Then check the full address and read permissions in the directory. Finish by signing in from the Feishu workspace as a test employee and verifying the directory account shown in the service center. [Account diagnostics](console.md#account-diagnostics)

If you use the Feishu employee number (`primary: employee_no`), the number must match the configured directory login attribute. For example, if LDAP has `employeeNumber = 10428` and `uid = lin.xia`, looking up `10428` with the default OpenLDAP settings will fail.

### Set fallback fields and realm-specific mappings

`fallback` tries fields in order when the preceding field is missing, `null`, or an empty string. A malformed primary value, such as `lin.xia` without the email domain, ends the attempt. So does a failed directory lookup or email check after the application has selected a value. Start with an empty list and add another field only when it provides a trusted identity.

In this example, employees start Feishu sign-in with `realm=east`. If Feishu supplies no `email`, the application tries the organization-managed `biz_mail` (returned by Feishu as `enterprise_email`). The same login name and full `mail` checks apply. Merge this snippet into the existing `east` realm and confirm that the app can read both fields.

```yaml
realms:
  east:
    oauth:
      user_identifier_mapping:
        feishu:
          primary: email
          fallback: [biz_mail]
```

A realm's `user_identifier_mapping` replaces the entire top-level mapping for that realm. If the realm also uses DingTalk or WeCom, include any mappings they need in the same block. Omit the realm block for this setting to use the top-level mapping. The entry point and callback select the realm. [Multiple directory realms](realms.md)

### Choose fields for the WeCom authorization scope

- Private authorization (the default, `snsapi_privateinfo`) requires authorized profile details for the same employee and a status check in the WeCom address book. An organization-managed `email` or `biz_mail` still requires the full `mail` check. Legacy database-managed configuration allows `email`, `biz_mail`, and `userid` as mapping fields.
- Silent authorization (`snsapi_base`) requires `primary: userid` and an empty `fallback`. The application checks that the same internal member is active in the address book (`status` is the integer `1`) and uses the entire `userid` as the directory login name. It accepts 1 to 64 ASCII letters, digits, periods, underscores, or hyphens. A response that supplies only an OpenID cannot authorize an employee through this flow.

Before using `userid`, verify that it matches directory login names one-to-one in the realm. In deployment YAML, explicitly setting `primary: userid` with an empty `fallback` confirms the mapping. If you switch to `userid` in legacy database-managed mode and the deployment has no mapping confirmation, set `oauth_providers.wework.trust_userid_mapping: true` in the same draft. [WeCom authorization scopes and example](platform-wework.md#choose-a-wecom-authorization-scope)

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| The workspace opens the standard portal | Check that the app home page uses the platform-specific address. For multiple directory realms, verify `realm`. If employees are opening the root page, check the client routing setting and the authentication entry points enabled for the realm. |
| DingTalk reports that the SDK did not load | Open the H5 app from the workspace in the DingTalk client and check the security domain. |
| The callback URL does not match | Compare the full URL registered with the platform against `oauth.home_url`, the callback path, and `entry`. |
| The WeCom workspace still prompts for authorization | Check the workspace home page, selected directory realm, and running `scope`. Verify that the configuration enabling silent authorization has loaded. |
| WeCom silent authorization cannot match an employee | Check address book read permissions, member status, and the full `userid`. Verify that the current realm uses `primary: userid` and an empty `fallback`. |
| The WeCom admin console cannot verify the trusted domain | Verify that the verification URL returns `200` directly and returns the exact bytes of the original file downloaded from the WeCom admin console. |
| The application cannot read an identity or member status | Check the enterprise and app associated with the credentials, app visibility, field permissions, published version, and enterprise trusted egress IPs. |
| An employee can open the authorization page but cannot match a directory account | Verify that the platform returns the mapped field. For email mapping, compare the full company email address with the directory's `mail` field. Check that the employee is in the OU and group scope of the sign-in realm. |
| Entra sign-in cannot match a directory account | Check the employee's app assignment, the tenant configured for the sign-in realm, and the single lowercase `tenant-guid:object-guid` value in the dedicated attribute. Verify that the value is unique under the primary directory's search base and that the employee is eligible in the realm. [Entra setup](oidc.md#microsoft-entra-id) |
| Authentication has expired | Start authentication again from the employee entry point and complete the callback in the same browser session. |

An API timeout, TLS verification failure, redirect, or platform rejection ends the authentication attempt. The application issues local authorization only when it can confirm that the employee is active and still with the organization. Password operations use short-lived credentials issued for the current session. Each credential is consumed once, before the directory write. [Directory Permissions](directory.md) · [Security](../../SECURITY.en.md)
