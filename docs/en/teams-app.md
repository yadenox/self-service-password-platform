# Deploy the Microsoft Teams employee app

[简体中文](../teams-app.md) · **English** · [Documentation](README.md)

The Teams personal tab links to the employee service center. Employees choose **Open in browser**, sign in through Microsoft Entra ID, and manage their accounts in the browser. The browser or Microsoft Entra ID may reuse an existing sign-in session. Your organization's policy determines when users must verify again. The Teams tab serves as a launcher. Sign-in and account operations run in a top-level browser window. [Teams tab requirements](https://learn.microsoft.com/en-us/microsoftteams/platform/tabs/how-to/tab-requirements)

## Prepare the entry point

1. Set up the `entra` employee entry point using [Microsoft Entra ID](oidc.md#microsoft-entra-id). Register the full HTTPS callback and bind authorized employees to a dedicated directory attribute. Verify sign-in in a regular browser first.
2. From the network where employees will use Teams, open `https://pwd.example.com/integrations/teams/`. For multiple directory realms, add `?realm=employees`, where `employees` is the key for a realm with `entra` enabled. Confirm that the link opens Entra sign-in. The Teams client must also be able to reach the launcher and trust the site's HTTPS certificate.
3. Check that the reverse proxy preserves the application's `Content-Security-Policy` for the launcher. If the proxy adds `X-Frame-Options: DENY` or a more restrictive `frame-ancestors` to every response, adjust those extra headers only for `/integrations/teams/`. Keep the existing frame protection on sign-in, callbacks, the management console, and other application paths. [Teams tab content pages](https://learn.microsoft.com/en-us/microsoftteams/platform/tabs/how-to/create-tab-pages/content-page?tabs=teamsjs-v2)

## Build and install the app package

Run the command from the project or Linux installation package root. Keep the same `--app-id` for an existing Teams app. For updates, increase `--version` and choose a new output file. Replace the example domains, developer name, and policy links with your organization's values.

```bash
# Build a Teams personal app ZIP for the organization app catalog.
python3 deploy/teams/build_app.py \
  --origin https://pwd.example.com \
  --app-id 11111111-1111-4111-8111-111111111111 \
  --developer-name 'Example IT' \
  --privacy-url https://example.com/privacy \
  --terms-url https://example.com/terms \
  --output ./sspp-teams.zip
```

For a multi-realm deployment, add `--realm employees`. Catalog text is in English by default. Add `--language zh-hans` for a Chinese package. The ZIP contains `manifest.json`, a color icon, and an outline icon. Configure the authorization callback and application secret on the server. Upload the ZIP to the organization's Teams app catalog and make the personal app available to a test group first. A test account with permission to upload custom apps can also install it from **Apps → Manage your apps → Upload an app**. [Teams app package](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/build-and-test/apps-package) · [Upload a custom app](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/deploy-and-publish/apps-upload)

## Include personal notifications or approval links

If you configured the `teams` notification channel, add `--bot-id <Bot App ID>` using the Microsoft App ID of the Azure Bot configured for that channel. Each employee must install this app with the notification bot in personal scope to receive personal messages. Configure the Entra web client for employee sign-in and the notification bot credentials separately. [Teams notification channel](global-channels.md#microsoft-teams) · [Installation for proactive messages](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/bots/bot-conversations/bots-conv-proactive)

Approval reminders link to the management console. Users need approval permissions for the relevant directory realm and must sign in to the management console with multifactor authentication. If the link first opens a sign-in page, complete sign-in, switch to the correct directory realm, and open the same link again. Approve or reject requests in the management console. [Approvals](approvals.md)

## Verify the installation

1. Open the personal app in Teams with an authorized test employee. The tab shows the launcher. The link opens the site in a browser and starts the organization's Entra sign-in. If Teams policy blocks the button, use the tab's option to open in a browser. [Teams permissions for external links](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/device-capabilities/native-device-permissions)
2. After sign-in, confirm that the service center shows the expected directory realm and account. Verify that an unassigned or unmapped test account cannot sign in. The organization's Entra policy governs sign-in and session reuse.
3. For a package with the personal bot, verify one test message with an approved account. If approval reminders are enabled, check the approval card link and permission result before expanding installation. [Notification Center](notifications.md)
