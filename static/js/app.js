(() => {
    'use strict';

    const t = globalThis.SSPPI18n?.t ?? (chinese => chinese);
    const locale = globalThis.SSPPI18n?.locale ?? 'zh-CN';

    const formSelector = '#changePasswordForm, #resetPasswordForm, #unlockAccountForm';
    const credentialNames = ['username', 'code', 'csrfmiddlewaretoken'];
    const millisecondsPerDay = 24 * 60 * 60 * 1000;
    const expiryWarningDays = 7;
    const endedCodes = new Set([
        'AUTH_EXPIRED', 'UNAUTHORIZED', 'SESSION_EXPIRED', 'DIRECTORY_IDENTITY_CHANGED',
    ]);
    const approvalLabels = new Map([
        ['pending', t('审批中。通过后可继续操作。', 'Approval pending. You can continue once it is approved.')],
        ['approved', t('审批已通过。', 'Request approved.')],
        ['denied', t('审批未通过。', 'Request denied.')],
        ['revoked', t('审批已撤销。', 'Approval revoked.')],
        ['expired', t('审批已过期。', 'Approval expired.')],
        ['consumed', t('审批已使用。', 'Approval already used.')],
    ]);

    function onReady(init) {
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', init, {once: true});
        } else {
            init();
        }
    }

    async function request(url, data = null, method = 'GET', message = null) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 30000);
        const finish = (message || method === 'POST') && window.SSPPLoading?.begin(message || t('正在提交…', 'Submitting…'));
        let status = 0;
        try {
            if (!url) return {response: null, status};
            const target = new URL(url, window.location.href);
            if (target.origin !== window.location.origin || target.username || target.password) {
                return {response: null, status};
            }

            const options = {
                method,
                credentials: 'same-origin',
                redirect: 'error',
                cache: 'no-store',
                headers: {'Accept': 'application/json'},
                signal: controller.signal,
            };
            if (method === 'GET') {
                if (data) {
                    for (const [name, value] of data) target.searchParams.set(name, value);
                }
            } else {
                options.body = data;
            }

            const result = await fetch(target, options);
            status = result.status;
            const response = await result.json();
            if (!response || typeof response !== 'object' || (!result.ok && response.success === true)) {
                return {response: null, status};
            }
            return {response, status};
        } catch {
            return {response: null, status};
        } finally {
            clearTimeout(timer);
            if (finish) finish();
        }
    }

    function credentials(form) {
        const data = new URLSearchParams();
        for (const name of credentialNames) {
            const field = form.elements.namedItem(name);
            if (field && !field.disabled) data.set(name, field.value);
        }
        return data;
    }

    function showResult(element, message, success) {
        element.textContent = message;
        element.classList.toggle('result-success', success);
        element.hidden = false;
        element.focus();
    }

    async function showPasswordRules(element) {
        if (!element) return;
        const {response} = await request(element.dataset.url);
        if (!response || !response.success || !response.data) return;

        const policy = response.data;
        if (locale === 'en') {
            if (!Number.isInteger(policy.min_length) || !Number.isInteger(policy.max_length)) return;
            const components = [
                ['require_uppercase', 'uppercase letters'],
                ['require_lowercase', 'lowercase letters'],
                ['require_digits', 'numbers'],
                ['require_special_chars', 'special characters'],
            ].filter(([key]) => policy[key] === true).map(([, label]) => label);
            const length = policy.min_length === policy.max_length
                ? String(policy.min_length) : `${policy.min_length}–${policy.max_length}`;
            const requirements = components.length
                ? ` and include ${new Intl.ListFormat(locale).format(components)}` : '';
            element.textContent = `Use ${length} characters${requirements}.`;
            return;
        }
        if (policy.length_hint && Array.isArray(policy.requirements)) {
            const components = policy.requirements.map(requirement => requirement.replace(/^包含/, ''));
            const requirements = components.length ? '，并包含' + components.join('、') : '';
            element.textContent = policy.length_hint + requirements + '。';
        }
    }

    function expiryDate(data) {
        if (data.password_expiry_known !== true || typeof data.password_expires_at !== 'string') return null;
        const date = new Date(data.password_expires_at);
        return Number.isNaN(date.getTime()) ? null : date;
    }

    function formatExpiry(date, useCalendarDate = false) {
        return date.toLocaleString(locale, {
            year: 'numeric', month: useCalendarDate ? 'long' : '2-digit', day: useCalendarDate ? 'numeric' : '2-digit',
            hour: '2-digit', minute: '2-digit', hour12: false,
        });
    }

    function expiryText(data) {
        const date = expiryDate(data);
        if (date) return formatExpiry(date) + (data.password_expired === true ? t('（已过期）', ' (expired)') : '');
        if (data.password_expired === true) return t('已过期', 'Expired');
        if (data.password_expiry_known === true && data.password_expired === false && data.password_expires_at == null) {
            return t('无固定到期时间', 'No fixed expiration');
        }
        return t('暂不可用', 'Unavailable');
    }

    function renderProfileStatus(element, data) {
        const status = element.querySelector('.lock-state');
        const date = expiryDate(data);
        const remaining = date ? date.getTime() - Date.now() : null;
        const days = remaining === null ? null : Math.ceil(remaining / millisecondsPerDay);
        const passwordExpired = data.password_expired === true || (remaining !== null && remaining <= 0);
        const dueSoon = !passwordExpired && days !== null && days <= expiryWarningDays;
        const problems = [
            [data.disabled, t('已禁用', 'Disabled')],
            [data.account_expired, t('账号已过期', 'Account expired')],
            [data.locked, t('已锁定', 'Locked')],
        ];
        const confirmed = problems.filter(([value]) => value === true).map(([, label]) => label);
        if (passwordExpired) confirmed.push(t('密码已过期', 'Password expired'));
        if (confirmed.length) {
            status.textContent = confirmed.join(' · ');
            status.dataset.tone = 'danger';
        } else if (data.lock_status_supported === false && data.disabled === false && data.account_expired === false) {
            status.textContent = t('目录未提供锁定状态', 'The directory does not report lock status');
            status.dataset.tone = 'muted';
        } else if (problems.every(([value]) => value === false)) {
            status.textContent = t('正常', 'Active');
            status.dataset.tone = 'good';
        } else {
            status.textContent = t('暂不可用', 'Unavailable');
            status.dataset.tone = 'muted';
        }

        const expiry = element.querySelector('.expiry-state');
        const expiryLabel = element.querySelector('.expiry-label');
        const caption = element.querySelector('.expiry-caption');
        if (date) {
            expiryLabel.textContent = t('密码有效期至', 'Password expires');
            expiry.textContent = formatExpiry(date, true);
            if (passwordExpired) {
                caption.textContent = t('已过期', 'Expired');
                caption.dataset.tone = 'danger';
            } else {
                const warning = dueSoon ? t('即将到期 · ', 'Expiring soon · ') : '';
                caption.textContent = warning + t(`剩余 ${days} 天`, `${days} ${days === 1 ? 'day' : 'days'} remaining`);
                caption.dataset.tone = dueSoon ? 'warning' : 'muted';
            }
            caption.hidden = false;
        } else {
            expiry.textContent = expiryText(data);
            expiry.dataset.tone = data.password_expired === true ? 'danger' : 'muted';
            caption.hidden = true;
        }

        const center = element.closest('[data-employee-center]');
        const needsSupport = data.disabled === true || data.account_expired === true;
        center.querySelector('.employee-health-notice').hidden = !needsSupport;
        const canUnlock = data.locked === true && data.unlock_supported !== false;
        const suggested = canUnlock ? 'unlock' : passwordExpired ? 'reset' : dueSoon ? 'change' : '';
        for (const card of center.querySelectorAll('[data-employee-task]')) {
            const recommended = !needsSupport && card.dataset.employeeTask === suggested;
            card.classList.toggle('employee-task-suggested', recommended);
            card.querySelector('.employee-task-recommended').hidden = !recommended;
        }
    }

    function renderDirectoryLabels(owner, data) {
        if (!owner) return;
        const account = owner.querySelector('[data-directory-account]');
        if (account && typeof data.account_display === 'string' && data.account_display.trim()) {
            account.textContent = data.account_display;
            const menuAccount = document.querySelector('[data-employee-menu-account]');
            if (menuAccount) menuAccount.textContent = data.account_display;
        }
        const heading = owner.querySelector('#my-account-heading');
        if (heading && account) {
            const name = heading.hasAttribute('data-directory-display-name') && typeof data.display_name === 'string'
                ? data.display_name.trim() : '';
            heading.textContent = name || account.textContent;
            account.hidden = !name || name === account.textContent;
        }
    }

    function operationMessage(response, operation) {
        const data = response.data || {};
        if (response.error_code === 'WRITE_RESULT_UNKNOWN') {
            return t('暂时无法确认操作结果。请先向管理员核实结果，再进行后续操作。', 'Could not confirm the result. Check with your administrator before proceeding.');
        }
        if (response.success && operation === 'reset') {
            if (data.unlock_status === 'unlocked') return t('密码已重置，账号已解锁。', 'Your password was reset and your account was unlocked.');
            if (data.unlock_status === 'not_locked') return t('密码已重置，账号未锁定。', 'Your password was reset. Your account is unlocked.');
            if (data.unlock_status === 'failed' || data.unlock_failed) {
                return t('密码已重置，账号解锁失败。请重新验证身份后解锁账号，或联系管理员。',
                    'Your password was reset. Your account could not be unlocked. Verify your identity again to unlock it or contact your administrator.');
            }
            if (data.unlock_status === 'unknown') {
                return t('密码已重置，暂时无法确认解锁结果。请向管理员核实账号状态。', 'Your password was reset. Check with your administrator to confirm whether your account was unlocked.');
            }
            if (data.unlock_status === 'approval_required') {
                return t('密码已重置。如需解锁账号，请在员工服务中心申请审批。',
                    'Your password was reset. To unlock your account, request approval in the service center.');
            }
            if (data.unlock_status === 'recovery_required') {
                return t('密码已重置。如需解锁，请单独验证身份后解锁。', 'Your password was reset. Verify your identity separately to unlock your account.');
            }
        }
        if (response.success && operation === 'unlock' && data.unlock_status === 'not_locked') {
            return t('账号未锁定，可以继续使用原密码。', 'Your account is unlocked. You can keep using your current password.');
        }
        return response.message || (response.success ? t('操作成功。', 'Action completed.') : t('操作失败。', 'The action failed.'));
    }

    function authorizationEnded(response) {
        return Boolean(response && endedCodes.has(response.error_code));
    }

    function reauthorizeLinks() {
        for (const link of document.querySelectorAll('a[data-reauthorize-url]')) {
            link.href = link.dataset.reauthorizeUrl;
        }
    }

    function expireAccountMenu() {
        const menu = document.querySelector('[data-employee-account-menu]');
        const signIn = document.querySelector('[data-employee-sign-in]');
        const menuHadFocus = menu && menu.contains(document.activeElement);
        if (menu) {
            menu.open = false;
            menu.hidden = true;
        }
        if (signIn) {
            signIn.hidden = false;
            if (menuHadFocus) signIn.focus();
        }
    }

    async function loadAccountStatus(element, onExpired, isClosed) {
        if (!element) return;
        const {response, status} = await request(element.dataset.url);
        if (isClosed()) return;
        if (authorizationEnded(response)) {
            onExpired();
            return;
        }

        const data = (status < 400 && response && response.success && response.data) || {};
        if (element.classList.contains('profile-status')) {
            renderProfileStatus(element, data);
            renderDirectoryLabels(element.closest('.employee-profile'), data);
        } else {
            let lock = t('暂不可用', 'Unavailable');
            if (data.lock_status_supported === false) lock = t('目录未提供锁定状态', 'The directory does not report lock status');
            if (data.locked === true) lock = t('已锁定', 'Locked');
            if (data.locked === false) lock = t('未锁定', 'Unlocked');
            element.querySelector('.lock-state').textContent = lock;
            element.querySelector('.expiry-state').textContent = expiryText(data);
            renderDirectoryLabels(document.querySelector('[data-grant-identity]'), data);
        }
        const replica = element.nextElementSibling;
        if (replica && replica.matches('.status-replica')) replica.hidden = data.directory_read_only !== true;
    }

    function initApproval(panel, form, onExpired, isClosed) {
        const apply = panel.querySelector('.approval-request');
        const refresh = panel.querySelector('.approval-refresh');
        const statusText = panel.querySelector('.approval-status');
        const id = panel.querySelector('[name="approval_id"]');
        let version = 0;

        async function load(method, loadingMessage) {
            if (isClosed()) return;
            const currentVersion = ++version;
            apply.disabled = true;
            refresh.disabled = true;
            id.value = '';
            const input = method === 'POST' ? credentials(form) : new URLSearchParams();
            input.set('operation', panel.dataset.operation);
            const {response} = await request(panel.dataset.url, input, method, loadingMessage);
            if (isClosed() || currentVersion !== version) return;
            if (authorizationEnded(response)) {
                onExpired();
                return;
            }

            refresh.disabled = false;
            apply.disabled = false;
            if (!response || !response.success || !response.data) {
                statusText.textContent = (response && response.message) || t('暂时无法确认审批进度，请刷新查询。', 'Could not confirm approval status. Refresh to check again.');
                if (method === 'POST') apply.hidden = true;
                return;
            }

            const approval = response.data.approval;
            const state = approval && approval.status;
            const active = state === 'pending' || state === 'approved';
            let message = approvalLabels.get(state) || t('请先申请审批。', 'Request approval first.');
            if (active && approval.expires_at) {
                const expires = new Date(approval.expires_at);
                if (!Number.isNaN(expires.getTime())) {
                    const date = expires.toLocaleString(locale, {
                        month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
                    });
                    message += t(`有效至 ${date}。`, ` Valid until ${date}.`);
                }
            }

            statusText.textContent = message;
            apply.hidden = active;
            if (state === 'approved') id.value = approval.id;
        }

        apply.addEventListener('click', () => load('POST', t('正在申请审批…', 'Requesting approval…')));
        refresh.addEventListener('click', () => load('GET', t('正在查询审批进度…', 'Checking approval status…')));
        load('GET');
        return () => load('GET');
    }

    function initFactor(element, form, isClosed, isBusy, setBusy, onExpired) {
        const input = element.querySelector('input');
        const send = element.querySelector('.factor-send');
        const status = element.querySelector('.factor-status');
        const inputGroup = element.querySelector('.factor-input');
        const label = send ? send.textContent : '';
        let timer;

        function showStatus(message) {
            status.textContent = message;
            status.hidden = false;
        }

        const factor = {
            name: element.dataset.factor,
            sent: !send,
            verified: false,
            verify() {
                const fields = credentials(form);
                fields.set(input.name, input.value);
                return request(element.dataset.verifyUrl, fields, 'POST', t('正在验证身份…', 'Verifying your identity…'));
            },
            complete() {
                factor.verified = true;
                clearTimeout(timer);
                input.value = '';
                input.required = false;
                inputGroup.hidden = true;
                showStatus(t('验证已通过。', 'Verification complete.'));
            },
            reset() {
                clearTimeout(timer);
                factor.sent = !send;
                factor.verified = false;
                input.value = '';
                input.required = true;
                inputGroup.hidden = false;
                if (send) {
                    send.disabled = false;
                    send.textContent = label;
                }
                status.hidden = true;
            },
            close() {
                clearTimeout(timer);
                input.value = '';
                if (send) send.disabled = true;
            },
        };

        function countdown(seconds) {
            const nextSend = Date.now() + seconds * 1000;
            clearTimeout(timer);
            function update() {
                const remaining = Math.max(0, Math.ceil((nextSend - Date.now()) / 1000));
                send.textContent = remaining ? t(`${remaining} 秒后重发`, `Resend in ${remaining}s`) : label;
                send.disabled = remaining > 0;
                if (remaining) timer = setTimeout(update, 1000);
            }
            update();
        }

        if (send) {
            send.addEventListener('click', async () => {
                if (isClosed() || isBusy()) return;
                setBusy(true);
                send.disabled = true;
                send.textContent = t('正在发送…', 'Sending…');
                const {response} = await request(send.dataset.url, credentials(form), 'POST', t('正在发送验证码…', 'Sending the verification code…'));
                if (isClosed()) return;
                setBusy(false);
                if (authorizationEnded(response)) {
                    onExpired();
                    return;
                }

                const data = (response && response.data) || {};
                if (response && response.success) {
                    factor.sent = true;
                    input.value = '';
                    if (data.code_type === 'numeric') input.inputMode = 'numeric';
                    if (Number.isInteger(data.code_length) && data.code_length > 0) input.maxLength = data.code_length;
                    const target = data.mobile || data.email;
                    showStatus(target
                        ? t(`验证码已发送至 ${target}。`, `Verification code sent to ${target}.`)
                        : t('验证码已发送。', 'Verification code sent.'));
                    input.focus();
                } else if (response && ['SMS_ALREADY_VERIFIED', 'EMAIL_ALREADY_VERIFIED'].includes(response.error_code)) {
                    factor.complete();
                    return;
                } else {
                    showStatus((response && response.message) || t('暂时无法确认验证码是否发出。', 'Could not confirm whether the verification code was sent.'));
                }
                countdown(data.wait_seconds || (response && response.success ? 60 : 0));
            });
        }

        if (element.dataset.verified === 'true') factor.complete();
        return factor;
    }

    function initForm(form) {
        const operation = form.dataset.employeeOperation;
        const accountStatus = document.querySelector('.account-status');
        const submit = form.querySelector('button[type="submit"]');
        const result = form.querySelector('.form-result');
        const reauthorize = form.querySelector('.reauthorize-link');
        const identity = document.querySelector('[data-grant-identity]');
        const approval = form.querySelector('.approval-panel');
        const newPassword = form.elements.namedItem('new_password');
        const confirm = form.elements.namedItem('confirm_password');
        const old = form.elements.namedItem('old_password');
        let busy = false;
        let ended = false;
        let writing = false;

        const isClosed = () => ended;
        const isBusy = () => busy;

        function setBusy(value) {
            busy = value;
            submit.disabled = value || ended;
            form.setAttribute('aria-busy', String(value));
        }

        function finish(message, success, canReauthorize, retained = false) {
            ended = true;
            setBusy(false);
            for (const factor of factors) factor.close();
            for (const input of form.querySelectorAll('input[type="password"], input[name="code"], input[name="approval_id"], input[type="hidden"][name="username"]')) {
                input.value = '';
            }
            for (const group of form.querySelectorAll('.form-field, .verification-group, .approval-panel')) {
                group.hidden = true;
            }
            if (accountStatus) {
                accountStatus.hidden = true;
                const replica = accountStatus.nextElementSibling;
                if (replica && replica.matches('.status-replica')) replica.hidden = true;
            }
            if (identity) identity.hidden = true;
            submit.hidden = true;
            if (reauthorize) reauthorize.hidden = !canReauthorize;
            if (!retained) {
                reauthorizeLinks();
            }
            showResult(result, message, success);
        }

        function expire() {
            // Once submitted, the write result takes precedence over parallel status reads.
            if (!ended && !writing) {
                expireAccountMenu();
                finish(t('认证已失效，请重新验证身份。', 'Your verification has expired. Verify your identity again.'), false, true);
            }
        }

        const factors = Array.from(form.querySelectorAll('.factor-challenge'), element =>
            initFactor(element, form, isClosed, isBusy, setBusy, expire)
        );
        const refreshApproval = approval ? initApproval(approval, form, expire, isClosed) : null;

        async function submitWrite() {
            const fields = new URLSearchParams(new FormData(form));
            for (const input of form.querySelectorAll('.factor-challenge input[name]')) fields.delete(input.name);
            writing = true;
            const prompt = {
                unlock: t('正在解锁账号…', 'Unlocking your account…'),
                reset: t('正在重置密码…', 'Resetting your password…'),
                change: t('正在修改密码…', 'Changing your password…'),
            };
            const {response} = await request(form.action, fields, 'POST', prompt[operation]);
            writing = false;
            setBusy(false);
            if (!response || typeof response.success !== 'boolean') {
                finish(t('暂时无法确认操作结果。请先向管理员核实结果，再进行后续操作。', 'Could not confirm the result. Check with your administrator before proceeding.'), false, false);
                return;
            }

            const message = operationMessage(response, operation);
            const data = response.data || {};
            const retained = operation === 'unlock' && response.success && data.identity_retained === true;
            const authorizationUsed = authorizationEnded(response) || data.authorization_consumed || response.success;
            if (authorizationUsed && !retained) expireAccountMenu();
            if (response.error_code === 'WRITE_RESULT_UNKNOWN' || data.unlock_status === 'unknown') {
                finish(message, response.success, false);
            } else if (authorizationUsed) {
                finish(message, response.success, !response.success, retained);
            } else {
                if (response.error_code === 'APPROVAL_REQUIRED' && refreshApproval) refreshApproval();
                if (response.error_code === 'SMS_NOT_VERIFIED' || response.error_code === 'FACTORS_NOT_VERIFIED') {
                    for (const factor of factors) {
                        if ((factor.name === 'sms') === (response.error_code === 'SMS_NOT_VERIFIED')) factor.reset();
                    }
                }
                showResult(result, message, response.success);
            }
        }

        for (const input of [newPassword, confirm, old].filter(Boolean)) {
            input.addEventListener('input', () => {
                if (confirm) confirm.setCustomValidity('');
                if (newPassword) newPassword.setCustomValidity('');
            });
        }

        form.addEventListener('submit', async event => {
            event.preventDefault();
            if (busy || ended) return;
            if (confirm && newPassword.value !== confirm.value) {
                confirm.setCustomValidity(t('两次输入的密码不一致。', 'The passwords do not match.'));
                confirm.reportValidity();
                return;
            }
            if (old && old.value === newPassword.value) {
                newPassword.setCustomValidity(t('请输入与旧密码不同的新密码。', 'Choose a password that differs from your current password.'));
                newPassword.reportValidity();
                return;
            }
            if (approval && !approval.querySelector('[name="approval_id"]').value) {
                showResult(result, t('请先申请审批，审批通过后再提交。', 'Request approval and wait for it before submitting.'), false);
                return;
            }
            if (factors.some(factor => !factor.verified && !factor.sent)) {
                showResult(result, t('请先获取短信或邮件验证码。', 'Request a verification code by text or email first.'), false);
                return;
            }

            result.hidden = true;
            setBusy(true);
            for (const factor of factors) {
                if (factor.verified) continue;
                const {response} = await factor.verify();
                if (ended) return;
                if (response && response.success) {
                    factor.complete();
                    continue;
                }
                setBusy(false);
                if (authorizationEnded(response)) expire();
                else showResult(result, (response && response.message) || t('暂时无法验证验证码，请稍后再试。', 'Could not verify the code. Try again in a moment.'), false);
                return;
            }
            await submitWrite();
        });

        if (accountStatus) {
            loadAccountStatus(accountStatus, expire, isClosed);
            refreshOnRestore();
        }
        const realm = form.elements.namedItem('realm');
        const username = form.elements.namedItem('username');
        if (operation === 'change' && realm && username.defaultValue) {
            const originalRealm = realm.value;
            const originalUsername = username.defaultValue;
            realm.addEventListener('change', () => {
                if (realm.value !== originalRealm && username.value === originalUsername) {
                    username.value = '';
                }
            });
        }
        setBusy(false);
        const readiness = form.querySelector('.form-readiness');
        if (readiness) readiness.hidden = true;
    }

    function onPageRestore(event) {
        if (event.persisted) window.location.reload();
    }

    function refreshOnRestore() {
        window.addEventListener('pageshow', onPageRestore);
    }

    function initPasswordVisibility() {
        for (const button of document.querySelectorAll('[data-password-toggle]')) {
            const input = document.getElementById(button.getAttribute('aria-controls'));
            if (!input || input.type !== 'password') continue;

            function setVisible(visible) {
                input.type = visible ? 'text' : 'password';
                button.setAttribute('aria-label', visible ? t('隐藏密码', 'Hide password') : t('显示密码', 'Show password'));
                button.querySelector('[data-password-hidden-icon]').toggleAttribute('hidden', visible);
                button.querySelector('[data-password-visible-icon]').toggleAttribute('hidden', !visible);
            }

            button.addEventListener('click', () => setVisible(input.type === 'password'));
            if (input.form) input.form.addEventListener('submit', () => setVisible(false));
            window.addEventListener('pagehide', () => setVisible(false));
            button.hidden = false;
        }
    }

    function initLoginAssistance() {
        const password = document.querySelector('.login-page .password-control input');
        if (password) {
            window.addEventListener('pagehide', () => { password.value = ''; });
        }
        const selector = document.getElementById('directory-realm');
        if (!selector) return;
        const rows = document.querySelectorAll('[data-login-assistance-realm]');
        function update() {
            for (const row of rows) {
                row.hidden = row.dataset.loginAssistanceRealm !== selector.value;
                const label = row.querySelector('.login-assistance-realm');
                if (label) label.hidden = true;
            }
        }
        selector.addEventListener('change', update);
        update();
    }

    window.SSPPApp = {request, credentials, authorizationEnded, reauthorizeLinks, expireAccountMenu, loadAccountStatus, initApproval, refreshOnRestore, showResult, onReady};
    onReady(() => {
        initPasswordVisibility();
        initLoginAssistance();
        if (document.querySelector('[data-employee-account-menu]')) refreshOnRestore();
        const form = document.querySelector(formSelector);
        if (!form) return;
        showPasswordRules(document.querySelector('#password-rules-tip'));
        initForm(form);
    });
})();
