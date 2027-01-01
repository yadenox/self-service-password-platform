# HTTP SMS gateway

[简体中文](../http-sms.md) · **English** · [Documentation](README.md)

Select the `http` provider to connect an existing enterprise HTTPS SMS gateway. The provider supports verification codes, standalone account recovery, password expiration reminders, and backup mobile number change notices. The application builds the SMS text for each use. Store numbers with their country codes in E.164 format, for example `+16505550101`. [SMS providers](providers.md#sms-providers) · [Reset and unlock policies](recovery.md) · [Expiration reminders](notifications.md)

## Prepare the deployment environment

Set the full HTTPS submission URL in the environment shared by the application and any notification workers. Use a hostname, optional port, and request path in the URL. Supply authentication settings separately. This example uses Bearer authentication and binds the token to the same submission URL.

```dotenv
SSPP_SMS_HTTP_ENDPOINT=https://sms.example.com/v1/messages
SSPP_SMS_HTTP_AUTH_MODE=bearer
SSPP_SMS_HTTP_AUTH_ENDPOINT=https://sms.example.com/v1/messages
SSPP_SMS_HTTP_AUTH_SECRET=replace-with-gateway-token
```

| `SSPP_SMS_HTTP_AUTH_MODE` | Credentials |
| --- | --- |
| `none` (default) | For gateways with separate access controls, such as a dedicated network. |
| `bearer` | Set `SSPP_SMS_HTTP_AUTH_SECRET` to the token. |
| `basic` | Set `SSPP_SMS_HTTP_AUTH_USERNAME` and `SSPP_SMS_HTTP_AUTH_SECRET` to the username and password. |
| `api_key` | Set `SSPP_SMS_HTTP_AUTH_SECRET` to the key. The application sends it in `X-API-Key`. |

When authentication is enabled, set `SSPP_SMS_HTTP_AUTH_ENDPOINT` to the full submission URL. To move to another gateway, provision credentials for the new destination and update the submission URL, authentication destination, and deployment secret together. Recreate the application and enabled scheduler containers after changing the deployment environment.

For a private gateway, set `SSPP_SMS_HTTP_ALLOW_PRIVATE=true` in the deployment environment and `sms.http.allow_private: true` in YAML. Private addresses are limited to RFC 1918 and IPv6 unique local addresses. The application environment must trust the gateway certificate. The application checks resolved addresses before connecting and verifies the certificate against the configured hostname. It rejects DNS results containing loopback, link-local, or blocked cloud infrastructure addresses. Each submission uses one HTTPS POST and evaluates the gateway's direct response.

## Map request and response fields

The example ships with the HTTP SMS plugin. If the plugin is installed, open `plugins/sms/http/config.yaml.example` from the source or Linux installation package root and merge its `sms` section into your application YAML. Keep the deployment variable references and set the request fields, encoding, and success criteria to match the gateway.

```yaml
sms:
  provider: http
  http:
    endpoint: '${SSPP_SMS_HTTP_ENDPOINT}'
    auth_mode: '${SSPP_SMS_HTTP_AUTH_MODE:none}'
    auth_endpoint: '${SSPP_SMS_HTTP_AUTH_ENDPOINT:}'
    auth_username: '${SSPP_SMS_HTTP_AUTH_USERNAME:}'
    auth_secret: '${SSPP_SMS_HTTP_AUTH_SECRET:}'
    format: json
    recipient_field: to
    message_field: message
    static_fields:
      source: sspp
    success_status: 200
    success_field: accepted
    success_value: 'true'
```

- Set `format` to `json` for a JSON object or `form` for URL-encoded form fields. Both use UTF-8.
- Use `recipient_field` and `message_field` for the recipient number and SMS text. The optional `code_field`, `kind_field`, `expires_at_field`, and `operation_field` carry the verification code, message type, password expiration time, and contact operation when applicable. Message types are `verification`, `upcoming`, `expired`, `test`, and `contact_notice`. Contact operations are `update` and `delete`.
- Use `static_fields` for fixed, nonsecret values the gateway needs. Values can be strings, integers, or booleans. Give fixed values and mapped fields distinct names.
- Set `success_status` to the 2xx status code the gateway returns on acceptance. The default also requires the JSON response field `accepted` to contain the boolean `true`. Use a dotted path such as `result.code` to match a nested field. Write `success_value` as a JSON scalar inside a YAML string. For example, `'0'` matches the number 0 and `'"OK"'` matches the string OK. If the gateway reports acceptance solely through a fixed HTTP status, set `success_field` to an empty string.

An accepted response means the gateway took the request. Check delivery on the gateway. For expiration reminders, the application records an unknown result when a timeout or incomplete response leaves acceptance uncertain.

## Enable SMS and check the configuration

Run `doctor` after configuring the deployment. Use `sms.enabled` for SMS verification in the existing authentication flow. Configure standalone recovery under `recovery.reset` and `recovery.unlock`, and expiration reminders under `notifications.expiry.sms`. Expiration reminders and backup mobile number change notices use built-in text. Verification codes use the current interface language, while other messages use the deployment's `SSPP_NOTIFICATION_LANGUAGE`.

When setting up SMS recovery in the wizard, set `SSPP_SMS_PROVIDER=http` and `SSPP_RECOVERY_SMS_ATTRIBUTE` along with the deployment variables. Use the corresponding scalar values when the gateway requires different mapping or success criteria, including `SSPP_SMS_HTTP_FORMAT`, `SSPP_SMS_HTTP_RECIPIENT_FIELD`, `SSPP_SMS_HTTP_MESSAGE_FIELD`, `SSPP_SMS_HTTP_SUCCESS_STATUS`, `SSPP_SMS_HTTP_SUCCESS_FIELD`, and `SSPP_SMS_HTTP_SUCCESS_VALUE`. If the gateway needs fixed payload fields, add `static_fields` to the exported YAML and run deployment preflight. [Initial setup wizard](setup.md) · [Deployment checks](doctor.md)
