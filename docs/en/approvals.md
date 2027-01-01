# Approval for password resets and account unlocks

[简体中文](../approvals.md) · **English** · [Documentation](README.md)

You can require approval for password resets and account unlocks independently. An employee can submit a request after obtaining authorization for the operation through an external sign-in method or completing independent recovery verification. An employee directory session lets them check their own status and manage their security methods. External authentication still requires any configured follow-up verification. Independent recovery uses the combination of factors configured for the current operation. Employees enter the new password only on the form that carries out the reset. The directory must support the requested operation. [Independent recovery](recovery.md) · [Directory capabilities](directory.md#account-unlock-support)

## Enable approvals

[Enable the management console](console.md#enable-the-console-and-run-migrations) and run the database migrations. Grant the `approver` role in the current directory realm to the approver's directory account or to a group they belong to directly. Approvers who enter the console through the employee portal use their verified directory identity. Local approvers must link their own directory account separately. System administrators also need the `approver` role in the current realm and must use their own directory identity. The server checks the approver's role and directory identity when they submit a decision. Approvers cannot act on their own requests. [Configure approvers](console.md#configure-approvers)

```yaml
approvals:
  enabled: true
  operations: [reset, unlock]
  ttl_seconds: 900
  realms: [east, west]
```

Approvals are disabled by default. `operations` can contain `reset`, `unlock`, or both. Omit `realms` to cover all directory realms. To enable approvals for specific realms, list their configured names once each. Deployments without named directory realms can use `[default]`.

`ttl_seconds` accepts 60 to 3600 seconds and defaults to 900. The timer starts when the employee submits the request. The original expiration time still applies once the request is approved. If the account is still locked after a password reset and unlocking requires approval, submit a separate unlock request.

With file writing enabled, edit `approvals` in the form or YAML view, preview the diff, and apply and restart. Operators can also edit the deployment YAML directly. Deployments that retain database-managed configuration use the approval settings to save a draft, publish it, and restart. [File configuration](file-config.md) · [Legacy publishing](managed-config.md#edit-publish-and-apply-configuration)

If you disable approvals or remove a realm or operation from the policy, the affected operations follow the current self-service verification flow. Approvers can still view past requests, deny pending requests that have yet to expire, and revoke unexpired requests that are pending or approved. Approvers can approve a request and employees can use an existing approval only while the current policy requires approval and the directory supports the operation. If approvals are re-enabled, requests that are still valid can proceed under the current policy.

## Submit and review a request

1. The employee requests the operation from a page where they have authorization for it. If they request the same operation again, the page shows any existing pending or approved request.
2. The approver switches to the request's directory realm in the management console, opens **Approvals** (审批), and checks the operation and expiration time. The approver can approve or deny the request after a recent management console MFA check. Pending and approved requests can also be revoked while they are still valid.
3. The employee refreshes the page to check the request status. If local authorization has expired, they can reauthenticate through the original sign-in method or complete independent recovery again to use an approval that is still valid. Approval is bound to the directory realm, directory object, and operation. An account recreated under the same name requires a new request.
4. The employee completes the verification required by the page and submits the operation. The server rechecks the directory object and consumes the authorization and approval before attempting the directory write. An approval can be used for a single directory operation.

Employees can submit a new request after a denial, revocation, or expiration. If the outcome of a directory operation is uncertain, ask an administrator to check the directory audit log first. Revocation applies only to unused requests.

## API

| Endpoint | Purpose |
| --- | --- |
| `GET /api/approvals?operation=reset` | Use current reset authorization to retrieve your latest reset request. For an unlock request, use `operation=unlock` with the corresponding unlock authorization. |
| `POST /api/approvals` | Submit `username`, `code`, and `operation` as form fields to create a request. `code` is the current local credential shown on the page. |
| `POST /api/password/reset` and `POST /api/account/unlock` | Submit the original form fields. If the operation requires approval, also include the approved record's `approval_id`. |

`data.approval` contains `id`, `operation`, `status`, and `expires_at`. The field is `null` before any request has been submitted. Possible statuses are `pending`, `approved`, `denied`, `revoked`, `expired`, and `consumed`. The API returns `APPROVAL_NOT_REQUIRED` for realms or operations that do not require approval and `DIRECTORY_OPERATION_UNSUPPORTED` if the directory lacks support for the operation. Browser submissions must pass CSRF validation.

If the operation endpoint returns `APPROVAL_REQUIRED`, check the approval status first. When it returns `data.authorization_consumed: true`, reauthenticate before attempting the operation again. `FACTORS_NOT_VERIFIED` lists the verification methods still required. Request creation, approval, and consumption generate audit events that can be correlated by directory realm and account digest. [Approval record retention and cleanup](audit.md#purge-expired-records)
