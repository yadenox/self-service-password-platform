(() => {
    'use strict';

    const formSelector = '#changePasswordForm, #resetPasswordForm, #unlockAccountForm';
    const credentialNames = ['username', 'code', 'csrfmiddlewaretoken'];
    const millisecondsPerDay = 24 * 60 * 60 * 1000;
    const expiryWarningDays = 7;
    const endedCodes = new Set([
        'AUTH_EXPIRED', 'UNAUTHORIZED', 'SESSION_EXPIRED', 'DIRECTORY_IDENTITY_CHANGED',
    ]);
    const approvalLabels = new Map([
        ['pending', '审批中。通过后可继续操作。'],
        ['approved', '审批已通过。'],
        ['denied', '审批未通过。'],
        ['revoked', '审批已撤销。'],
        ['expired', '审批已过期。'],
        ['consumed', '审批已使用。'],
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
        const finish = (message || method === 'POST') && window.SSPPLoading?.begin(message || '正在提交…');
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
        return date.toLocaleString('zh-CN', {
            year: 'numeric', month: useCalendarDate ? 'long' : '2-digit', day: useCalendarDate ? 'numeric' : '2-digit',
            hour: '2-digit', minute: '2-digit', hour12: false,
        });
    }

    function expiryText(data) {
        const date = expiryDate(data);
        if (date) return formatExpiry(date) + (data.password_expired === true ? '（已过期）' : '');
        if (data.password_expired === true) return '已过期';
        if (data.password_expiry_known === true && data.password_expired === false && data.password_expires_at == null) {
            return '无固定到期时间';
        }
        return '暂不可用';
    }

    function renderProfileStatus(element, data) {
        const status = element.querySelector('.lock-state');
        const date = expiryDate(data);
        const remaining = date ? date.getTime() - Date.now() : null;
        const days = remaining === null ? null : Math.ceil(remaining / millisecondsPerDay);
        const passwordExpired = data.password_expired === true || (remaining !== null && remaining <= 0);
        const dueSoon = !passwordExpired && days !== null && days <= expiryWarningDays;
        const problems = [
            [data.disabled, '已禁用'],
            [data.account_expired, '账号已过期'],
            [data.locked, '已锁定'],
        ];
        const confirmed = problems.filter(([value]) => value === true).map(([, label]) => label);
        if (passwordExpired) confirmed.push('密码已过期');
        if (confirmed.length) {
            status.textContent = confirmed.join(' · ');
            status.dataset.tone = 'danger';
        } else if (data.lock_status_supported === false && data.disabled === false && data.account_expired === false) {
            status.textContent = '目录未提供锁定状态';
            status.dataset.tone = 'muted';
        } else if (problems.every(([value]) => value === false)) {
            status.textContent = '正常';
            status.dataset.tone = 'good';
        } else {
            status.textContent = '暂不可用';
            status.dataset.tone = 'muted';
        }

        const expiry = element.querySelector('.expiry-state');
        const expiryLabel = element.querySelector('.expiry-label');
        const caption = element.querySelector('.expiry-caption');
        if (date) {
            expiryLabel.textContent = '密码有效期至';
            expiry.textContent = formatExpiry(date, true);
            if (passwordExpired) {
                caption.textContent = '已过期';
                caption.dataset.tone = 'danger';
            } else {
                caption.textContent = (dueSoon ? '即将到期 · ' : '') + '剩余 ' + days + ' 天';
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
            return '暂时无法确认操作结果。请先向管理员核实结果，再进行后续操作。';
        }
        if (response.success && operation === 'reset') {
            if (data.unlock_status === 'unlocked') return '密码已重置，账号已解锁。';
            if (data.unlock_status === 'not_locked') return '密码已重置，账号未锁定。';
            if (data.unlock_status === 'failed' || data.unlock_failed) {
                return '密码已重置，账号解锁失败。请重新验证身份后解锁账号，或联系管理员。';
            }
            if (data.unlock_status === 'unknown') {
                return '密码已重置，暂时无法确认解锁结果。请向管理员核实账号状态。';
            }
            if (data.unlock_status === 'approval_required') {
                return '密码已重置。如需解锁账号，请在员工服务中心申请审批。';
            }
            if (data.unlock_status === 'recovery_required') {
                return '密码已重置。如需解锁，请单独验证身份后解锁。';
            }
        }
        if (response.success && operation === 'unlock' && data.unlock_status === 'not_locked') {
            return '账号未锁定，可以继续使用原密码。';
        }
        return response.message || (response.success ? '操作成功。' : '操作失败。');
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
            let lock = '暂不可用';
            if (data.lock_status_supported === false) lock = '目录未提供锁定状态';
            if (data.locked === true) lock = '已锁定';
            if (data.locked === false) lock = '未锁定';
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
                statusText.textContent = (response && response.message) || '暂时无法确认审批进度，请刷新查询。';
                if (method === 'POST') apply.hidden = true;
                return;
            }

            const approval = response.data.approval;
            const state = approval && approval.status;
            const active = state === 'pending' || state === 'approved';
            let message = approvalLabels.get(state) || '请先申请审批。';
            if (active && approval.expires_at) {
                const expires = new Date(approval.expires_at);
                if (!Number.isNaN(expires.getTime())) {
                    message += '有效至 ' + expires.toLocaleString('zh-CN', {
                        month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
                    }) + '。';
                }
            }

            statusText.textContent = message;
            apply.hidden = active;
            if (state === 'approved') id.value = approval.id;
        }

        apply.addEventListener('click', () => load('POST', '正在申请审批…'));
        refresh.addEventListener('click', () => load('GET', '正在查询审批进度…'));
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
                return request(element.dataset.verifyUrl, fields, 'POST', '正在验证身份…');
            },
            complete() {
                factor.verified = true;
                clearTimeout(timer);
                input.value = '';
                input.required = false;
                inputGroup.hidden = true;
                showStatus('验证已通过。');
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
                send.textContent = remaining ? remaining + ' 秒后重发' : label;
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
                send.textContent = '正在发送…';
                const {response} = await request(send.dataset.url, credentials(form), 'POST', '正在发送验证码…');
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
                    showStatus(target ? '验证码已发送至 ' + target + '。' : '验证码已发送。');
                    input.focus();
                } else if (response && ['SMS_ALREADY_VERIFIED', 'EMAIL_ALREADY_VERIFIED'].includes(response.error_code)) {
                    factor.complete();
                    return;
                } else {
                    showStatus((response && response.message) || '暂时无法确认验证码是否发出。');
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
                finish('认证已失效，请重新验证身份。', false, true);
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
            const prompt = {unlock: '正在解锁账号…', reset: '正在重置密码…', change: '正在修改密码…'};
            const {response} = await request(form.action, fields, 'POST', prompt[operation]);
            writing = false;
            setBusy(false);
            if (!response || typeof response.success !== 'boolean') {
                finish('暂时无法确认操作结果。请先向管理员核实结果，再进行后续操作。', false, false);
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
                confirm.setCustomValidity('两次输入的密码不一致。');
                confirm.reportValidity();
                return;
            }
            if (old && old.value === newPassword.value) {
                newPassword.setCustomValidity('请输入与旧密码不同的新密码。');
                newPassword.reportValidity();
                return;
            }
            if (approval && !approval.querySelector('[name="approval_id"]').value) {
                showResult(result, '请先申请审批，审批通过后再提交。', false);
                return;
            }
            if (factors.some(factor => !factor.verified && !factor.sent)) {
                showResult(result, '请先获取短信或邮件验证码。', false);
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
                else showResult(result, (response && response.message) || '暂时无法验证验证码，请稍后再试。', false);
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
                button.setAttribute('aria-label', visible ? '隐藏密码' : '显示密码');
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
