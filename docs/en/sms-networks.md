# Configure International SMS Providers

[简体中文](../sms-networks.md) · **English** · [Documentation](README.md)

Vonage, Infobip, Sinch, and Bird support verification codes, standalone account recovery, reminders before and after password expiry, and notices to a previous backup mobile number. Select one provider in `sms.provider` and use E.164 recipient numbers with a country calling code, such as `+442079460123`.

## Configure a Provider

Set up a sending number or sender ID approved for your destinations in the provider's dashboard. Merge the relevant YAML example into your deployment configuration and store secrets in a protected deployment environment file. Examples ship only for installed plugins. The paths below are relative to the source or Linux installation package root.

- Vonage `plugins/sms/vonage/config.yaml.example`
- Infobip `plugins/sms/infobip/config.yaml.example`
- Sinch `plugins/sms/sinch/config.yaml.example`
- Bird `plugins/sms/bird/config.yaml.example`

| `sms.provider` | Fields under `sms.<provider>` | Send API |
| --- | --- | --- |
| `vonage` | Set `sender`, `api_key`, and `api_secret`. The optional `region` is `global` (default), `eu`, `us`, or `ap`. | [Vonage Messages API](https://developer.vonage.com/en/api/messages) |
| `infobip` | Set `sender`, `api_key`, and `api_host`. Enter the bare hostname assigned to your account, such as `example.api.infobip.com` or `example.api-us.infobip.com`. The API key needs permission to send SMS. | [Infobip SMS quickstart](https://www.infobip.com/docs/developer-resources/quickstart) |
| `sinch` | Set `project_id`, `app_id`, `sender`, `key_id`, and `key_secret`. Enable the SMS channel in your Conversation API app. Both must match `region`, which is `us` (default), `eu`, or `br`. The application exchanges the key for an access token before sending through the SMS channel. | [Sinch Conversation API SMS quickstart](https://developers.sinch.com/docs/conversation/getting-started) |
| `bird` | Set `sender` and `api_key`. Use a `bk_us1_` or `bk_eu1_` API key with SMS write access and set `region` to the matching `us1` (default) or `eu1`. | [Sending SMS with Bird](https://bird.com/docs/guides/sms/sending-sms) |

This example selects Vonage and enables SMS verification for the existing authentication flow. Replace `sender` with your approved sender.

```yaml
sms:
  provider: vonage
  enabled: true
  vonage:
    sender: 'ITService'
    api_key: '${SSPP_SMS_VONAGE_API_KEY}'
    api_secret: '${SSPP_SMS_VONAGE_API_SECRET}'
```

## Enable and Verify Delivery

1. The existing authentication flow uses `sms.mobile_mapping` to resolve numbers. To enable standalone recovery, add `sms` to the relevant recovery policy and configure `recovery.directory.sms_attribute` or use a verified personal contact method. [Standalone recovery](recovery.md)
2. For password expiry reminders, set `notifications.expiry.base_dn`, enable `notifications.expiry.sms.enabled`, and set `notifications.expiry.sms.mobile_attribute` to an attribute managed by directory administrators. The application supplies the text for upcoming and past expiry, test sends, and notices to a previous backup mobile number. These four adapters run with the corresponding provider template IDs omitted. Verification codes use the current request language, and `SSPP_NOTIFICATION_LANGUAGE` controls the notification language. [Expiry reminders and test sends](notifications.md)
3. Reload the deployment environment by recreating the application and scheduler processes. Check verification or recovery with an approved test account first. Once expiry reminders are enabled, run a dry run for each realm and check the candidate counts before using the Notification Center to send to a registered test account. The application records provider acceptance. Check delivery in the provider's dashboard.
