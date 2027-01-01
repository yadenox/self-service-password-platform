# Set up global office notifications

[简体中文](../global-channels.md) · **English** · [Documentation](README.md)

Microsoft Teams, Slack, Google Chat, and Lark can send employees password operation notifications and reminders before or after password expiry. Channels are disabled by default and use a dedicated recipient attribute in each directory realm. Links use the realm's employee entry points, where employees sign in and recover accounts using the realm's existing settings. [Notifications](notifications.md)

## Microsoft Teams

1. Register a single-tenant Microsoft Entra app for your organization's bot in the Microsoft public cloud. Enable the Microsoft Teams channel on the Azure Bot registration. Check that the app and the bot use the same tenant. Record the Entra tenant ID, the application (client) ID, and the active client secret value. [Bot Connector authentication](https://learn.microsoft.com/en-us/azure/bot-service/rest-api/bot-framework-rest-connector-authentication)
2. Enable the `personal` scope for the bot in the organization's Teams app package. Publish the app to the organizational app catalog and install it in personal scope for the employees who should receive messages. Personal installation is required even if the app is already installed in a team or channel. [Teams proactive messages and installation requirements](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/bots/bot-conversations/bots-conv-proactive)
3. Have a directory administrator populate a dedicated LDAP attribute with each employee's Entra user object ID in that tenant. The example uses `officeTeamsObjectId` and expects a single GUID. Verify the mapping from the Entra object ID to the employee's directory account.

SSPP obtains a Bot Connector access token from `login.microsoftonline.com`, opens an individual bot conversation through `smba.trafficmanager.net`, and sends the message as the bot. This flow uses the Azure Bot registration, Teams channel, and personal installation. It requires no Microsoft Graph permissions in SSPP. [Bot Connector REST API](https://learn.microsoft.com/en-us/azure/bot-service/rest-api/bot-framework-rest-connector-api-reference)

## Slack

1. Create a Slack notification app. Under **OAuth & Permissions**, add the `chat:write`, `im:write`, and `users:read` bot token scopes. Enable the **Messages Tab** under **App Home**. [App Home](https://docs.slack.dev/surfaces/app-home/)
2. Install the app in the target workspace. Record the workspace's `T…` ID and the Bot User OAuth Token. If you rotate the token externally, update SSPP with the new bot access token. [Verify workspace identity](https://docs.slack.dev/reference/methods/auth.test/) · [Token rotation](https://docs.slack.dev/authentication/using-token-rotation/)
3. Have a directory administrator populate a dedicated LDAP attribute with each employee's member ID for that workspace. The example uses `officeSlackMemberId` and expects a single `U…` or `W…` ID.

SSPP only calls `slack.com`. It verifies the token's workspace and the employee's membership before opening a one-to-one DM with the app. The credential must belong to a workspace installation. Employees must belong to that workspace to receive messages, even when their accounts are visible through Slack Connect. [Look up a member](https://docs.slack.dev/reference/methods/users.info/) · [Open a DM](https://docs.slack.dev/reference/methods/conversations.open/) · [Post a message](https://docs.slack.dev/reference/methods/chat.postMessage/)

## Google Chat

1. Enable the Google Chat API in your organization's Google Cloud project and configure a Chat app. Distribute the app inside your Google Workspace organization. An administrator can install it, or eligible employees can install the app and open a direct message. Before configuring SSPP, check that your test account already has a direct message with the app. [Configure a Chat app](https://developers.google.com/workspace/chat/configure-chat-api) · [Admin installation and direct messages](https://developers.google.com/workspace/chat/set-up-spaces)
2. Create a dedicated service account in the same project and download its JSON key. Set `service_account_email` to the key's `client_email`. SSPP obtains an app access token from `oauth2.googleapis.com` using the `https://www.googleapis.com/auth/chat.bot` scope. This requires no domain-wide delegation. [Authenticate as a Chat app](https://developers.google.com/workspace/chat/authenticate-authorize-chat-app)
3. Have a directory administrator populate the dedicated LDAP attribute with each employee's numeric Google Workspace user ID. The example uses `officeGoogleChatUserId` and expects the digits from a `users/` resource name, which can also be obtained from the Directory API user `id`. Set `workspace_domain_id` to the organization domain identifier returned by Google Chat. With an internal test employee who has installed the app, the app administrator can use `spaces.findDirectMessage` to locate the DM and `spaces.members.list` to read `memberships[].member.domainId`. [Identify users](https://developers.google.com/workspace/chat/identify-reference-users) · [Find a DM](https://developers.google.com/workspace/chat/api/reference/rest/v1/spaces/findDirectMessage) · [List members](https://developers.google.com/workspace/chat/api/reference/rest/v1/spaces.members/list)

SSPP uses `chat.googleapis.com` to find the employee's existing DM with the app. It sends only when the employee is the sole joined human member and the member ID and domain match the configuration. It skips the employee if the app is missing, the DM does not exist, or the domain cannot be verified. [Send a Chat message](https://developers.google.com/workspace/chat/api/reference/rest/v1/spaces.messages/create)

## Lark

1. In the Lark Developer Console, create a company custom app, enable the bot capability, and grant `im:message:send_as_bot` and `tenant:tenant:readonly`. Publish the app and include the intended recipients in its availability scope. [Custom apps](https://open.larksuite.com/document/home/app-types-introduction/overview) · [Send bot messages](https://open.larksuite.com/document/ukTMukTMukTM/uYzM3QjL2MzN04iNzcDN/send-message-card/send-messages-using-card-json-data)
2. Obtain the App ID and App Secret from the app's credentials page. Query the company information in the API Explorer for that app and set `tenant_key` to `data.tenant.tenant_key`. Before sending, SSPP obtains the custom app's tenant token and verifies the tenant identifier at `open.larksuite.com`. [Tenant access tokens](https://open.larksuite.com/document/server-docs/getting-started/api-access-token/app-access-token-development-guide) · [Query company information](https://open.larksuite.com/document/uAjLw4CM/ukTMukTMukTM/tenant-v2/tenant/query)
3. Have a directory administrator populate the dedicated LDAP attribute with each employee's Open ID for this notification app. The example uses `officeLarkOpenId` and expects a single `ou_…` value. Obtain new Open IDs when you switch to a different app. [App-scoped Open IDs](https://open.larksuite.com/document/home/user-identity-introduction)

SSPP sends a one-to-one message by `open_id`. Delivery is limited to the tenant and availability scope of the published custom app. Lark sign-in and delivery have independent configuration sections, so you can use a dedicated notification app. [Messaging limits](https://open.larksuite.com/document/server-docs/im-v1/faq)

## Configure and verify delivery

Merge the channels you plan to use into your existing configuration. Replace the sample attribute names and organization IDs. Restrict write access to the recipient attributes to directory administrators or a controlled sync service. SSPP reads the single recipient value from the realm's primary directory. It skips the channel for an employee when the attribute is missing, has multiple values, or has an invalid format.

```yaml
notifications:
  office:
    teams:
      recipient_attribute: 'officeTeamsObjectId'
      tenant_id: '11111111-1111-1111-1111-111111111111'
      app_id: '22222222-2222-2222-2222-222222222222'
      client_secret: '${SSPP_TEAMS_CLIENT_SECRET}'
    slack:
      recipient_attribute: 'officeSlackMemberId'
      workspace_id: 'T0123456789'
      bot_token: '${SSPP_SLACK_BOT_TOKEN}'
    googlechat:
      recipient_attribute: 'officeGoogleChatUserId'
      workspace_domain_id: 'a01example'
      service_account_email: 'password-notice@workspace-notifications.iam.gserviceaccount.com'
      service_account_key: '${SSPP_GOOGLE_CHAT_SERVICE_ACCOUNT_KEY}'
    larksuite:
      recipient_attribute: 'officeLarkOpenId'
      tenant_key: 'lark-tenant-id'
      app_id: 'cli_0123456789abcdef'
      app_secret: '${SSPP_LARK_NOTICE_APP_SECRET}'
    operations:
      enabled: true
    expiry:
      enabled: true
```

`operations.enabled` and `expiry.enabled` control their respective notification types across all configured office channels. Enable the types you need. In a multi-realm deployment, place each channel's configuration under `realms.<realm>.notifications.office`. Keep both switches under the top-level `notifications.office`. To disable an individual channel, clear `recipient_attribute` in that realm.

The example supplies credentials to the deployment YAML through environment variables. The application and notification workers both need access to their runtime configuration. In the managed Configuration Center, enter the credentials under **Update Credentials**. For Google Chat, enter the downloaded service account key as JSON. You can compact it to one line, keeping the `\n` escapes in `private_key`. When switching the tenant, workspace, or notification app, supply the new credentials in the same change and verify the directory recipient mappings again. [Configuration Center](managed-config.md) · [File configuration](file-config.md)

For expiry reminders, set the realm's scan scope and run a dry run to check candidate accounts and channels. To verify delivery with an approved test account, add the channel ID (`teams`, `slack`, `googlechat`, or `larksuite`) to the account's `channels` list under `notifications.testing.accounts`, then select a single test account and channel in the Notification Center. Have the test account holder confirm the message and link in their personal conversation before enabling the scheduled job. [Dry run and send expiry reminders](notifications.md#dry-run-and-send-expiry-reminders) · [Notification Center and delivery records](notifications.md#notification-center-and-delivery-records)

**Accepted by the Channel** means the provider returned a message ID. For a definitive failure, check the organization, credentials, bot installation, and directory recipient ID. A send timeout or incomplete reply may leave the result **Unknown**. Check the conversation on the provider to confirm whether it received the message. SSPP retains that reminder's deduplication state. [Delivery records](notifications.md#notification-center-and-delivery-records)
