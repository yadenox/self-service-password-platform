(() => {
    'use strict';

    const t = globalThis.SSPPI18n?.t ?? (chinese => chinese);

    function decode(value) {
        const base64 = value.replace(/-/g, '+').replace(/_/g, '/');
        return Uint8Array.from(atob(base64), character => character.charCodeAt(0));
    }

    function encode(buffer) {
        const binary = Array.from(new Uint8Array(buffer), byte => String.fromCharCode(byte)).join('');
        return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    }

    function supported() {
        return Boolean(window.isSecureContext && window.PublicKeyCredential && navigator.credentials);
    }

    function descriptors(entries) {
        return entries.map(entry => ({...entry, id: decode(entry.id)}));
    }

    function browserOptions(options, create) {
        const browser = window.PublicKeyCredential;
        const parse = create ? browser.parseCreationOptionsFromJSON : browser.parseRequestOptionsFromJSON;
        if (typeof parse === 'function') {
            return parse.call(browser, options);
        }
        const result = {...options, challenge: decode(options.challenge)};
        if (create) {
            result.user = {...options.user, id: decode(options.user.id)};
            if (options.excludeCredentials) {
                result.excludeCredentials = descriptors(options.excludeCredentials);
            }
        } else if (options.allowCredentials) {
            result.allowCredentials = descriptors(options.allowCredentials);
        }
        return result;
    }

    function credentialJSON(credential, create) {
        if (typeof credential.toJSON === 'function') {
            return credential.toJSON();
        }
        const source = credential.response;
        const response = {clientDataJSON: encode(source.clientDataJSON)};
        if (create) {
            response.attestationObject = encode(source.attestationObject);
        } else {
            response.authenticatorData = encode(source.authenticatorData);
            response.signature = encode(source.signature);
            response.userHandle = source.userHandle === null ? null : encode(source.userHandle);
        }
        return {
            id: credential.id,
            rawId: encode(credential.rawId),
            type: credential.type,
            response,
            clientExtensionResults: credential.getClientExtensionResults(),
        };
    }

    async function ceremony(options, create) {
        if (!supported()) {
            throw new Error(t('当前浏览器或站点不支持通行密钥。', 'This browser or site does not support passkeys.'));
        }
        const method = create ? 'create' : 'get';
        const credential = await navigator.credentials[method]({publicKey: browserOptions(options, create)});
        if (!credential) {
            throw new Error(t('未完成通行密钥验证。', 'Passkey verification did not complete.'));
        }
        return credentialJSON(credential, create);
    }

    window.SSPPPasskeys = {get: options => ceremony(options, false), supported};

    async function post(url, formData) {
        const controller = new AbortController();
        const timeout = window.setTimeout(() => controller.abort(), 30000);
        const finish = window.SSPPLoading?.begin(t('正在验证通行密钥…', 'Verifying the passkey…'));
        try {
            const response = await fetch(url, {
                method: 'POST', signal: controller.signal, credentials: 'same-origin', body: formData,
                headers: {'Accept': 'application/json'},
            });
            if (!response.ok || !response.headers.get('content-type')?.includes('application/json')) {
                throw new Error(t('操作失败，请返回安全中心后重试', 'The action failed. Return to the security center and try again.'));
            }
            const result = await response.json();
            if (!result.success) {
                throw new Error(result.message || t('操作失败，请重试', 'The action failed. Try again.'));
            }
            return result.data;
        } catch (error) {
            if (controller.signal.aborted) throw new Error(t('请求超时，请刷新页面后核对结果。', 'The request timed out. Refresh the page to check the result.'));
            throw error;
        } finally {
            window.clearTimeout(timeout);
            finish?.();
        }
    }

    function bindForm(form, callback, status) {
        form.hidden = false;
        form.addEventListener('submit', async event => {
            event.preventDefault();
            if (form.elements.password.disabled) {
                return;
            }
            const data = new FormData(form);
            const button = form.querySelector('button[type="submit"]');
            form.elements.password.value = '';
            form.elements.password.disabled = true;
            button.disabled = true;
            status.hidden = true;
            try {
                await callback(data);
                window.location.reload();
            } catch (error) {
                status.textContent = error instanceof DOMException ? t('未完成设备验证，请重试。', 'Device verification did not complete. Try again.') : error.message;
                status.hidden = false;
                status.focus();
            } finally {
                form.elements.password.disabled = false;
                button.disabled = false;
            }
        });
    }

    const register = document.getElementById('passkey-register');
    const remove = document.getElementById('passkey-remove');
    const status = document.getElementById('passkey-result');
    if (register && supported()) {
        bindForm(register, async data => {
            const pending = await post(register.action, data);
            data.delete('password');
            const credential = await ceremony(pending.public_key, true);
            data.set('challenge_id', pending.challenge_id);
            data.set('response', JSON.stringify(credential));
            await post(register.dataset.finishUrl, data);
        }, status);
    } else if (register) {
        status.textContent = t('当前浏览器或站点不支持添加通行密钥。', 'This browser or site does not support adding passkeys.');
        status.hidden = false;
    }
    if (remove) {
        bindForm(remove, data => post(remove.action, data), status);
    }
})();
