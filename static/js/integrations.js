(() => {
    const t = globalThis.SSPPI18n?.t ?? (chinese => chinese);

    const copyFeedback = document.getElementById('integration-copy-feedback');
    document.querySelectorAll('[data-copy-field]').forEach(button => {
        const field = document.getElementById(button.dataset.copyField);
        if (!field) return;
        button.hidden = false;
        button.addEventListener('click', async () => {
            let copied = false;
            try {
                if (navigator.clipboard) {
                    await navigator.clipboard.writeText(field.value);
                    copied = true;
                }
            } catch {
                // The browser may deny clipboard access.
            }
            if (!copied) {
                field.focus();
                field.select();
                try { copied = document.execCommand('copy'); } catch { copied = false; }
                if (copied) button.focus();
            }
            window.SSPPUI.toast(copyFeedback, copied ? t('已复制到剪贴板。', 'Copied to the clipboard.') : t('已选中内容，请手动复制。', 'Copy the selected text.'));
        });
    });

    document.querySelectorAll('[data-integration-check]').forEach(form => {
        const submit = form.querySelector('button[type="submit"]');
        const feedback = form.querySelector('[role="status"]');
        form.hidden = false;
        form.addEventListener('submit', async event => {
            event.preventDefault();
            if (submit.disabled) return;
            submit.disabled = true;
            delete feedback.dataset.success;
            feedback.textContent = t('正在检查应用令牌接口…', 'Checking the application token endpoint…');
            const controller = new AbortController();
            const finish = window.SSPPLoading?.begin(feedback.textContent);
            const timeout = window.setTimeout(() => controller.abort(), 15000);
            try {
                const response = await fetch(form.action, {
                    method: 'POST',
                    credentials: 'same-origin',
                    redirect: 'error',
                    headers: {Accept: 'application/json'},
                    body: new URLSearchParams(new FormData(form)),
                    signal: controller.signal,
                });
                const result = await response.json();
                if (typeof result.message !== 'string') throw new TypeError();
                feedback.textContent = result.message;
                feedback.dataset.success = String(response.ok && result.success === true);
            } catch {
                feedback.textContent = t('暂时无法取得检测结果，请稍后重试。', 'Could not retrieve the check result. Try again in a moment.');
                feedback.dataset.success = 'false';
            } finally {
                window.clearTimeout(timeout);
                finish?.();
                submit.disabled = false;
            }
        });
    });
})();
