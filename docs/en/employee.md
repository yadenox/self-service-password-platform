# Employee portal and security center

[简体中文](../employee.md) · **English** · [Documentation](README.md)

Open the Account Self-Service home page at `/` to change your password, reset a forgotten password, unlock your account, or open the security center. To sign in with your work account and current password, open `/login`. If your organization has enabled single sign-on (SSO), select the SSO button to continue. To use a password, select **Work Account Sign-in** (企业账号登录) under **Other Sign-in Methods** (其他登录方式). If that option is missing, use the sign-in method your organization provides. From Teams, select **Open in browser** and continue with Microsoft Entra ID. For Slack, choose **Slack** on the sign-in page. [Workplace sign-in walkthroughs](#recover-your-account-in-a-workplace-app) If your organization has multiple directory realms, select your organization when prompted.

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

If you signed in through a workplace app or SSO and the page reports **Account unlocked** or **Account is not locked**, you can still view your account status and activity history until the original session expires. Unlocking your account and viewing pages leave that expiration time unchanged.

If you then select **Reset Password** (重置密码), the application verifies your identity again with the original sign-in provider. The provider may ask you to confirm. Use the same account and follow the reset page prompts to complete verification and any required approval. Use a fresh verification code for the reset. If the page tells you SMS requests are too frequent, wait for the countdown before trying again.

Standalone recovery verification through **Forgot Password** or **Unlock Account** applies only to the current operation. A successful password change or reset ends the employee session in the current browser.

The employee portal displays the operations allowed by your organization's directory capabilities and recovery policy. If self-service unlock is unavailable for your organization, contact the IT help desk through `/help`. The unlock verification page keeps the directory realm you selected, including for organizations that offer web verification only.

If the operation requires approval, complete standalone recovery verification or obtain operation authorization through an enabled external provider before selecting **Request Approval** (申请审批). After approval, reopen the operation page, refresh the status, and follow the prompts. If your operation authorization expires, verify your identity again and continue with the existing approval while it is valid. If the approval expires, submit a new request. [Password Operation Approvals](approvals.md)

If standalone recovery is unavailable in your directory realm or you cannot complete any verification combination, go to `/help` for support. You can still sign in to that realm through any enabled workplace platform. [Recovery Channels and Policy](recovery.md)

### Choose a standalone recovery method

Open **Forgot Password** or **Unlock Account**, confirm your organization, and enter your directory username. Password reset and account unlock have separate policies. Complete every check in one of the sets the page offers. Your administrator enables the operation and its recovery methods for your directory realm. Enroll in methods that require setup while you can still sign in. [Recovery channels and policies](recovery.md#configure-a-recovery-policy)

| Method | What to do |
| --- | --- |
| SMS code | Request a code for your registered mobile number and enter the six digits you receive. |
| Email code | Request a code for your registered email address and enter the six digits you receive. [Email recovery demo](screenshot/recovery-demo.mp4) |
| Authenticator code (TOTP) | Open your enrolled authenticator and enter its current six-digit code. [View the verification screen](screenshot/recovery-totp.png) |
| Personal recovery code | Enter one unused personal recovery code you saved in advance. [View the verification screen](screenshot/recovery-code.png) |
| Passkey | Follow the system prompt to confirm your identity using an enrolled passkey. [View the verification screen](screenshot/recovery-passkey.png) |

The example screens and recordings use local test accounts. [Watch recovery with an authenticator, a personal recovery code, and a passkey](screenshot/recovery-factors-demo.mp4)

### Reset a password with an SMS code

Choose SMS verification on the **Forgot Password** page, request a code, and enter it when it arrives. Follow the prompts to set a new password. If the reset requires approval, submit the request and wait for approval before completing the reset. The recording uses a test account and a simulated SMS inbox. [Watch the full SMS reset](screenshot/sms-recovery-demo.mp4)

| 1. Choose SMS verification | 2. Get and enter the code | 3. Confirm the reset succeeded |
| --- | --- | --- |
| <a href="screenshot/sms-request.png"><img src="screenshot/sms-request.png" alt="Selecting SMS as a recovery method" width="300"></a> | <a href="screenshot/sms-code.png"><img src="screenshot/sms-code.png" alt="Receiving and entering a simulated SMS code" width="300"></a> | <a href="screenshot/sms-success.png"><img src="screenshot/sms-success.png" alt="Successful password reset" width="300"></a> |

### Recover your account in a workplace app

[Watch both workflows](screenshot/global-workplace-demo.mp4). The recording and screenshots use the employee portal with simulated sign-ins and directory accounts. The recording follows the Teams handoff in one tab. In Teams, the portal opens in a browser.

#### Reset your password from Microsoft Teams

Open the Account Self-Service personal tab and select **Open in browser**. Complete Microsoft Entra ID sign-in in that browser. Check the account in the service center, select **Reset password**, complete any required checks and enter your new password twice. [Mobile view](screenshot/entra-mobile.png)

| 1. Open the Teams tab | 2. Continue to Entra ID | 3. Select Reset password |
| --- | --- | --- |
| <a href="screenshot/entra-workbench.png"><img src="screenshot/entra-workbench.png" alt="1. Open the Teams tab" width="300"></a> | <a href="screenshot/entra-redirect.png"><img src="screenshot/entra-redirect.png" alt="2. Continue to Entra ID" width="300"></a> | <a href="screenshot/entra-center.png"><img src="screenshot/entra-center.png" alt="3. Select Reset password" width="300"></a> |

#### Unlock your account with Slack

Open the portal’s sign-in page and choose **Slack**. Sign in to the workspace your organization uses. If the service center shows **Locked**, select **Unlock account** and follow the prompts. Once the account is unlocked, keep using your current password. [Mobile view](screenshot/slack-mobile.png)

| 1. Select Slack on the web | 2. Continue to Slack | 3. Check the locked account |
| --- | --- | --- |
| <a href="screenshot/slack-workbench.png"><img src="screenshot/slack-workbench.png" alt="1. Select Slack on the web" width="300"></a> | <a href="screenshot/slack-redirect.png"><img src="screenshot/slack-redirect.png" alt="2. Continue to Slack" width="300"></a> | <a href="screenshot/slack-center.png"><img src="screenshot/slack-center.png" alt="3. Check the locked account" width="300"></a> |

#### WeCom and Feishu

After you sign in through WeCom or Feishu, the service center shows the operations available for your account. The screenshots and recording show local simulations of the workbenches and identities. [Watch the WeCom reset and Feishu unlock demo](screenshot/workplace-demo.mp4)

**Reset a password in WeCom.** Open the app from the WeCom workbench and follow the sign-in prompts. Check your account in the service center, select **Reset password**, and complete verification to set a new password. [View the mobile screen](screenshot/workplace-mobile.png)

| 1. Open the app in WeCom | 2. Confirm your identity | 3. Arrive in the service center |
| --- | --- | --- |
| <a href="screenshot/wecom-workbench.png"><img src="screenshot/wecom-workbench.png" alt="Account Self-Service app in the simulated WeCom workbench" width="300"></a> | <a href="screenshot/wecom-redirect.png"><img src="screenshot/wecom-redirect.png" alt="Sign-in confirmation in the local WeCom simulation" width="300"></a> | <a href="screenshot/wecom-center.png"><img src="screenshot/wecom-center.png" alt="Employee service center after WeCom sign-in" width="300"></a> |

**Unlock an account in Feishu.** Open the app from the Feishu workbench and follow the sign-in prompts. When the service center shows **Locked**, select **Unlock account** and complete verification. After unlocking the account, use your current password. [View the mobile screen](screenshot/feishu-mobile.png)

| 1. Open the app in Feishu | 2. Confirm your identity | 3. Check the lock status in the service center |
| --- | --- | --- |
| <a href="screenshot/feishu-workbench.png"><img src="screenshot/feishu-workbench.png" alt="Account Self-Service app in the simulated Feishu workbench" width="300"></a> | <a href="screenshot/feishu-redirect.png"><img src="screenshot/feishu-redirect.png" alt="Sign-in confirmation in the local Feishu simulation" width="300"></a> | <a href="screenshot/feishu-center.png"><img src="screenshot/feishu-center.png" alt="Locked account in the service center after Feishu sign-in" width="300"></a> |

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
