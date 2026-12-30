(function () {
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
            message.textContent = '未能使用通行密钥验证，请重试或联系 IT 服务台。';
            message.hidden = false;
            button.disabled = false;
        }
    });
})();
