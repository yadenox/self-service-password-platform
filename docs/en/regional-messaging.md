# Personal notifications in regional workplace apps

**English** · [简体中文](../regional-messaging.md) · [Documentation](README.md)

Use LINE WORKS, Mattermost, Webex, or WhatsApp Business to notify employees of account operations and password expiry. These channels send only to an individual. Passwords, verification codes, recovery codes, and application credentials belong in their existing secure flows.

## LINE WORKS

1. In the LINE WORKS Developer Console, create a client app with `bot` and `user.read` scopes. Create its service account and download the RSA private key. Keep the client secret and private key in the deployment's secret store. Supply the downloaded PEM as a single-line Base64 value in `private_key_b64`. [Service account authentication](https://developers.worksmobile.com/en/docs/auth-jwt)
2. Register a bot and make it available to the intended people in the LINE WORKS Admin console. Record the bot ID and the domain ID as integers. If bot use is restricted to selected members, include the test account. [Bot overview](https://developers.worksmobile.com/en/docs/bot) · [Bot domains](https://developers.worksmobile.com/en/docs/bot-domain-list)
3. Set the directory attribute to the employee's LINE WORKS `userId`, such as the ID returned by the member API. The service checks the member's domain and status, confirms the bot is registered in that domain, and uses the Bot API's user-specific message endpoint. [Get a member](https://developers.worksmobile.com/en/docs/user-get) · [Send to a user](https://developers.worksmobile.com/en/docs/bot-user-message-send)

The token request goes to `auth.worksmobile.com`. Membership lookup and message delivery go to `www.worksapis.com`.

## Mattermost

1. Enable bot accounts on the trusted Mattermost server and create a dedicated bot with the member role. Add it to the same team as the recipients. Keep its access token with the ID the server returns for that bot user and the target team ID. [Bot accounts](https://docs.mattermost.com/developer/bot-accounts) · [Get a team member](https://docs.mattermost.com/api/reference/get-team-member)
2. Supply the server's fixed HTTPS site URL and its CA trust chain. A deployment that serves Mattermost under a subpath can include that subpath in the site URL. The application uses standard TLS certificate and hostname checks and sends the token only to this configured endpoint. [Mattermost API](https://docs.mattermost.com/api/reference/mattermost-api)
3. Populate the directory with the employee's Mattermost user ID from that server. The application checks both accounts' team membership and verifies that the direct channel contains exactly the bot and employee before posting. [Create a direct message channel](https://docs.mattermost.com/api/reference/create-direct-channel) · [Direct message channels](https://docs.mattermost.com/collaborate/channel-types#direct-message-channels)

## Webex

1. Create a dedicated Webex bot. Record its bot token and Person ID. The bot can read its own identity through `GET /v1/people/me` on `webexapis.com`. Record the `orgId` from an employee account in the target organization. [Webex bots](https://developer.webex.com/messaging/docs/bots) · [Webex People API](https://developer.webex.com/messaging/docs/api/v1/people)
2. Populate the directory with each employee's Webex Person ID. The employee lookup must return a person in the configured organization. SSPP sends with `toPersonId`, so the destination is the bot's direct conversation with that employee. [Get Person Details](https://developer.webex.com/messaging/docs/api/v1/people/get-person-details) · [Create a Message](https://developer.webex.com/messaging/docs/api/v1/messages/create-a-message)

## WhatsApp Business

1. Register the sending number under a WhatsApp Business Account (WABA). Assign the account to a dedicated system user and issue a token with `whatsapp_business_management` and `whatsapp_business_messaging`. Record the WABA ID and the sending Phone Number ID from WhatsApp Manager as separate values. The API version must be supported for the account. [WhatsApp Business Platform](https://developers.facebook.com/documentation/business-messaging/whatsapp/overview) · [WhatsApp Business Management API](https://developers.facebook.com/docs/whatsapp/business-management-api/guides)
2. Obtain each recipient's opt-in and populate a dedicated directory attribute with their exact WhatsApp number in E.164 format, for example `+12025550123`. Remove the value if they opt out. Confirm each number belongs to the expected employee before enabling the channel. [WhatsApp Business Messaging Policy](https://business.whatsapp.com/policy)
3. In WhatsApp Manager, submit a Utility template for each notice you intend to send. Use an approved name and language with a static body and, if needed, a static text header or footer. Choose text appropriate to the event. Use `operation` for account operations, `security` for verification method changes, `expiry` for upcoming expiry, `expired` for an expired password, and `test` for a controlled test. A notice without its own template configuration is skipped. [Template fundamentals](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/overview)

Before sending via `graph.facebook.com`, the application checks that the sender belongs to the configured WABA and that the selected template is approved in the Utility category. The request targets one individual and includes only that template's name and language. Any date, wording, button, or dynamic content outside the approved static template is omitted. Use the template to direct the employee to the known self-service portal. [Template API](https://developers.facebook.com/docs/graph-api/reference/whats-app-business-account/message_templates) · [Messages API](https://developers.facebook.com/documentation/business-messaging/whatsapp/reference/whatsapp-business-phone-number/message-api)

## Configuration and verification

Merge only the channel blocks you use. The identifiers below are examples. Create a dedicated LDAP attribute for each provider and limit writes to directory administrators or a controlled synchronization job. The application reads one value from the employee's directory record. It skips absent, invalid, or multi-valued attributes.

```yaml
notifications:
  office:
    lineworks:
      recipient_attribute: 'officeLineWorksUserId'
      domain_id: 10000001
      bot_id: 2000001
      client_id: 'example-client'
      service_account: 'notices@example.invalid'
      client_secret: '${SSPP_LINEWORKS_NOTICE_CLIENT_SECRET}'
      private_key_b64: '${SSPP_LINEWORKS_NOTICE_KEY_B64}'
    mattermost:
      recipient_attribute: 'officeMattermostUserId'
      server_url: 'https://mattermost.example.invalid'
      team_id: 'aaaaaaaaaaaaaaaaaaaaaaaaaa'
      bot_user_id: 'bbbbbbbbbbbbbbbbbbbbbbbbbb'
      bot_token: '${SSPP_MATTERMOST_BOT_TOKEN}'
    webex:
      recipient_attribute: 'officeWebexPersonId'
      org_id: 'example-webex-organization-id'
      bot_person_id: 'example-webex-bot-person-id'
      bot_token: '${SSPP_WEBEX_BOT_TOKEN}'
    whatsapp:
      recipient_attribute: 'officeWhatsAppNumber'
      waba_id: '100000000000001'
      phone_number_id: '100000000000002'
      api_version: 'v27.0'
      access_token: '${SSPP_WHATSAPP_NOTICE_ACCESS_TOKEN}'
      templates:
        operation: {name: ssp_account_operation, language: en_US}
        security: {name: ssp_verification_method_changed, language: en_US}
        expiry: {name: ssp_password_expiring, language: en_US}
        expired: {name: ssp_password_expired, language: en_US}
        test: {name: ssp_notification_test, language: en_US}
    operations:
      enabled: true
    expiry:
      enabled: true
```

- For multiple directory realms, place each channel's settings under `realms.<realm>.notifications.office`. Leave the operation and expiry switches under `notifications.office`. These switches enable the corresponding notices for all configured office channels. Clearing a channel's `recipient_attribute` disables it in that realm.
- Supply secrets to the application and notification workers through the environment or the Configuration Center's credential editor. When changing providers' endpoints, organizations, or applications, update the bound credentials in the same change and recheck the directory mappings. [Native file mode](file-config.md) · [Managed configuration](managed-config.md)
- Add the selected channel ID to an authorized entry in `notifications.testing.accounts`, then send a controlled message from the notification center. Confirm it reaches the intended person's direct conversation. Preview recipients and channels before enabling scheduled reminders. [Notification center and delivery records](notifications.md#notification-center-and-delivery-records)

The application records API acceptance separately from actual delivery. A send timeout, an incomplete acknowledgement, or a WhatsApp hold or pause can leave the outcome unknown. Check the provider's delivery status before sending again. [Operations and verification](notifications.md)
