# Twilio SMS

Twilio sends verification codes, account recovery codes, password-expiry reminders, and notices when a recovery mobile number changes.

Create a Messaging Service and add an SMS sender for the destinations you intend to reach. Use the Account SID, Messaging Service SID, and API key from the same Twilio account. Supply the API key secret through the deployment environment. Merge [the configuration example](config.yaml.example) into the application configuration, then enable the SMS flows you want to use.

Use E.164 numbers with the country code, such as `+12065550128`. The application authenticates against `https://api.twilio.com` and sends through the configured Messaging Service. The management console keeps the API key secret write-only and requires a new secret when any bound SID changes.

See the [account recovery guide](../../../docs/en/recovery.md#send-sms-verification-codes-with-twilio) and the [plugin guide](../../../docs/en/plugins.md).
