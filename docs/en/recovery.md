# Standalone account recovery

[简体中文](../recovery.md) · **English** · [Documentation](README.md)

Employees who forget their passwords can start a reset at `/forgotPassword`. Employees with a locked account can start an unlock at `/recover?operation=unlock`. Each operation has its own verification requirements. Employees can start recovery without signing in to the directory or an external identity provider. They must complete the verification required for the operation in their directory realm.

## Configure a recovery policy

`recovery.reset` and `recovery.unlock` both default to `[]`, which disables standalone recovery for the corresponding operation. A flat list requires every listed factor. A nested list offers alternative combinations. Employees must complete every factor in one combination. In single-realm deployments, configure the top-level `recovery`. To set a policy for a specific realm, use `realms.<realm>.recovery`. A realm policy overrides the entire top-level `recovery` policy. [Multiple Directory Realms](realms.md)

```yaml
recovery:
  reset: [email, totp]
  unlock:
    - [email, totp]
    - [email, recovery_code]
  allow_personal_contacts: false
  directory:
    email_attribute: mail
    sms_attribute: mobile
```

In this example, password reset requires an email verification code and a time-based one-time password (TOTP). Unlock requires an email verification code along with either a TOTP or a personal recovery code. Before enabling the policy, configure the selected channels and have employees enroll the required factors while they can still sign in.

| Verification method | Configuration and prerequisites |
| --- | --- |
| `email` | Configure SMTP under `notifications.email`. The directory email address comes from `recovery.directory.email_attribute`. The service account must be able to read a single valid address that is unique to the employee. [SMTP Configuration](notifications.md#email) |
| `sms` | The directory number comes from `recovery.directory.sms_attribute`. With Alibaba Cloud, Tencent Cloud, or Huawei Cloud, configure the provider credentials and verification templates. Use 11-digit mainland China mobile numbers with an optional `+86` or `86` prefix. With Twilio, configure the service below and use E.164 numbers with an explicit country code. [SMS Providers](providers.md#sms-providers) |
| `totp` | Enable the management database, set `mfa.totp.fernet_key`, and have employees enroll an authenticator in advance. [Time-Based One-Time Passwords](factors.md#enable-time-based-one-time-passwords) |
| `recovery_code` | Enable the management database and run the migrations. Employees must generate and securely store personal recovery codes from the security center in advance. [Personal Recovery Codes](factors.md#personal-recovery-codes) |
| `passkey` | Enable the management database, run the migrations, and configure a public HTTPS origin with a domain name. Employees must register a passkey in a supported browser or device in advance. [Passkey](factors.md#passkey) |

Recovery messages use the site's SMTP or SMS configuration. `mfa.email.enabled` and `sms.enabled` control additional verification after external authentication. Standalone recovery follows the combinations in `recovery`. Recovery codes sent by email or SMS contain six digits. They expire after at most five minutes and cannot outlast the current challenge. Verification allows up to five attempts per code. For the same recipient in the same directory realm, sends must be at least 60 seconds apart, with a maximum of 10 per day.

Email and SMS recovery first look for organization-managed directory attributes that employees cannot edit. Each attribute must be single-valued and unique within the current directory search scope. Verification fails if the directory returns multiple or duplicate values, or if the target changes. In an AD realm, if the attribute is unset or empty, recovery can use the employee's previously verified personal contact details when `recovery.allow_personal_contacts` is enabled and the management database and encryption key are configured. OpenLDAP standalone email or SMS recovery uses administrator-maintained directory attributes. [Personal Contact Details](factors.md#personal-contact-details)

## Send SMS verification codes with Twilio

In Twilio, create a Messaging Service, add an SMS sender to its Sender Pool, and confirm that sending is enabled for your destinations. Use the Account SID, Messaging Service SID, and an API key with permission to send SMS from that account. The application connects to Twilio's default endpoint at `https://api.twilio.com` and authenticates with the API Key SID and Secret. [Messaging Services](https://www.twilio.com/docs/messaging/services) · [SMS Geo Permissions](https://www.twilio.com/docs/messaging/guides/sms-geo-permissions) · [API Authentication](https://www.twilio.com/docs/usage/requests-to-twilio#authentication)

Set the deployment environment variables and select `twilio` in the main configuration. This example enables password reset by SMS. Set `sms.enabled` to `true` if you also want an SMS verification step after external authentication.

```yaml
sms:
  provider: twilio
  enabled: false
  twilio:
    account_sid: '${SSPP_SMS_TWILIO_ACCOUNT_SID}'
    api_key_sid: '${SSPP_SMS_TWILIO_API_KEY_SID}'
    api_key_secret: '${SSPP_SMS_TWILIO_API_KEY_SECRET}'
    messaging_service_sid: '${SSPP_SMS_TWILIO_MESSAGING_SERVICE_SID}'

recovery:
  reset: [sms]
  allow_personal_contacts: false
  directory:
    sms_attribute: mobile
```

Store numbers from the directory or trusted external authentication sources in E.164 format, for example `+12025550123`. The application removes spaces and hyphens and requires the leading `+` and country code. Before switching providers, check that each number is unique within the directory search scope. [E.164 Phone Numbers](https://www.twilio.com/docs/glossary/what-e164)

Twilio also sends reminders before and after password expiry. Enable `notifications.expiry.sms.enabled`, set `notifications.expiry.sms.mobile_attribute`, and configure the expiry scan scope and test accounts. If an AD realm allows personal recovery numbers, changing or removing a number sends a notice to the old number. Expiry reminders, administrator test messages, and notices to the old number use built-in text in the language set by `SSPP_NOTIFICATION_LANGUAGE`. Verification codes use the language of the current request. [Expiry SMS Configuration](notifications.md#sms-before-and-after-expiry) · [Personal Contact Details](factors.md#personal-contact-details) · [Twilio Messages API](https://www.twilio.com/docs/messaging/api/message-resource#create-a-message-resource)

## Employee workflow and approvals

1. Select the operation and directory realm, then enter your directory account. The page keeps the account's existence and the verification code recipient private. If the realm offers a workplace platform sign-in, you can also use that external authentication flow.
2. Select an available verification method and complete the required checks. The recovery challenge is tied to your current browser, directory realm, directory object, and operation. If the challenge expires, start again.
3. After verification, continue to the reset or unlock page. If the operation requires approval, wait for approval before proceeding. Standalone recovery verifies you under the current recovery policy, so you can submit the operation without repeating the additional verification used with external authentication. [Approvals](approvals.md)
4. After the reset, use your new password. If your account is still locked after a standalone recovery reset, start a separate unlock. Unlocking your account leaves your password unchanged.

If you cannot complete verification, go to `/help` for support. If the result is unknown, ask an administrator to check the directory state and audit logs before taking further action. [Responding to Unexpected Operations](../../SECURITY.en.md#respond-to-unexpected-operations)
