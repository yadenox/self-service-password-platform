# Set up WeCom

[简体中文](../platform-wework.md) · **English** · [Documentation](README.md)

Set `oauth.home_url` to the HTTPS origin employees use. This guide uses `https://pwd.example.com`. Choose private or silent authorization for the WeCom custom app based on how employees are mapped to directory accounts. [Entry Points and Callbacks](platform-integration.md#configure-entry-points-and-callbacks) · [Multiple Directory Realms](realms.md)

## Configure the enterprise app

Create a custom app in the WeCom admin console. Record the enterprise ID, AgentId, and app Secret. [WeCom Admin Console](https://work.weixin.qq.com/wework_admin/frame)

| Setting in WeCom | Requirement |
| --- | --- |
| Workspace home page | Enter `https://pwd.example.com/auth/wework?next=serviceCenter`. For multiple directory realms, add the `realm` parameter, for example `?realm=east&next=serviceCenter`. |
| Web Authorization and JS-SDK → Trusted Domain | Register the public domain of this application's callback. If WeCom requires domain ownership verification, provide the original verification file as described below. [Verify Ownership of a WeCom Trusted Domain](#verify-ownership-of-a-wecom-trusted-domain) |
| App visibility and member read permissions | Include the employees who will use the service and grant permission to read their member status from the address book. With private authorization, the app must also be able to get member details through web authorization. |
| Enterprise trusted IPs | When WeCom requires it, enter the actual egress IP that the application server uses to reach the WeCom API. |
| App messaging | Configure messaging permissions and recipient scope if you use WeCom notifications. [Notification Channels and Dry Runs](notifications.md) |

With the default callback path, use `/resetPassword` for a single directory realm that only enables WeCom. Use `/resetPassword?entry=default.wework` if the same realm has other external entry points. Keep the platform-specific home page registered for the workspace, and use the site domain from the callback URL as the trusted domain. [Register Home Pages and Callbacks](platform-integration.md#register-trusted-domains-and-callbacks)

## Configure the password self-service application

```yaml
auth:
  providers: [wework]

oauth_providers:
  wework:
    corp_id: '${WEWORK_CORP_ID}'
    agent_id: '${WEWORK_AGENT_ID}'
    agent_secret: '${WEWORK_AGENT_SECRET}'
    scope: snsapi_privateinfo
```

To add WeCom to a realm with other providers, append `wework` to the existing `auth.providers` list and keep the other platforms. In [native file mode](file-config.md), enter the credential environment variable references shown above directly in `config.yaml`. In legacy database-managed mode, find `oauth_providers.wework` in the target realm's main configuration in Configuration Center. Enter the enterprise ID and AgentId, then enter the app Secret under **Update Credentials** (更新凭据). Leave the secret field empty if the app is the same and its secret is already configured. Once the credentials are complete, enable the WeCom entry point, publish, and restart the application. [Configuration Center](managed-config.md)

### Choose a WeCom authorization scope

`oauth_providers.wework.scope` defaults to `snsapi_privateinfo`. Use it when employees need to authorize access to their details or when accounts are mapped by email. The application requires authorization to return credentials for retrieving member details, then checks that the member identifier in those details matches the address book. The default mapping uses `email` to find the directory login name and checks the full `mail` value on the same object. If you use a field such as organizational email instead, make sure it is managed by the organization and uniquely identifies the employee. [Mapping Rules](platform-integration.md#map-employee-accounts)

For silent authorization from the WeCom workspace, use `snsapi_base`. First verify that the organization manages its WeCom `userid` values and that each complete `userid` uniquely matches an employee's login name in the current realm. The application accepts 1 to 64 characters, including ASCII letters, digits, periods, underscores, and hyphens. Merge the following settings into the existing app configuration and keep the enterprise ID, AgentId, and Secret.

```yaml
oauth_providers:
  wework:
    scope: snsapi_base

oauth:
  user_identifier_mapping:
    wework:
      primary: userid
      fallback: []
```

In silent mode, the application uses the authorization code to get the `userid` of an internal enterprise member, then looks up the same member in the address book. It requires `status` to be the integer `1` and checks the full `userid` against the directory. Silent mode requires an internal member's `userid`. External contacts and authorizations that return only an OpenID are unsupported. Only `userid` is used for matching. After sign-in, password operations still follow the deployment's verification and approval requirements. If SMS verification is enabled, configure trusted directory phone numbers as required. [SMS Configuration](providers.md#sms-providers) · [Password Operation Approvals](approvals.md)

For multiple directory realms, set the scope separately in each realm's `realms.<realm>.oauth_providers.wework`. When configuring the mapping for a single realm, keep the other provider mappings that the realm still uses in `realms.<realm>.oauth.user_identifier_mapping`. [Multiple Directory Realms](realms.md)

Find `wework` in the main configuration for the directory realm. Before switching to silent authorization, verify that WeCom UserIDs and directory login names match one-to-one. Then set `trust_userid_mapping: true` and `scope: snsapi_base` in `oauth_providers.wework`, and set `primary: userid` and `fallback: []` in `oauth.user_identifier_mapping.wework`. Apply the configuration, restart, and begin authorization again from the workspace. [Configuration Center](managed-config.md)

### Verify ownership of a WeCom trusted domain

Keep the filename and contents from the original file downloaded from the WeCom admin console. At the public HTTPS entry point, add an exact-match Nginx location for the URL path specified by WeCom. The example uses `WW_verify_EXAMPLE.txt`. Replace the file name in both places and put the original file in a dedicated directory that the proxy can read. For a container deployment, you can mount the file read-only in the outer Nginx container.

```nginx
location = /WW_verify_EXAMPLE.txt {
    alias /var/www/wework-verification/WW_verify_EXAMPLE.txt;
    default_type text/plain;
    limit_except GET {
        deny all;
    }
}
```

Add this configuration to the HTTPS `server` block that serves the trusted domain. The path must allow anonymous reads and return the original file directly. Other requests continue through the existing proxy configuration. Check and reload the Nginx configuration, then verify it from a system that can reach the public domain. Run the following from the directory containing the original file, replacing the example domain and file name.

```bash
response_file=$(mktemp)
trap 'rm -f -- "$response_file"' EXIT
status=$(curl --silent --show-error --output "$response_file" --write-out '%{http_code}' \
  'https://pwd.example.com/WW_verify_EXAMPLE.txt') || exit 1
test "$status" = 200 && cmp --silent ./WW_verify_EXAMPLE.txt "$response_file"
```

A successful command means the URL returned HTTP `200` directly and the response body matches the original file byte for byte. Submit the domain for verification in the WeCom admin console.

## Verify the integration

1. In **Application Integrations** (应用集成), select the directory realm and check the workspace home page, trusted domain, and full callback URL. A system administrator can check whether the app credentials can obtain a WeCom token.
2. Open the app from the WeCom workspace as a test member within the app's visibility scope. Check that the service center displays the correct account. If silent mode still shows an authorization page, check the running authorization scope and workspace address. If silent authorization succeeds but account matching fails, check whether the app can read the member's status and full `userid`.
3. For WeCom notifications, check both messaging permissions and app visibility. Use a `userid` visible to this app in the directory recipient attribute. Password expiry reminders that depend on a trusted account link also recheck the member's address book identity before delivery. [Notification Channels and Dry Runs](notifications.md)
