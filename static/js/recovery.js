(function () {
    const t = globalThis.SSPPI18n?.t ?? (chinese => chinese);

    const form = document.querySelector('[data-recovery-passkey]');
    const button = form && form.querySelector('[data-recovery-passkey-start]');
    if (!button) return;

    button.addEventListener('click', async () => {
        const message = form.querySelector('[data-recovery-passkey-message]');
        button.disabled = true;
        message.hidden = true;
        try {
            const options = JSON.parse(document.getElementById('recovery-passkey-options').textContent);
            const credential = await window.SSPPPasskeys.get(options);
            form.elements.response.value = JSON.stringify(credential);
            form.requestSubmit();
        } catch {
            message.textContent = t('未能使用通行密钥验证，请重试或联系 IT 服务台。', 'Could not verify your passkey. Try again or contact your IT help desk.');
            message.hidden = false;
            button.disabled = false;
        }
    });
})();
