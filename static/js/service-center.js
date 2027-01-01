(() => {
    'use strict';

    const t = globalThis.SSPPI18n?.t ?? (chinese => chinese);

    const app = window.SSPPApp;

    function initTotp(panel, credentialForm, isClosed, expire) {
        const views = Array.from(panel.querySelectorAll('[data-totp-view]'));
        const forms = Array.from(panel.querySelectorAll('.totp-form'));
        const state = panel.querySelector('.totp-state');
        const result = panel.querySelector('.totp-result');
        const refreshButton = panel.querySelector('.totp-refresh');
        const secret = panel.querySelector('#totp-secret');
        const uri = panel.querySelector('.totp-uri');
        const qr = panel.querySelector('.totp-qr');
        const qrImage = qr.querySelector('img');
        const scanInstruction = panel.querySelector('.totp-scan-instruction');
        const provisioning = panel.querySelector('.totp-provisioning');
        const pending = panel.querySelector('.totp-pending');
        const personalRecovery = panel.querySelector('.totp-recovery-option');
        const unavailableRecovery = panel.querySelector('.totp-recovery-unavailable');
        const adminRecovery = panel.querySelector('.totp-admin-code');
        const startPassword = panel.querySelector('.totp-start-password');
        const boundActions = Array.from(panel.querySelectorAll('.totp-bound-action'));
        let enrollmentDeadline;
        let timer;
        let busy = false;
        let leaving = false;

        function clearProvisioning() {
            clearTimeout(timer);
            enrollmentDeadline = undefined;
            secret.value = '';
            uri.removeAttribute('href');
            uri.hidden = true;
            qrImage.removeAttribute('src');
            qr.hidden = true;
            scanInstruction.hidden = true;
            provisioning.hidden = true;
            for (const input of panel.querySelectorAll('input[type="password"], [name="totp_code"]')) input.value = '';
        }

        function showState(view, label) {
            panel.dataset.state = view;
            state.textContent = label;
            for (const element of views) element.hidden = element.dataset.totpView !== view;
        }

        function showPending(seconds, hasSecret) {
            showState('confirm', t('等待绑定确认', 'Waiting for enrollment confirmation'));
            pending.hidden = hasSecret;
            provisioning.hidden = !hasSecret;
            if (seconds > 0) {
                enrollmentDeadline = Date.now() + seconds * 1000;
                timer = setTimeout(finishExpiry, seconds * 1000);
            }
        }

        function finishExpiry() {
            clearProvisioning();
            showState('start', t('尚未绑定', 'Not enrolled'));
            app.showResult(result, t('设置密钥已过期，请重新生成。', 'The setup key expired. Generate a new one.'), false);
        }

        async function refresh(manual = false) {
            clearProvisioning();
            for (const details of [adminRecovery, ...boundActions]) details.open = false;
            refreshButton.hidden = true;
            showState('', t('正在查询状态…', 'Checking status…'));
            const {response} = await app.request(panel.dataset.url, null, 'GET', manual ? t('正在查询验证器状态…', 'Checking authenticator status…') : null);
            if (isClosed() || leaving) return;
            if (app.authorizationEnded(response)) {
                expire();
                return;
            }
            if (!response || !response.success || !response.data) {
                showState('', t('状态暂不可用', 'Status unavailable'));
                refreshButton.hidden = false;
                return;
            }

            const data = response.data;
            if (!data.enabled) {
                showState('', t('未启用', 'Disabled'));
                return;
            }
            if (data.enrolled) {
                const recoveryAvailable = data.recovery_code_available === true;
                personalRecovery.hidden = !recoveryAvailable;
                unavailableRecovery.hidden = recoveryAvailable;
                showState('revoke', t('已绑定', 'Enrolled'));
            } else if (data.enrollment_pending) {
                showPending(data.enrollment_remaining_seconds, false);
            } else {
                showState('start', t('尚未绑定', 'Not enrolled'));
            }
        }

        function syncStartMethod() {
            const password = startPassword.querySelector('input');
            const recovery = adminRecovery.querySelector('input');
            startPassword.hidden = adminRecovery.open;
            password.disabled = adminRecovery.open;
            recovery.disabled = !adminRecovery.open;
            if (password.disabled) password.value = '';
            if (recovery.disabled) recovery.value = '';
        }

        adminRecovery.addEventListener('toggle', syncStartMethod);
        for (const details of boundActions) {
            details.addEventListener('toggle', () => {
                if (details.open) {
                    for (const other of boundActions) {
                        if (other !== details) other.open = false;
                    }
                } else {
                    for (const input of details.querySelectorAll('input')) input.value = '';
                }
            });
        }
        refreshButton.addEventListener('click', () => {
            result.hidden = true;
            refresh(true);
        });
        window.addEventListener('pagehide', () => {
            leaving = true;
            clearProvisioning();
        });
        document.addEventListener('visibilitychange', () => {
            if (enrollmentDeadline && Date.now() >= enrollmentDeadline) finishExpiry();
        });

        for (const form of forms) {
            form.addEventListener('submit', async event => {
                event.preventDefault();
                if (isClosed() || leaving || busy) return;

                const action = form.dataset.totpAction;
                const fields = app.credentials(credentialForm);
                for (const [name, value] of new FormData(form)) fields.append(name, value);
                for (const input of form.querySelectorAll('input')) input.value = '';
                const buttons = panel.querySelectorAll('button');
                result.hidden = true;
                busy = true;
                form.setAttribute('aria-busy', 'true');
                for (const button of buttons) button.disabled = true;
                const {response} = await app.request(form.action, fields, 'POST');
                if (isClosed() || leaving) return;
                busy = false;
                form.removeAttribute('aria-busy');
                for (const button of buttons) button.disabled = false;
                if (app.authorizationEnded(response)) {
                    expire();
                    return;
                }
                if (!response || !response.success) {
                    const code = response && response.error_code;
                    if (['TOTP_ENROLLMENT_PENDING', 'TOTP_ALREADY_ENROLLED', 'TOTP_ENROLLMENT_EXPIRED'].includes(code)) {
                        refresh();
                    }
                    const message = (response && response.message) || t('请求结果暂不可用，请重新查询验证器状态。', 'Could not confirm the result. Check the authenticator status again.');
                    app.showResult(result, message, false);
                    if (!response) refreshButton.hidden = false;
                    return;
                }
                if (action === 'start') {
                    const data = response.data || {};
                    secret.value = data.secret || '';
                    if (typeof data.qr_data_url === 'string' && /^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/.test(data.qr_data_url)) {
                        qrImage.src = data.qr_data_url;
                        qr.hidden = false;
                        scanInstruction.hidden = false;
                    }
                    if (typeof data.provisioning_uri === 'string' && data.provisioning_uri.startsWith('otpauth://totp/')) {
                        uri.href = data.provisioning_uri;
                        uri.hidden = false;
                    }
                    showPending(data.expire_seconds, true);
                    provisioning.querySelector('h3').focus();
                    return;
                }

                app.showResult(result, action === 'confirm' ? t('验证器已绑定。', 'Authenticator enrolled.') : t('验证器已解绑。', 'Authenticator removed.'), true);
                refresh();
            });
        }
        refresh();
        return clearProvisioning;
    }

    app.onReady(() => {
        const center = document.querySelector('[data-employee-center]');
        if (!center) return;
        const credentials = center.querySelector('.center-credentials');
        const totp = center.querySelector('.totp-manager');
        let closed = false;
        let clearProvisioning;

        const isClosed = () => closed;

        function expire() {
            if (closed) return;
            closed = true;
            if (clearProvisioning) clearProvisioning();
            for (const element of center.querySelectorAll('.center-private')) element.hidden = true;
            for (const input of center.querySelectorAll('input[type="password"], input[name="code"], input[name="username"], [name="approval_id"]')) {
                input.value = '';
            }
            app.expireAccountMenu();
            for (const element of document.querySelectorAll('[data-employee-authorized]')) element.hidden = true;
            const expired = center.querySelector('.center-expired');
            if (expired) expired.hidden = false;
        }

        for (const panel of center.querySelectorAll('.approval-panel')) {
            app.initApproval(panel, credentials, expire, isClosed);
        }
        if (totp) clearProvisioning = initTotp(totp, credentials, isClosed, expire);
        app.loadAccountStatus(center.querySelector('.account-status'), expire, isClosed);
        app.refreshOnRestore();
    });
})();
