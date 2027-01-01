(() => {
    const t = globalThis.SSPPI18n?.t ?? (chinese => chinese);

    document.querySelectorAll('[data-config-restore]').forEach(option => {
        const field = document.getElementById(option.dataset.configRestore);
        if (!field) return;
        const updateField = () => { field.disabled = option.checked; };
        option.addEventListener('change', updateField);
        updateField();
    });

    const sidebar = document.querySelector('[data-config-module-sidebar]');
    if (sidebar) {
        const modules = sidebar.querySelector('#config-group-picker');
        modules.form.addEventListener('formdata', event => {
            if (!event.formData.has('mode') && modules.selectedOptions[0]?.hasAttribute('data-yaml-first')) {
                event.formData.set('mode', 'yaml');
            }
        });
        const search = sidebar.querySelector('[data-config-module-search]');
        const field = search.querySelector('input');
        const nav = sidebar.querySelector('#config-module-list');
        const empty = sidebar.querySelector('[data-config-module-empty]');
        const groups = Array.from(sidebar.querySelectorAll('[data-config-module-group]'));
        const normalize = text => text.trim().toLowerCase();
        search.hidden = false;
        const realm = search.querySelector('select');
        const filter = () => {
            const words = normalize(field.value).split(/\s+/).filter(Boolean);
            nav.toggleAttribute('data-config-search-active', words.length > 0);
            let any = false;
            for (const group of groups) {
                let visible = false;
                for (const link of group.querySelectorAll('[data-config-module-link]')) {
                    const text = normalize(`${link.textContent} ${link.dataset.configSearchText || ''}`);
                    const inScope = !realm?.value || realm.value === (group.dataset.realm || '*');
                    const matches = inScope && words.every(word => text.includes(word));
                    link.hidden = !matches;
                    visible ||= matches;
                }
                group.hidden = !visible;
                any ||= visible;
            }
            empty.hidden = any;
        };
        field.addEventListener('input', filter);
        realm?.addEventListener('change', filter);
        filter();
    }

    document.querySelectorAll('[data-config-directory-check]').forEach(form => {
        form.addEventListener('submit', checkDirectory);
    });

    async function checkDirectory(event) {
        event.preventDefault();
        const form = event.currentTarget;
        const submit = form.querySelector('button[type="submit"]');
        const message = form.querySelector('[role="status"]');
        if (submit.disabled) return;

        submit.disabled = true;
        message.hidden = false;
        message.classList.remove('config-success', 'config-failure');
        const draft = form.hasAttribute('data-config-check-draft');
        message.textContent = draft ? t('正在验证草稿连接…', 'Testing the directory connection in the draft…') : t('正在检查目录连接…', 'Checking the directory connection…');

        const controller = new AbortController();
        const finish = window.SSPPLoading?.begin(message.textContent);
        const timeout = window.setTimeout(() => controller.abort(), 60000);
        try {
            const body = new URLSearchParams();
            const names = draft ? ['mode', 'realm', 'draft_token', 'expected_version'] : ['realm'];
            for (const name of names) {
                const field = form.elements.namedItem(name);
                if (field) body.set(name, field.value);
            }
            const response = await fetch(form.action, {
                method: 'POST',
                credentials: 'same-origin',
                headers: {
                    Accept: 'application/json',
                    'X-CSRFToken': form.elements.csrfmiddlewaretoken.value,
                },
                body,
                signal: controller.signal,
            });
            const result = await response.json();
            if (typeof result.message !== 'string') throw new Error();
            message.textContent = result.message;
            message.classList.add(response.ok && result.success ? 'config-success' : 'config-failure');
        } catch {
            message.textContent = t('暂时无法取得检查结果，请稍后重试。', 'Could not retrieve the check result. Try again in a moment.');
            message.classList.add('config-failure');
        } finally {
            window.clearTimeout(timeout);
            finish?.();
            submit.disabled = false;
        }
    }

    const restartButtons = Array.from(document.querySelectorAll('[data-config-restart-submit] button[type="submit"]'));
    let submittingRestart = null;
    restartButtons.forEach(button => {
        button.form.addEventListener('submit', event => {
            if (submittingRestart) {
                event.preventDefault();
                return;
            }
            submittingRestart = {button, label: button.textContent};
            button.textContent = t('正在提交…', 'Submitting…');
            restartButtons.forEach(item => { item.disabled = true; });
        });
    });
    window.addEventListener('pageshow', event => {
        if (!event.persisted || !submittingRestart) return;
        submittingRestart.button.textContent = submittingRestart.label;
        restartButtons.forEach(button => { button.disabled = false; });
        submittingRestart = null;
    });

    const manualCommand = document.querySelector('[data-config-restart-command]');
    if (manualCommand) {
        const code = manualCommand.querySelector('code');
        const copy = manualCommand.querySelector('[data-config-copy-command]');
        const status = manualCommand.querySelector('[role="status"]');
        copy.hidden = false;
        copy.addEventListener('click', async () => {
            try {
                await navigator.clipboard.writeText(code.textContent.trim());
                status.textContent = t('已复制重启命令。', 'Restart command copied.');
            } catch {
                const selection = window.getSelection();
                const range = document.createRange();
                range.selectNodeContents(code);
                selection.removeAllRanges();
                selection.addRange(range);
                status.textContent = t('请复制已选中的命令。', 'Copy the selected command.');
            }
        });
    }

    const progress = document.querySelector('[data-config-restart-status]');
    if (progress) monitorRestart(progress);

    function monitorRestart(progress) {
        const {url, job, version, state} = progress.dataset;
        const target = Number(version);
        if (!url || !/^[a-f0-9]{32}$/.test(job) || !/^\d+$/.test(version) || !Number.isSafeInteger(target)) return;
        if ((state === 'ready' || state === 'failed') && !new URLSearchParams(window.location.search).has('restart')) return;

        const status = progress.querySelector('[role="status"]');
        const recovery = progress.querySelector('[data-config-restart-recovery]');
        // The agent can spend 255 seconds completing preflight, restart, health and audit.
        const deadline = Date.now() + 300000;
        const pending = {
            accepted: t('已受理重启，正在等待服务停止。', 'Restart accepted. Waiting for the service to stop.'),
            restarting: t('服务正在重启，访问可能短暂中断。', 'The service is restarting. Access may be briefly interrupted.'),
            checking: t('正在检查服务健康和运行版本。', 'Checking service health and the running version.'),
            busy: t('已有重启任务，请等待完成。', 'A restart is already in progress. Wait for it to finish.'),
        };

        function update(text, state = 'pending') {
            if (status.textContent.trim() !== text) status.textContent = text;
            status.classList.remove('config-pending', 'config-failure', 'config-success');
            status.classList.add(`config-${state}`);
            recovery.hidden = state !== 'failure';
        }

        async function poll() {
            if (Date.now() >= deadline) {
                update(t('等待重启结果超时，请核对服务状态。', 'Timed out waiting for the restart result. Check the service status.'), 'failure');
                return;
            }

            const controller = new AbortController();
            const timeout = window.setTimeout(() => controller.abort(), 5000);
            try {
                const response = await fetch(url, {
                    credentials: 'same-origin',
                    headers: {Accept: 'application/json'},
                    cache: 'no-store',
                    redirect: 'manual',
                    signal: controller.signal,
                });
                if (response.status === 401 || response.status === 403 || response.type === 'opaqueredirect') {
                    update(t('当前会话无法查看重启状态。请重新登录后核对运行版本。', 'This session cannot view restart status. Sign in again to check the running version.'));
                    return;
                }
                if (!response.ok) throw new Error();
                const result = await response.json();
                if (result.published_version > target || (result.id && result.id !== job)) {
                    update(t('配置版本或重启任务已更新。请刷新页面查看最新状态。', 'The configuration version or restart job has changed. Refresh the page to check the current status.'));
                    return;
                }
                if (result.id === job && result.version === target) {
                    if (result.state === 'ready' && result.running_version === target && result.published_version === target) {
                        update(t('服务已恢复，正在运行已发布版本。', 'The service is back online and running the published version.'), 'success');
                        const page = new URL(window.location.href);
                        page.searchParams.delete('restart');
                        page.searchParams.delete('restart_target');
                        window.location.replace(page.href);
                        return;
                    }
                    if (result.state === 'failed') {
                        update(t('重启或配置验证失败。请核对服务状态和日志。', 'Restart or configuration verification failed. Check the service status and logs.'), 'failure');
                        return;
                    }
                    if (result.state === 'ready') {
                        update(pending.checking);
                    } else if (Object.hasOwn(pending, result.state)) {
                        update(pending[result.state]);
                    }
                } else if (result.state === 'busy') {
                    update(pending.busy);
                } else if (result.state === 'unavailable' || result.state === 'idle') {
                    update(t('暂时无法读取重启状态，正在重试。', 'Could not read the restart status. Retrying.'));
                }
            } catch {
                update(t('暂时无法读取重启状态，正在重试。', 'Could not read the restart status. Retrying.'));
            } finally {
                window.clearTimeout(timeout);
            }
            window.setTimeout(poll, 2000);
        }

        poll();
    }
})();
