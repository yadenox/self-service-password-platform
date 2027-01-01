# Office platform integration

[简体中文](../platform-integration.md) · **English** · [Documentation](README.md)

DingTalk, WeCom, Feishu, and Lark are optional sign-in methods. When you set up a custom enterprise app, decide which employees can use the service, then grant the data permissions needed for sign-in, member status checks, and account mapping. The platform also supports directory sign-in, standalone recovery, enterprise OIDC, and Microsoft Entra ID. [Employee access](employee.md) · [Standalone account recovery](recovery.md) · [General OIDC](oidc.md) · [Microsoft Entra ID](oidc.md#microsoft-entra-id)

## Configure entry points and callbacks

### Prepare the deployment and employee entry points

Set `oauth.home_url` to the HTTPS origin employees actually use, including the port if it differs from the default. Enable the appropriate directory realm and sign-in methods, then configure the custom enterprise app's credentials in `oauth_providers`. For multiple directory realms, use `realms.<realm>.providers` and `realms.<realm>.oauth_providers` in each realm. Supply credentials through the deployment environment. [Linux Installation Package](linux-install.md) · [Docker Compose Deployment](deployment.md)

For a single directory realm with one platform, select the provider in `auth.providers`. When adding a platform, append its provider to the list and keep the existing providers, their credentials, and their mappings. If your current configuration uses the legacy `auth.provider` setting, include the existing provider when you switch to a nonempty `auth.providers` list. Custom adapters are installed with the application image. Each adapter declares its platform ID and configuration fields. [Developer Integration Guide](providers.md#oauth-providers)

After configuring the application, run the deployment preflight check and verify the employee portal at its actual HTTPS address. Then register the workspace home pages and callbacks. [Deployment Preflight](doctor.md)

Set `app.landing_page` to `index` and keep `app.auto_redirect_in_mobile: false`. Visiting `/` in a standard browser or the WeChat browser opens the employee portal. For a realm with directory sign-in enabled, you can share `/login` directly. Use the platform-specific home page in each office platform workspace. Employees go to the service center after signing in. Standard browsers hide the WeCom, Feishu, and DingTalk buttons and can still display enabled web single sign-on options. If the portal identifies exactly one office platform client, it shows only the corresponding office platform entry point. The client identifier affects display and navigation only. The application generates callbacks for every platform enabled in the directory realm, and authentication follows the same flow.

| Use | Home page to share or register |
| --- | --- |
| Standard web portal | `https://pwd.example.com/` |
| WeCom custom app | `https://pwd.example.com/auth/wework?next=serviceCenter` |
| DingTalk H5 micro-app | `https://pwd.example.com/auth/ding?next=serviceCenter` |
| Feishu web app | `https://pwd.example.com/auth/feishu?next=serviceCenter` |
| Lark International browser sign-in | `https://pwd.example.com/auth?provider=larksuite&next=serviceCenter` |
| Microsoft Entra ID employee sign-in | `https://pwd.example.com/auth?provider=entra&next=serviceCenter` |
| Custom OAuth entry point, using `fifth` as the adapter ID | `https://pwd.example.com/auth?provider=fifth&next=serviceCenter` |

For multiple directory realms, include `realm` in the workspace URL, for example `https://pwd.example.com/auth/wework?realm=east&next=serviceCenter`. Enable the corresponding platform in that realm. Employees must complete the callback in the browser session in which they started authorization. [Multiple Directory Realms](realms.md)

The WeCom, DingTalk, and Feishu home pages open the employee service center by default when `next` is omitted. When someone opens the generic `/auth` URL directly without `next`, the callback path determines the default action as usual. You can explicitly include `next=serviceCenter` when sharing office platform entry points or custom OAuth URLs.

`app.auto_redirect_in_office_clients` is enabled by default. If a signed-out employee opens the root page in the WeCom, DingTalk, or Feishu client, the application can identify the client and start the corresponding authorization flow. With multiple directory realms, the realm must be selected explicitly or the platform must be enabled in exactly one realm. If the application cannot determine the entry point, employees can select it manually. Opening the root page while signed in uses the existing authorization. Opening a platform-specific home page from the workspace verifies the employee's identity again.

Set `app.auto_redirect_in_office_clients` to `false` to disable automatic routing by office platform client. The public home page still follows `app.landing_page` and `app.auto_redirect_in_mobile`. Authorization started automatically from the home page uses `next=serviceCenter` and opens the service center on success. Platform callbacks still use the registered `oauth.redirect_url_prefix`. Platform-specific workspace home pages can still start authorization directly.

### Register trusted domains and callbacks

Each platform uses different fields for domains and URLs. In WeCom, enter the trusted domain for web authorization. In DingTalk, enter the H5 JSAPI security domain. Feishu requires the full OAuth redirect URL. Enter an HTTPS origin only if you also need to configure an H5 trusted domain. See the instructions for [WeCom](platform-wework.md), [DingTalk](platform-ding.md), and [Feishu](platform-feishu.md).

| Entry point type | URL with the default callback path |
| --- | --- |
| Single directory realm with only one of WeCom, DingTalk, or Feishu enabled | `https://pwd.example.com/resetPassword` |
| Single directory realm with multiple external entry points | `https://pwd.example.com/resetPassword?entry=default.feishu` |
| Multiple directory realms, with Feishu enabled in `east` | `https://pwd.example.com/resetPassword?entry=east.feishu` |
| Microsoft Entra ID employee sign-in in a single directory realm | `https://pwd.example.com/resetPassword?entry=default.entra` |
| Single directory realm with an adapter that requires `entry`, such as `fifth` | `https://pwd.example.com/resetPassword?entry=default.fifth` |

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

`oauth.user_identifier_mapping.<provider>.primary` defaults to `email`. Use enterprise-managed fields that uniquely identify a directory account. If the primary field is absent or empty, the application tries the fields in `fallback` in order. With email mapping, it looks up the login name by the email prefix and checks the full `mail` value on the same directory object. Authorization fails if the directory email address does not match. To use a different mapping in a realm, configure it in that realm's `oauth.user_identifier_mapping` section.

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
