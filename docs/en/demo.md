# Local demo

[简体中文](../demo.md) · **English** · [Documentation](README.md)

Run the Django employee portal and management console with two simulated Active Directory realms, Headquarters and Research. The demo includes working sign-in, password change and reset, account unlock, and approvals. Email verification codes appear in the terminal that started the demo.

## Start the demo

From the source checkout, use Python 3.12 in a virtual environment. Install the project dependencies once. The demo runs offline after installation.

```bash
# Install project dependencies in the virtual environment if needed.
python -m pip install -r requirements.txt

# Start the demo on 127.0.0.1:8765.
python -m tests.lab.demo
```

The first JSON line has `event` set to `ready`. Open its `origin` in a browser and go to employee sign-in. Use the language menu to choose English or Simplified Chinese. If port 8765 is taken, add `--port 0` and open the address printed in the terminal.

| Realm | Username | Initial state |
| --- | --- | --- |
| Headquarters | `alex.morgan` | Can sign in |
| Headquarters | `jamie.lee` | Locked, with no approval required to unlock |
| Research | `taylor.park` | Locked, with a pending unlock request |

All three employees start with `Demo!Employee48`. The local administrator username is `demo-admin` and its password is `Demo!Admin2026`. The `recoveryCode` shown for each account is a one-time backup code for the current run.

## Sign in, change a password, and recover access

1. Open `/login`, select Headquarters, and sign in as `alex.morgan`. From the employee service center, change the password to `Demo!Changed29`, then sign in with the new password.
2. Sign out and choose **Forgot password** on the sign-in page. Confirm Headquarters as the organization, enter `alex.morgan`, and select email verification. After you submit the form, copy the `code` from the latest `recovery_code` entry in the terminal. Its `recipient` is `alex.morgan@hq.example.invalid`.
3. Enter the code in the same browser session and set a new password, such as `Demo!Reset37`. After the reset succeeds, sign in with that password. Allow at least 60 seconds between emails to the same address.
4. Sign out and choose the account unlock option, or open `/recover?operation=unlock&realm=headquarters`. Follow the same email verification steps for `jamie.lee`, submit the unlock, and then sign in with the initial password.

To try another recovery method, select the backup code option and enter the account's `recoveryCode` from the `ready` record. You can also set up an authenticator from the security center while signed in and then use a code from it to recover the account.

## Review an approval in the management console

1. Open `/console/login/` and enter the local administrator username and password. At the second factor prompt, enter `admin.recoveryCode` from the `ready` record. For later sign-ins or verification prompts, add `admin.otpSecret` to a TOTP authenticator and enter its current code.
2. Open Configuration Center from the console dashboard to inspect both example realms. To go straight to the Research directory connection, open `/console/settings/?group=research.ldap`.
3. Switch the console to Research, open **Approvals**, and approve the pending unlock for `taylor.park`.
4. Return to the employee portal and open `/recover?operation=unlock&realm=research`. Enter `taylor.park` and complete email verification. Once the page shows the approved request, submit the unlock. Select Research and sign in with the initial password.

The demo listens only on `127.0.0.1`. It uses in-memory SQLite, an in-memory cache, and a synthetic directory adapter. Its configuration comes from the checked-in example. Email codes stay in the terminal, and SMS, external sign-in, and the service restart agent are unavailable. Password changes, approvals, and configuration drafts are discarded when the process exits. Stop the demo with `Ctrl+C` and start it again to restore the initial data.

## Run the automated check

```bash
# Run the offline end-to-end check from the project root.
python -B -m unittest -v tests.test_local_demo
```

The test starts a fresh demo on an available loopback port and exercises sign-in, password change, email recovery, SMS unlock, approval, and sign-in after recovery. It uses a randomly generated TOTP secret to submit an invalid code, a valid code, and a replay of the valid code in a new console sign-in. The Twilio adapter builds an SMS request for a fictional number, and a local transport stub captures it. The command prints test results and runs without a browser, external accounts, or provider credentials.
