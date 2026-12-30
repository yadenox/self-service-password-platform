(() => {
    const root = document.querySelector('[data-deployment-yaml]');
    if (!root) return;
    const editor = root.querySelector('[data-yaml-content]');
    const kind = root.querySelector('[data-yaml-kind] strong');
    const kindHelp = root.querySelector('[data-yaml-kind-help]');
    const file = root.querySelector('[data-yaml-file]');
    const importButton = root.querySelector('[data-yaml-import]');
    const currentButton = root.querySelector('[data-yaml-source]');
    const example = root.querySelector('[data-yaml-example]');
    const download = root.querySelector('[data-yaml-download]');
    const validate = root.querySelector('[data-yaml-validate]');
    const status = root.querySelector('[data-yaml-status]');
    const coveredChanges = root.querySelector('[data-yaml-covered]');
    const reauth = root.querySelector('[data-yaml-reauth]');
    const maxBytes = Number(root.dataset.maxBytes);
    const encoder = new TextEncoder();
    const decoder = new TextDecoder('utf-8', {fatal: true, ignoreBOM: true});
    const changeKind = /^(?:\uFEFF)?(?:kind|'kind'|"kind")[ \t]*:[ \t]+(?:sspp-deployment-changes-v[12](?=[ \t]|\r?$)|'sspp-deployment-changes-v[12]'|"sspp-deployment-changes-v[12]")[ \t]*(?:#[^\r\n]*)?\r?$/m;
    let imported;
    let pending;
    let saved = '';

    root.querySelector('[data-yaml-work]').hidden = false;
    importButton.hidden = false;
    currentButton.hidden = false;

    function feedback(message = '', state = '', covered = []) {
        status.textContent = message;
        status.dataset.state = state;
        status.hidden = !message;
        reauth.hidden = state !== 'reauth';
        coveredChanges.replaceChildren();
        for (const item of covered) {
            const row = document.createElement('li');
            row.textContent = `${item.path} · ${item.source}`;
            coveredChanges.append(row);
        }
        coveredChanges.hidden = !covered.length;
    }

    function documentType() {
        return imported?.type === 'patch' || changeKind.test(editor.value) ? 'patch' : 'full';
    }

    function confirmLeave(event) {
        window.SSPPLoading?.cancelNavigation();
        event.preventDefault();
        event.returnValue = true;
    }

    function syncButtons() {
        const filled = Boolean(editor.value.trim());
        const patch = documentType() === 'patch';
        download.disabled = !filled;
        validate.disabled = !filled || Boolean(pending);
        currentButton.disabled = Boolean(pending);
        kind.textContent = patch ? '部署变更文件' : '完整部署配置';
        download.textContent = patch ? '下载部署变更文件' : '下载完整 YAML';
        kindHelp.textContent = patch
            ? '请保留指纹、保留标记和已有目录代号。应用前需用合并工具生成完整 YAML。'
            : '本地导入与官方样例可作为完整配置编辑。';
        window.removeEventListener('beforeunload', confirmLeave);
        if (editor.value !== saved) window.addEventListener('beforeunload', confirmLeave);
    }

    function loadDocument(bytes, type) {
        if (bytes.byteLength > maxBytes) {
            feedback('YAML 文件不能超过 512 KiB。', 'error');
            return;
        }
        const text = decoder.decode(bytes);
        const bom = text.startsWith('\uFEFF');
        editor.value = bom ? text.slice(1) : text;
        imported = {
            bytes,
            baseline: editor.value,
            type,
            bom,
            crlf: text.includes('\r\n') && !text.replaceAll('\r\n', '').includes('\n'),
        };
        imported.type = documentType();
        editor.dispatchEvent(new Event('yaml-loaded'));
        saved = editor.value;
        syncButtons();
        feedback(imported.type === 'patch' ? '已载入部署变更文件。' : '已载入完整 YAML。', 'success');
        editor.focus({preventScroll: true});
        editor.setSelectionRange(0, 0);
        editor.scrollTop = 0;
        editor.scrollLeft = 0;
    }

    function confirmReplace() {
        return editor.value === saved || window.confirm('载入文件会替换当前编辑内容。请确认已下载需要保留的修改。');
    }

    async function send(url, options, handleResponse) {
        if (pending) return;
        const controller = new AbortController();
        pending = controller;
        syncButtons();
        const finish = window.SSPPLoading?.begin(options.method === 'POST' ? '正在校验 YAML…' : '正在加载 YAML…');
        const timeout = window.setTimeout(() => controller.abort(), 15000);
        try {
            const response = await fetch(url, {
                ...options,
                credentials: 'same-origin', cache: 'no-store', redirect: 'manual', signal: controller.signal,
            });
            if (response.type === 'opaqueredirect' || response.status === 401 || response.status === 403) {
                feedback('请重新验证管理身份，再返回此页操作。', 'reauth');
                return;
            }
            await handleResponse(response);
        } catch {
            if (pending === controller) feedback('暂时无法完成操作。请检查连接后重试。', 'error');
        } finally {
            window.clearTimeout(timeout);
            finish?.();
            if (pending === controller) pending = null;
            syncButtons();
        }
    }

    function loadFromService(source, type) {
        if (pending || !confirmReplace()) return;
        const original = editor.value;
        feedback('正在载入文件…');
        send(`?source=${source}`, {}, async response => {
            const contentType = response.headers.get('Content-Type') || '';
            if (!response.ok || !contentType.startsWith('application/yaml')) {
                if (source === 'current' && contentType.startsWith('application/json')) {
                    const result = await response.json();
                    if (typeof result.message === 'string') {
                        feedback(result.message, 'error');
                        return;
                    }
                }
                feedback(source === 'current' ? '无法生成当前部署的变更文件。可导入本地 YAML。' : '无法取得官方样例。', 'error');
                return;
            }
            const bytes = await response.arrayBuffer();
            if (editor.value !== original) {
                feedback('本次载入已取消，当前编辑内容已保留。');
                return;
            }
            loadDocument(bytes, type);
        });
    }

    importButton.addEventListener('click', () => { if (confirmReplace()) file.click(); });
    file.addEventListener('change', async () => {
        const selected = file.files[0];
        file.value = '';
        if (!selected) return;
        if (selected.size > maxBytes) {
            feedback('YAML 文件不能超过 512 KiB。', 'error');
            return;
        }
        try {
            const original = editor.value;
            const bytes = await selected.arrayBuffer();
            if (editor.value === original) loadDocument(bytes);
        } catch {
            feedback('无法读取文件，请选择 UTF-8 编码的 YAML。', 'error');
        }
    });
    example.addEventListener('click', event => {
        event.preventDefault();
        loadFromService('example', 'full');
    });
    currentButton.addEventListener('click', () => loadFromService('current', 'patch'));

    editor.addEventListener('input', () => {
        feedback();
        syncButtons();
    });

    download.addEventListener('click', () => {
        let content = editor.value;
        if (imported?.crlf) content = content.replaceAll('\n', '\r\n');
        if (imported?.bom) content = '\uFEFF' + content;
        const bytes = imported?.baseline === editor.value ? imported.bytes : encoder.encode(content);
        const url = URL.createObjectURL(new Blob([bytes], {type: 'application/yaml'}));
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = documentType() === 'patch' ? 'sspp-deployment-changes.yaml' : 'config.yaml';
        anchor.click();
        saved = editor.value;
        syncButtons();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    });

    validate.addEventListener('click', () => {
        const text = editor.value;
        const type = documentType();
        const body = encoder.encode(text);
        if (body.length > maxBytes) {
            feedback('YAML 文件不能超过 512 KiB。', 'error');
            return;
        }
        feedback('正在校验 YAML 结构…');
        send(`?document=${type}`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/octet-stream',
                'X-CSRFToken': root.querySelector('[name="csrfmiddlewaretoken"]').value,
                Accept: 'application/json',
            },
            body,
        }, async response => {
            const result = await response.json();
            if (editor.value !== text || documentType() !== type) return;
            if (typeof result.message !== 'string') throw new Error();
            const success = response.ok && result.ok;
            const covered = success && Array.isArray(result.covered_changes) ? result.covered_changes : [];
            feedback(result.message, covered.length ? 'warning' : success ? 'success' : 'error', covered);
        });
    });

    window.addEventListener('pagehide', () => {
        pending?.abort();
        pending = null;
        imported = null;
        editor.value = '';
        editor.dispatchEvent(new Event('yaml-loaded'));
        file.value = '';
        saved = '';
        feedback();
        syncButtons();
    });
    syncButtons();
})();
