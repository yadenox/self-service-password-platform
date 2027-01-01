(() => {
    const t = globalThis.SSPPI18n?.t ?? (chinese => chinese);

    const byId = id => document.getElementById(id);
    const form = byId('file-editor');
    if (form) {
        const editor = byId('config-yaml-draft');
        const feedback = byId('file-feedback');
        const reauth = byId('file-reauth');
        const result = byId('file-result');
        let sending = false;
        let needsToken = false;
        function notify(message, success = false) {
            feedback.className = success ? 'config-feedback config-success' : 'config-feedback';
            feedback.textContent = message;
            feedback.hidden = false;
        }
        function requireLogin() {
            needsToken = true;
            reauth.hidden = false;
            notify(t('请在新标签页验证身份，然后回到此页重试。编辑内容已保留。', 'Verify your identity in a new tab, then return here and try again. Your edits are still in the editor.'));
        }
        byId('file-preview')?.focus();
        editor.addEventListener('input', () => {
            if (byId('file-preview')) {
                result.replaceChildren();
                byId('section-result').textContent = t('内容已改变，请重新预览。', 'The content has changed. Preview it again.');
            }
            feedback.hidden = reauth.hidden = true;
        });
        // Keep the form mounted on authentication, proxy and transport failures.
        form.addEventListener('submit', async event => {
            event.preventDefault();
            if (sending) return;
            const action = event.submitter?.value || 'preview';
            const source = editor.value;
            const url = form.getAttribute('action');
            sending = editor.readOnly = true;
            feedback.hidden = reauth.hidden = true;
            const finish = window.SSPPLoading?.begin(event.submitter?.dataset.loadingMessage);
            try {
                // A new login in a second tab rotates the HttpOnly CSRF cookie.
                if (needsToken) {
                    const auth = await fetch(url + '?csrf=1', {
                        mode: 'same-origin', cache: 'no-store', redirect: 'manual', signal: AbortSignal.timeout(5000)
                    });
                    if (!auth.ok) return requireLogin();
                    const {actor, token} = await auth.json();
                    if (!token || actor !== form.dataset.actor) {
                        return notify(t('当前管理员已改变，请使用原账号重新登录。编辑内容已保留。', 'The administrator account has changed. Sign in as the original administrator. Your edits are still in the editor.'));
                    }
                    for (const field of document.querySelectorAll('input[name="csrfmiddlewaretoken"]')) {
                        field.value = token;
                    }
                    needsToken = false;
                }
                if (editor.value !== source) return;
                const body = new FormData(form);
                body.set('action', action);
                const response = await fetch(url, {
                    method: 'POST', mode: 'same-origin', cache: 'no-store', redirect: 'manual',
                    headers: {Accept: 'application/json'}, body, signal: AbortSignal.timeout(30000)
                });
                if ([401, 403].includes(response.status) || response.type === 'opaqueredirect') return requireLogin();
                if (response.status === 413) {
                    notify(t('请求超过网关大小限制。请检查文件大小，编辑内容已保留。', 'The request exceeded the gateway size limit. Check the file size. Your edits are still in the editor.'));
                    return;
                }
                const data = await response.json();
                if (editor.value !== source) return;
                if (response.ok && data.job) {
                    form.dispatchEvent(new Event('file-applied'));
                    location.replace(url);
                    return;
                }
                if (data.revision) form.elements.revision.value = data.revision;
                if (response.ok && data.preview) {
                    // Server-rendered partial. Django escapes all YAML and backup names.
                    result.innerHTML = data.preview;
                } else {
                    if (response.status === 409 || action !== 'apply') result.replaceChildren();
                    notify(data.error || data.notice || t('请求未完成，编辑内容已保留。', 'The request did not complete. Your edits are still in the editor.'), response.ok);
                }
            } catch {
                notify(action === 'apply'
                    ? t('暂时无法确认提交结果。编辑内容已保留，请先在新标签页核对配置状态。', 'Could not confirm the submission result. Your edits are still in the editor. Check the configuration status in a new tab before retrying.')
                    : t('请求未完成，编辑内容已保留。请稍后重试。', 'The request did not complete. Your edits are still in the editor. Try again in a moment.'));
            } finally {
                sending = editor.readOnly = false;
                finish?.();
                if (!feedback.hidden) feedback.focus();
                else byId('file-preview')?.focus();
            }
        }, true);
    }
    const job = document.getElementById('file-job');
    if (!job) return;
    const end = Date.now() + 480000;
    async function refresh() {
        try {
            const response = await fetch(job.dataset.url + '?status=1', {
                mode: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(5000)
            });
            if (response.redirected || response.status === 403) return location.replace(job.dataset.url);
            if (response.ok) {
                const result = await response.json();
                if (result.id !== job.dataset.id || !['applying', 'recovering'].includes(result.state)) {
                    return location.replace(job.dataset.url);
                }
                if (result.state === 'recovering') job.textContent = t('正在恢复原配置，请稍候。', 'Restoring the previous configuration…');
            }
        } catch { /* Requests can fail during the restart. */ }
        if (Date.now() < end) setTimeout(refresh, 2500);
        else job.textContent = t('暂时无法确认服务状态，请刷新页面或在部署端检查。', 'Could not confirm the service status. Refresh this page or check the deployment.');
    }
    setTimeout(refresh, 2000);
})();
