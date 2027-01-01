# Employee portal and security center

[简体中文](../employee.md) · **English** · [Documentation](README.md)

Open the Account Self-Service home page at `/` to change your password, reset a forgotten password, unlock your account, or open the security center. To sign in with your work account and current password, open `/login`. If your organization has enabled single sign-on (SSO), select the SSO button to continue. To use a password, select **Work Account Sign-in** (企业账号登录) under **Other Sign-in Methods** (其他登录方式). If that option is missing, use the sign-in method your organization provides. To sign in with WeCom, Feishu, or DingTalk, open the app from the workspace in that platform's client. If your organization has multiple directory realms, select your organization when prompted.

After you sign in, the employee service center at `/serviceCenter` shows your account's lock status and password expiration time. Check the account shown before choosing an operation. If the directory cannot confirm the status, the page shows **Temporarily unavailable**. If the page indicates that it is using a read-only replica, the status may be slightly out of date.

Select your account name in the upper-right corner to open **Personal Security Center** (个人安全中心) or **Activity History** (操作记录), switch accounts, or sign out. **Switch Account** (切换账号) lists the sign-in methods available in your current browser or client. When you sign in with a workplace platform account from the corresponding client, the menu shows **Sign Out** (退出) and hides **Switch Account** by default. To use a different account on that platform, switch accounts in the client and reopen the service. [Branding and Appearance](branding.md#control-account-details-and-session-actions)

If your organization grants your account an administrative role, the account menu also shows **Management Console** (管理控制台). Access requires separate multi-factor authentication. When you verify your identity through standalone recovery, the session only allows you to finish the current password reset or account unlock. Personal Security Center, Activity History, Switch Account, and Management Console are unavailable in that session. [Management Console Sign-in](console.md#activate-and-recover-administrator-sign-in)

![Account menu for an employee with an administrative role](screenshot/account-menu.png)

## Choose an account operation

| Situation | What to do |
| --- | --- |
| You know your current password | Open `/changePassword`. Confirm your organization when prompted, then enter your current and new passwords. |
| You forgot your password | Open `/forgotPassword`. Follow the prompts to verify your identity, then reset your password. If the account is still locked after a standalone recovery reset, unlock it separately. |
| Your account is locked after repeated incorrect passwords | Select **Unlock Account** (账号解锁), confirm the displayed organization, then verify your identity. Continue using your current password after unlocking the account. |

If you signed in through WeCom, Feishu, DingTalk, or SSO and the page reports **Account unlocked** or **Account is not locked**, you can still view your account status and activity history until the original session expires. Unlocking your account and viewing pages leave that expiration time unchanged.

If you then select **Reset Password** (重置密码), the application verifies your identity again with the original sign-in provider. The provider may ask you to confirm. Use the same account and follow the reset page prompts to complete verification and any required approval. Use a fresh verification code for the reset. If the page tells you SMS requests are too frequent, wait for the countdown before trying again.

Standalone recovery verification through **Forgot Password** or **Unlock Account** applies only to the current operation. A successful password change or reset ends the employee session in the current browser.

The employee portal displays the operations allowed by your organization's directory capabilities and recovery policy. If self-service unlock is unavailable for your organization, contact the IT help desk through `/help`. The unlock verification page keeps the directory realm you selected, including for organizations that offer web verification only.

If the operation requires approval, complete standalone recovery verification or obtain operation authorization through an enabled external provider before selecting **Request Approval** (申请审批). After approval, reopen the operation page, refresh the status, and follow the prompts. If your operation authorization expires, verify your identity again and continue with the existing approval while it is valid. If the approval expires, submit a new request. [Password Operation Approvals](approvals.md)

If standalone recovery is unavailable in your directory realm or you cannot complete any verification combination, go to `/help` for support. You can still sign in to that realm through any enabled workplace platform. [Recovery Channels and Policy](recovery.md)

### Recover your account in a workplace app

The screenshots and recording use simulated identities in a local test environment. [Watch the workplace app recovery demo](screenshot/workplace-demo.mp4)

**Reset a password in WeCom.** Open the app from the WeCom workspace and check the account shown in the service center. Select **Reset password**, verify your identity, and choose a new password.

<a href="screenshot/workplace-mobile.png"><img src="screenshot/workplace-mobile.png" alt="Employee service center in the local WeCom simulation" width="300"></a>

**Unlock an account in Feishu.** Open the app from the Feishu workspace. If the service center shows **Locked**, select **Unlock account** and verify your identity. After unlocking the account, use your current password.

<a href="screenshot/feishu-mobile.png"><img src="screenshot/feishu-mobile.png" alt="Locked account status in the local Feishu simulation" width="300"></a>

## Manage personal security methods

Open `/security` to see which security methods your deployment offers. Set up the methods you need while you can still sign in, so you can use them to verify your identity later. Depending on your configuration, the page can offer personal email, mobile phone, one-time authenticator codes, recovery codes, or passkeys.

Under **Authenticator**, enter your current directory password and select **Generate Setup Key**. Scan the QR code. If you use the same device, you can open the authenticator app directly or add the key manually. Enter the current six-digit code to finish enrollment. The QR code, link, and setup key appear only during this setup. [Enroll an Authenticator](factors.md#enroll-an-authenticator)

When changing devices, use your current directory password and a code from the original authenticator to remove it, then enroll the new device. If you lose your device and your directory realm offers personal recovery codes, select **Can't use your authenticator?** and enter your current directory password and a saved personal recovery code. The code expires after successful removal. If you cannot use your authenticator or a personal recovery code, contact an administrator to verify your identity. [Remove or Recover an Authenticator](factors.md#remove-or-recover-an-authenticator)

The security center displays **Backup Recovery Codes** only when you generate them. Follow the prompts to store them securely. If you have enrolled an authenticator, generating a new set also requires a current authenticator code. [Personal Recovery Codes](factors.md#personal-recovery-codes)

If your organization has enabled notifications for changes to security methods, you may receive an alert by work email or through a workplace app when a method is enrolled, removed, or updated. Contact the IT help desk if you did not make the change.

## View Activity History

Open `/history` to view recent activity associated with your directory account in the current directory realm. The management database supplies these records.

## Troubleshoot an operation

If your session expires, select your organization and sign in again. If you do not receive a verification code, ask the IT help desk to check your registered contact details. If your account is disabled or the result of an operation is uncertain, ask the help desk to verify the outcome before you retry.
