# Receive approval alerts in Teams and Slack

[简体中文](../workplace-approvals.md) · **English** · [Documentation](README.md)

When an employee submits a new password reset or account unlock request, the application can send a card to designated reviewers in a private Teams or Slack conversation. Reviewers select **Open approval request** and make their decision in the management console. The card carries a short alert and a console link. The console handles sign-in, MFA, reviewer permissions, and decision validation. [Password operation approvals](approvals.md) · [Configure approvers](console.md#configure-approvers)

## Prepare the reviewers and their workplace accounts

1. Enable approvals for the directory realms and operations you want to cover. Set `oauth.home_url` to a reachable HTTPS origin and check that reviewers can complete management console MFA.
2. Give each reviewer the `approver` role in that realm. Directory administrators must complete their first console sign-in. Local reviewers must link their own directory account in the same realm. Use the reviewers' directory usernames when configuring the list.
3. Have a directory administrator populate the dedicated recipient attributes on the reviewers' directory objects. Use the Slack member ID in the configured workspace and the Teams user's Entra object ID in the configured tenant. Store a single value per attribute and keep it unique within the directory realm. Restrict directory write access so employees cannot change their own recipient attributes.

## Install the Slack app

In Slack's app management page, select **Create New App → From a manifest**, choose the reviewers' workspace, and import the following YAML. Install the app, then get the Bot User OAuth Token from **OAuth & Permissions**. Configure the token and workspace ID under `notifications.office.slack`. Reviewers can open **Password approvals → Messages** from Slack's app list to see their direct conversation with the bot. Slack sign-in uses a separate OIDC configuration. [Slack app manifests](https://docs.slack.dev/reference/app-manifest/) · [Slack sign-in](workplace-signin.md#set-up-slack)

```yaml
display_information:
  name: Password approvals
  description: Private alerts linking to your password management console
features:
  bot_user:
    display_name: Password approvals
  app_home:
    home_tab_enabled: false
    messages_tab_enabled: true
    messages_tab_read_only_enabled: true
oauth_config:
  scopes:
    bot:
      - chat:write
      - im:write
      - users:read
```

The bot verifies the workspace and member before opening a one-to-one conversation. The card uses a Slack link to open the console. The app works without event subscriptions or Interactivity. [Slack direct conversations](https://docs.slack.dev/reference/methods/conversations.open/) · [Posting Slack messages](https://docs.slack.dev/reference/methods/chat.postMessage/)

## Install the Teams app

Create or select a single-tenant Azure Bot and enable its Microsoft Teams channel. Configure its Microsoft App ID, tenant ID, and client secret under `notifications.office.teams`. Pass `--bot-id` when generating the Teams app package. If you maintain the manifest yourself, give the bot `personal` scope, set `isNotificationOnly`, and add the hostname from `oauth.home_url` to `validDomains`. Once reviewers install the app in their personal scope, they can open its chat to view approval cards. [Build the Teams personal app package](teams-app.md) · [Teams bot manifest fields](https://learn.microsoft.com/microsoft-365/extensibility/schema/root-bots) · [Teams proactive messages](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/conversations/send-proactive-messages) · [Teams card actions](https://learn.microsoft.com/en-us/microsoftteams/platform/task-modules-and-cards/cards/cards-actions)

## Enable and verify delivery

Merge the settings into the deployment YAML. Use top-level `notifications` if the deployment has no named realms. For named realms, configure the list, channels, and their credentials separately under `realms.<realm>.notifications`. You can list up to three reviewers per realm. Select Slack, Teams, or both. Set `channels` to an empty list to turn off approval alerts.

```yaml
notifications:
  approvals:
    channels: [slack, teams]
    reviewers: [helpdesk-reviewer]
  office:
    slack:
      recipient_attribute: officeSlackMemberId
      workspace_id: T0123456789
      bot_token: '${SSPP_SLACK_BOT_TOKEN}'
    teams:
      recipient_attribute: officeTeamsObjectId
      tenant_id: '11111111-1111-1111-1111-111111111111'
      app_id: '22222222-2222-2222-2222-222222222222'
      client_secret: '${SSPP_TEAMS_CLIENT_SECRET}'
```

`SSPP_NOTIFICATION_LANGUAGE` sets the card language. The console's interface language is set separately. Approval alerts operate independently of password operation notifications and expiry reminders.

Submit a request from a controlled employee account in a test realm. Verify that only eligible reviewers on that realm's list receive the card and that it contains no requester details. If you are signed out, sign in to the console, complete MFA, and reopen the card link. If the console has a different realm selected, switch to the request's realm. Verify that the link filters the console to the associated request. Submit any decision in the console.

The application attempts delivery after saving the approval request. It skips recipients whose directory identity, role, or individual recipient ID cannot be verified. If the platform is unavailable, the queue is full, or the request has already closed, reviewers can still handle active requests in the console. Alerts have no automatic retries. Resubmitting the same active request does not send another alert.
