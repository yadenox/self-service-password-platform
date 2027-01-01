# Set up DingTalk

[简体中文](../platform-ding.md) · **English** · [Documentation](README.md)

Set `oauth.home_url` to the HTTPS origin employees use. This guide uses `https://pwd.example.com`. The DingTalk workspace opens an H5 micro-app and the client SDK starts employee authorization. [Entry Points and Callbacks](platform-integration.md#configure-entry-points-and-callbacks) · [Multiple Directory Realms](realms.md)

## Configure the enterprise app

Create an internal enterprise app in the DingTalk developer console and add an H5 micro-app entry point. Record the enterprise ID (CorpId), AgentId, AppKey, and AppSecret. [DingTalk Developer Console](https://open.dingtalk.com/)

| Setting in DingTalk | Requirement |
| --- | --- |
| H5 micro-app home page | Set both mobile and desktop home pages to `https://pwd.example.com/auth/ding?next=serviceCenter`. For multiple directory realms, add the `realm` parameter, for example `?realm=east&next=serviceCenter`. |
| JSAPI security domain | Register the public site domain to allow the sign-in SDK to run in the workspace. |
| App visibility and address book permissions | Include the employees who will use the service and grant permission to read member details. Grant read access to the fields used for account mapping. |
| Server egress IP | If the platform requires it or your organization enables an allowlist, enter the actual egress IP that the server uses to reach the DingTalk API. |
| Send work notifications | Grant the corresponding permission if you plan to send DingTalk notifications. [Notification Channels and Dry Runs](notifications.md) |

Publish the app and open it from the DingTalk client workspace. The H5 SDK obtains a passwordless authorization code for the organization, then the browser navigates to this application's callback in the current session. This flow needs no third-party OAuth redirect URL registration. With the default path, use `/resetPassword` for a single directory realm that only enables DingTalk. Use `/resetPassword?entry=default.ding` if the same realm has other external entry points. The workspace always uses the `/auth/ding` home page URL. [Register Home Pages and Callbacks](platform-integration.md#register-trusted-domains-and-callbacks)

## App permissions and employee mapping

The app needs the basic enterprise API permission `qyapi_base` and the member read permission `qyapi_get_member`. Grant `fieldEmail` for email mapping and `fieldMobile` if you need the mobile number field. [Get a Member ID from a Passwordless Authorization Code](https://help.dingtalk.io/open/development/obtain-the-userid-of-a-user-by-using-the-log-free) · [Get DingTalk User Details](https://s.apifox.cn/apidoc/docs-site/467052/api-139715614)

The server reads address book details for the user who signed in. It requires `active` to be `true` and, if the platform returns `disable_status`, requires it to be `false`. The default mapping uses `email`. To use the DingTalk organizational email, set `oauth.user_identifier_mapping.ding.primary: org_email`. First confirm that the app returns `orgEmail` and that the address matches the full directory `mail` value. Use fields maintained by the organization. [Mapping Rules](platform-integration.md#map-employee-accounts)

## Configure the password self-service application

```yaml
auth:
  providers: [ding]

oauth_providers:
  ding:
    corp_id: '${DING_CORP_ID}'
    app_id: '${DING_AGENT_ID}'
    app_key: '${DING_APP_KEY}'
    app_secret: '${DING_APP_SECRET}'
```

To add DingTalk to a realm that has other providers, append `ding` to the existing `auth.providers` list and keep the other platform configurations. In [native file mode](file-config.md), enter the credential environment variable references shown above directly in `config.yaml`. In legacy database-managed mode, find `oauth_providers.ding` in the target realm's main configuration in Configuration Center. Enter the enterprise ID, AgentId, and AppKey, then enter the AppSecret under **Update Credentials** (更新凭据). Leave the secret field empty if the app is the same and its secret is already configured. Once the credentials are complete, enable the DingTalk entry point, publish, and restart. [Configuration Center](managed-config.md)

## Verify the integration

1. In **Application Integrations** (应用集成), select the realm where the app is deployed and check the home page, security domain, and full callback URL. A system administrator can first check whether the app credentials can be exchanged for a token.
2. As an authorized test member, open the H5 micro-app from the DingTalk workspace. Confirm that it opens the employee service center and that the account belongs to the current organization. If the SDK is unavailable, verify that the app was opened in the DingTalk client and check the workspace security domain. If the callback succeeds but account matching fails, check the member's address book status and mapping fields. For company email mapping, also check the full `mail` value in the directory.
3. For DingTalk notifications, verify that the app can send work notifications. Set the directory recipient attribute to a `userid` in the same enterprise. If password expiry reminders require a linked office platform account, sign in with the same DingTalk app and check the link status. [Notification Channels and Dry Runs](notifications.md)
