# Configure AWS and Azure SMS

[简体中文](../cloud-sms.md) · **English** · [Documentation](README.md)

AWS End User Messaging SMS and Azure Communication Services SMS support additional SMS verification, standalone account recovery, password expiry reminders, and alerts about changes to backup mobile numbers. Select one provider for the deployment and enable the features you need. Use E.164 format for international numbers in the directory and backup contact settings, such as `+12065550128`.

## AWS End User Messaging SMS

1. In the AWS console, provision an SMS origination identity or select one you already have. Record its region and identity. You can use a phone number, sender ID, pool ID, or ARN. Use the full ARN for a resource shared by another account. Check registration requirements for the sender and destination countries or regions, and confirm production access. The AWS sandbox restricts sending to verified destinations and other supported test numbers. [Getting started with AWS SMS](https://docs.aws.amazon.com/sms-voice/latest/userguide/getting-started.html)
2. Grant the sending identity `sms-voice:SendTextMessage` and scope the policy to the actual origination resources where AWS supports it. Supply `region`, `origination_identity`, and `access_key_id`. Store `secret_access_key` in the deployment environment or its Configuration Center credential field. For temporary access keys beginning with `ASIA`, also supply `session_token` and rotate the credentials together before expiry. The adapter connects directly to the AWS SMS endpoint for the selected commercial or AWS GovCloud (US) region listed by the SDK. [IAM permissions](https://docs.aws.amazon.com/sms-voice/latest/userguide/security_iam_service-with-iam.html) · [Regions and endpoints](https://docs.aws.amazon.com/general/latest/gr/end-user-messaging.html)
3. For destinations that require additional values on each request, such as entity and template IDs for sender IDs in India, check whether your origination resource can send transactional messages directly. The adapter submits the general transactional fields of `SendTextMessage`. [SendTextMessage API](https://docs.aws.amazon.com/pinpoint/latest/apireference_smsvoicev2/API_SendTextMessage.html)

```yaml
sms:
  provider: aws
  aws:
    region: 'us-east-1'
    origination_identity: '+12065550129'
    access_key_id: '${SSPP_SMS_AWS_ACCESS_KEY_ID}'
    secret_access_key: '${SSPP_SMS_AWS_SECRET_ACCESS_KEY}'
    session_token: '${SSPP_SMS_AWS_SESSION_TOKEN:}'
```

## Azure Communication Services SMS

1. Prepare an SMS-capable Communication Services resource in Azure public cloud. Associate a provisioned phone number, short code, or registered sender ID with the resource. Check subscription eligibility, destination coverage, and any applicable sender registration. [Azure SMS quickstart](https://learn.microsoft.com/en-us/azure/communication-services/quickstarts/sms/send)
2. Set `resource_name` to the resource name. The application builds the endpoint `https://<resource_name>.communication.azure.com`. Set `sender` to the provisioned origination identity. Store the resource access key in `SSPP_SMS_AZURE_ACCESS_KEY` or enter it in the Configuration Center credential field. [Azure SMS Python client](https://learn.microsoft.com/en-us/python/api/azure-communication-sms/azure.communication.sms.smsclient)

```yaml
sms:
  provider: azure
  azure:
    resource_name: 'example-password-service'
    sender: '+12065550129'
    access_key: '${SSPP_SMS_AZURE_ACCESS_KEY}'
```

## Enable and verify delivery

1. Replace the example values with your origination resources. Select and validate the provider in Configuration Center, or update the deployment YAML and run preflight. The setup wizard can populate these fields from the corresponding `SSPP_SMS_AWS_*` or `SSPP_SMS_AZURE_*` environment variables. When changing the sending target, update its bound credentials at the same time. [First-time setup](setup.md) · [Configuration preflight](doctor.md)
2. Enable additional SMS verification, recovery, or expiry reminders as needed and check the directory mapping. The application writes the message body. Verification codes use the current interface language. Scheduled reminders and backup mobile alerts use the notification language setting. The provider's sending eligibility, limits, and local requirements apply. [Account recovery](recovery.md) · [Notifications](notifications.md)
3. Test enabled flows with a controlled account and test number. Complete verification with the received code, then review expiry test delivery and the notification record. The `sent` result means the provider accepted the request. Check the provider's records for final delivery. If the outcome is `unknown`, check the provider's records before resending.
