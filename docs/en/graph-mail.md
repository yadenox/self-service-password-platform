# Microsoft Graph email

[简体中文](../graph-mail.md) · **English** · [Documentation](README.md)

For Microsoft 365 public cloud deployments, Microsoft Graph can send email from a dedicated Exchange Online mailbox. Verification codes, account notifications, administrator test messages, and password expiry reminders use that mailbox. Recipient policies remain scoped to their directory realms. SMTP is the default transport. [Account recovery](recovery.md) · [Notifications and reminders](notifications.md)

## 1. Limit the application to one mailbox

1. Register a dedicated single-tenant application in Microsoft Entra ID. Record the directory (tenant) ID, application (client) ID, and service principal object ID from **Enterprise applications**. Create a client secret and save its value. Provision an Exchange Online sender mailbox and record its user principal name (UPN). Client credentials allow the service to authenticate without an employee signing in. [Microsoft Graph application authentication](https://learn.microsoft.com/en-us/graph/auth-v2-service)
2. Create a mail-enabled security group in Exchange Online with only that mailbox as a direct member. Use Exchange Online PowerShell to assign `Application Mail.Send` to the service principal within the scope of that group. Replace the example values and reuse the Exchange service principal record if it already exists. [Exchange Online Application RBAC](https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac)

   ```powershell
   # In a connected Exchange Online session, select the dedicated application and sender group.
   $appId = '<application client ID>'
   $principalId = '<enterprise application service principal object ID>'
   $groupDn = (Get-Group -Identity 'SSPP Graph Senders').DistinguishedName

   # Grant application send permission to direct members of the group.
   New-ManagementScope -Name 'SSPP Graph Mailbox' -RecipientRestrictionFilter "MemberOfGroup -eq '$groupDn'"
   New-ServicePrincipal -AppId $appId -ObjectId $principalId -DisplayName 'SSPP Graph Mail'
   New-ManagementRoleAssignment -App $principalId -Role 'Application Mail.Send' -CustomResourceScope 'SSPP Graph Mailbox'

   # Check that the sender is in scope and a different employee mailbox is outside it.
   Test-ServicePrincipalAuthorization -Identity $principalId -Resource 'passwords@example.com'
   Test-ServicePrincipalAuthorization -Identity $principalId -Resource 'other-employee@example.com'
   ```

3. Check Entra separately for an organization-wide `Mail.Send` application grant. Entra grants are additive with Exchange Application RBAC and can bypass the mailbox restriction. The Exchange test command checks the RBAC scope. [How application grants combine](https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac#faq)

## 2. Configure the application and notification jobs

Set the variables in the restricted deployment environment used by the web application and notification jobs. For source Compose deployments, use the project root `.env`. For Linux packages, use `config/.env` in the installation directory. For a direct systemd deployment, use the service environment file. Supply the client secret through `SSPP_GRAPH_CLIENT_SECRET` and limit read access to that file. [Docker Compose deployment](deployment.md) · [Linux installation package](linux-install.md)

```dotenv
SSPP_EMAIL_BACKEND=graph
SSPP_GRAPH_TENANT_ID=<directory tenant GUID>
SSPP_GRAPH_CLIENT_ID=<application client GUID>
SSPP_GRAPH_SENDER=passwords@example.com
SSPP_GRAPH_CLIENT_SECRET=
```

Set `SSPP_GRAPH_SENDER` to the UPN of a dedicated mailbox whose primary SMTP address matches its UPN. Graph saves sent messages in that mailbox. The application connects over HTTPS to `login.microsoftonline.com` and `graph.microsoft.com`. Allow outbound TCP 443 to those hosts. Graph requires a production deployment with `app.debug` and `mock.enabled` disabled. SMTP server and sender changes in the console apply when you select SMTP. Manage Graph credentials and the sender mailbox in the restricted deployment environment. [Microsoft Graph sendMail](https://learn.microsoft.com/en-us/graph/api/user-sendmail?view=graph-rest-1.0)

To enable email recovery, add `email` to `recovery.reset` or `recovery.unlock` in the application YAML and specify a managed directory attribute in `recovery.directory.email_attribute`. You can switch transports while keeping your recipient, notification, and expiry settings. Recreate the Compose application and scheduler containers, or restart the corresponding systemd services, to load the new environment. To return to SMTP, set `SSPP_EMAIL_BACKEND=smtp` or remove the variable, check `notifications.email`, and restart the services. [Recovery and unlock policies](recovery.md) · [Email notification settings](notifications.md#email)

## 3. Validate and send a test message

Run `python manage.py doctor` in the application deployment environment for offline configuration validation. In the Notification Center, select a registered test account, verify the realm and masked recipient, and confirm a test send. Check the sender and contents in the test mailbox, then exercise email recovery with the test account. If expiry reminders are enabled, preview them and review the directory scope before scheduling live sends. Repeat the checks when you rotate the client secret or change the sender. [Deployment checks](doctor.md) · [Test sends and scheduling](notifications.md)

Graph's `202 Accepted` confirms submission. Confirm delivery in the recipient's mailbox or through Exchange message trace. The application retries a brief throttling response once, observing `Retry-After`. A longer delay ends the current attempt. When a submission times out or its outcome is uncertain, the application avoids an immediate duplicate. Check message trace before attempting a resend. [sendMail response](https://learn.microsoft.com/en-us/graph/api/user-sendmail?view=graph-rest-1.0#response) · [Graph throttling](https://learn.microsoft.com/en-us/graph/throttling)
