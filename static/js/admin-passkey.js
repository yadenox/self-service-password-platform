(() => {
    'use strict';

    const supported = Boolean(window.isSecureContext && window.PublicKeyCredential && navigator.credentials);
    const status = document.getElementById('admin-passkey-status');

    function decode(value) {
        return Uint8Array.from(atob(value.replace(/-/g, '+').replace(/_/g, '/')), byte => byte.charCodeAt(0));
    }

    function encode(buffer) {
        const binary = Array.from(new Uint8Array(buffer), byte => String.fromCharCode(byte)).join('');
        return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    }

    function browserOptions(options, registering) {
        const browser = window.PublicKeyCredential;
        const parse = registering ? browser.parseCreationOptionsFromJSON : browser.parseRequestOptionsFromJSON;
        if (typeof parse === 'function') {
            return parse.call(browser, options);
        }
        const result = {...options, challenge: decode(options.challenge)};
        if (registering) {
            result.user = {...options.user, id: decode(options.user.id)};
        }
        for (const name of ['excludeCredentials', 'allowCredentials']) {
            if (options[name]) {
                result[name] = options[name].map(credential => ({...credential, id: decode(credential.id)}));
            }
        }
        return result;
    }

    function credentialJSON(credential, registering) {
        if (typeof credential.toJSON === 'function') {
            return credential.toJSON();
        }
        const source = credential.response;
        const response = {clientDataJSON: encode(source.clientDataJSON)};
        if (registering) {
            response.attestationObject = encode(source.attestationObject);
        } else {
            response.authenticatorData = encode(source.authenticatorData);
            response.signature = encode(source.signature);
            response.userHandle = source.userHandle === null ? null : encode(source.userHandle);
        }
        return {id: credential.id, rawId: encode(credential.rawId), type: credential.type, response};
    }

    async function post(url, data) {
        const controller = new AbortController();
        const timeout = window.setTimeout(() => controller.abort(), 30000);
        const finish = window.SSPPLoading?.begin('正在验证通行密钥…');
        try {
            const response = await fetch(url, {
                method: 'POST', signal: controller.signal, credentials: 'same-origin', body: data, headers: {Accept: 'application/json'},
            });
            if (!response.headers.get('Content-Type')?.includes('application/json')) {
                throw new Error('操作未完成。请刷新页面后重试。');
            }
            const result = await response.json();
            if (!response.ok || !result.success) {
                throw new Error(result.message || '操作未完成，请重试。');
            }
            return result.data;
        } catch (error) {
            if (controller.signal.aborted) throw new Error('请求超时，请刷新页面后核对结果。');
            throw error;
        } finally {
            window.clearTimeout(timeout);
            finish?.();
        }
    }

    for (const form of document.querySelectorAll('form[data-passkey-action]')) {
        const action = form.dataset.passkeyAction;
        if (!supported && action !== 'remove') {
            if (action === 'register') {
                status.textContent = '当前浏览器或站点不支持添加通行密钥。';
                status.hidden = false;
            }
            continue;
        }
        form.hidden = false;
        form.addEventListener('submit', async event => {
            event.preventDefault();
            const button = form.querySelector('button[type="submit"]');
            if (button.disabled) return;
            const data = new FormData(form);
            const code = form.elements.namedItem('code');
            if (code) code.value = '';
            button.disabled = true;
            status.hidden = true;
            try {
                const initial = await post(form.action, data);
                if (action !== 'remove') {
                    data.delete('code');
                    const registering = action === 'register';
                    const method = registering ? 'create' : 'get';
                    const credential = await navigator.credentials[method]({
                        publicKey: browserOptions(initial.public_key, registering),
                    });
                    if (!credential) throw new Error('未完成设备验证，请重试。');
                    data.set('challenge_id', initial.challenge_id);
                    data.set('response', JSON.stringify(credentialJSON(credential, registering)));
                    const final = await post(form.dataset.finishUrl, data);
                    if (action === 'login') {
                        window.location.assign(final.redirect);
                        return;
                    }
                }
                window.location.reload();
            } catch (error) {
                status.textContent = error instanceof DOMException ? '未完成设备验证，请重试。' : error.message;
                status.hidden = false;
                status.focus();
            } finally {
                button.disabled = false;
            }
        });
    }
})();
