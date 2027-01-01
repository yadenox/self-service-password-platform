(() => {
    'use strict';

    // An outline for navigation only. Parsing, merging and validation stay on the server.
    function outline(text) {
        const stack = [];
        const rows = [];
        let scalar = -1;
        const lines = text.split('\n');
        lines.forEach((line, index) => {
            if (/^\s*(#|$)/.test(line)) return;
            const indent = line.search(/\S/);
            if (scalar >= 0 && indent > scalar) return;
            scalar = -1;
            while (stack.length && stack.at(-1).indent >= indent) stack.pop().end = index;
            const match = line.match(/^ *(?:([\w-]+)|'([\w-]+)'|"([\w-]+)"):(?:\s+(.*)|$)/);
            if (!match || stack.length >= 20) return;
            const key = match[1] || match[2] || match[3];
            const parent = stack.at(-1);
            const path = parent ? parent.path + '.' + key : key;
            const row = {key, path, line: index, end: lines.length, indent, children: []};
            (parent ? parent.children : rows).push(row);
            if (!match[4] || match[4].startsWith('#')) stack.push(row);
            else if (/^[|>]/.test(match[4])) scalar = indent;
        });
        return rows;
    }

    function insert(text, patches) {
        const lines = text.split('\n');
        for (const patch of patches) lines.splice(patch.line, 0, patch.text);
        return lines.join('\n');
    }

    function lineHints(rows, hints) {
        const result = new Map();
        function visit(row) {
            const note = Object.hasOwn(hints, row.path) ? hints[row.path] : '';
            if (note) result.set(row.line, row.path + ' · ' + note);
            row.children.forEach(visit);
        }
        rows.forEach(visit);
        return result;
    }

    if (typeof document === 'undefined') {
        module.exports = {outline, insert, lineHints};
        return;
    }
    const t = globalThis.SSPPI18n?.t ?? (chinese => chinese);

    const byId = id => document.getElementById(id);
    const editor = byId('config-yaml-draft');
    if (!editor || !byId('document-tools')) return;
    const {labels, sections, hints = {}} = JSON.parse(byId('document-tools').textContent);
    const search = byId('document-search');
    const tree = byId('document-tree');
    const open = new Set();
    const original = editor.defaultValue.split('\n');
    const initial = new Map(outline(editor.defaultValue).map(row =>
        [row.path, original.slice(row.line, row.end).join('\n')]));

    const guide = byId('field-reference');
    let notes = new Map();
    function showHint() {
        if (!guide) return;
        const line = editor.value.slice(0, editor.selectionStart).split('\n').length - 1;
        guide.textContent = notes.get(line) || t('点击左侧键名或将光标移到配置键所在行，查看填写说明。', 'Select a key on the left or place the cursor on its line to see field help.');
    }

    function jump(line) {
        const lines = editor.value.split('\n');
        const offset = lines.slice(0, line).join('\n').length + (line ? 1 : 0);
        editor.focus({preventScroll: true});
        editor.setSelectionRange(offset, offset + lines[line].length);
        showHint();
        editor.scrollTop = Math.max(0, line - 3) * parseFloat(getComputedStyle(editor).lineHeight);
        editor.scrollIntoView({block: 'center'});
    }

    function renderTree() {
        const term = search.value.trim().toLowerCase();
        const lines = editor.value.split('\n');
        const fragment = document.createDocumentFragment();
        const button = (label, action) => {
            const el = document.createElement('button');
            el.type = 'button';
            el.className = 'quiet';
            el.textContent = label;
            el.addEventListener('click', action);
            return el;
        };
        function render(row, depth, matched) {
            const label = labels[row.path] || '';
            const hit = matched || (row.path + ' ' + label).toLowerCase().includes(term);
            const children = row.children.map(child => render(child, depth + 1, hit)).filter(Boolean);
            if (!hit && !children.length) return null;
            const branch = document.createElement('div');
            const entry = document.createElement('div');
            entry.className = 'document-entry';
            const target = button(row.key, () => jump(row.line));
            target.title = [row.path, label].filter(Boolean).join(' · ');
            if (label) target.setAttribute('aria-label', target.title);
            if (!depth && initial.get(row.path) !== lines.slice(row.line, row.end).join('\n')) {
                target.textContent += ' •';
                target.title += t('（未保存）', ' (unsaved)');
            }
            branch.append(entry);
            if (children.length) {
                const list = document.createElement('div');
                list.className = 'document-children';
                list.append(...children);
                const toggle = button('', () => {
                    if (list.hidden) open.add(row.path);
                    else open.delete(row.path);
                    show(list.hidden);
                });
                const show = expanded => {
                    list.hidden = !expanded;
                    toggle.textContent = expanded ? '▾' : '▸';
                    toggle.setAttribute('aria-expanded', String(expanded));
                };
                toggle.setAttribute('aria-label', t(`展开或折叠 ${row.key}`, `Expand or collapse ${row.key}`));
                show(!!term || open.has(row.path));
                entry.append(toggle);
                branch.append(list);
            }
            entry.append(target);
            return branch;
        }
        const rows = outline(editor.value);
        if (guide) {
            notes = lineHints(rows, hints);
            showHint();
        }
        for (const row of rows) {
            const branch = render(row, 0, false);
            if (branch) fragment.append(branch);
        }
        tree.replaceChildren(fragment.childNodes.length ? fragment : t('未找到匹配的配置键', 'No matching configuration keys'));
    }

    let timer;
    editor.addEventListener('input', () => {
        clearTimeout(timer);
        timer = setTimeout(renderTree, 200);
    });
    if (guide) {
        guide.hidden = false;
        for (const event of ['click', 'keyup', 'select']) editor.addEventListener(event, showHint);
    }
    search.addEventListener('input', renderTree);
    renderTree();
    byId('document-nav').hidden = false;

    const picker = byId('document-section');
    const message = byId('section-result');
    const submit = byId('section-insert');
    function preview() {
        message.textContent = '';
        byId('section-example').textContent = sections[picker.selectedIndex].text;
    }
    if (sections.length) {
        for (const item of sections) picker.add(new Option(item.label, item.id));
        picker.addEventListener('change', preview);
        preview();
        byId('add-section').hidden = false;
    }
    submit.addEventListener('click', async () => {
        const source = editor.value;
        const group = picker.value;
        submit.disabled = true;
        message.textContent = t('正在检查配置段…', 'Checking the configuration section…');
        try {
            const body = new FormData();
            body.set('action', 'insert-section');
            body.set('group', group);
            body.set('yaml_text', source);
            const response = await fetch(editor.form.getAttribute('action'), {
                method: 'POST', mode: 'same-origin',
                headers: {'X-CSRFToken': editor.form.elements.csrfmiddlewaretoken.value},
                body,
                signal: AbortSignal.timeout(15000)
            });
            const plan = await response.json();
            if (!response.ok) {
                message.textContent = plan.error || t('请检查配置后重试。', 'Check the configuration and try again.');
                return;
            }
            if (editor.readOnly || editor.value !== source || picker.value !== group) {
                message.textContent = t('内容已改变，请重新添加。', 'The content has changed. Add the section again.');
                return;
            }
            if (plan.patches.length) {
                editor.value = insert(source, plan.patches);
                editor.dispatchEvent(new Event('input', {bubbles: true}));
                message.textContent = t('已补入缺少的字段，尚未保存。请核对示例值。', 'Missing fields were added to the unsaved draft. Review the example values.');
            } else {
                message.textContent = t('示例字段均已存在，已定位到原配置。', 'All example fields are already present. The editor has moved to them.');
            }
            byId('add-section').open = false;
            jump(plan.line);
        } catch {
            message.textContent = t('未能添加配置段，请检查登录状态或网络连接。', 'Could not add the configuration section. Check your sign-in status or network connection.');
        } finally {
            submit.disabled = false;
        }
    });

    const filter = byId('credential-search');
    if (filter) {
        const credentials = byId('document-credentials');
        byId('credentials-link').addEventListener('click', () => { credentials.open = true; });
        filter.hidden = false;
        filter.addEventListener('keydown', event => {
            if (event.key === 'Enter') event.preventDefault();
        });
        filter.addEventListener('input', () => {
            const term = filter.value.trim().toLowerCase();
            let heading;
            let count = 0;
            for (const item of credentials.querySelectorAll('.credential-heading, [data-credential]')) {
                if (!item.hasAttribute('data-credential')) {
                    heading = item;
                    heading.hidden = true;
                } else {
                    item.hidden = !item.dataset.credential.toLowerCase().includes(term) && !item.querySelector('input').value;
                    if (!item.hidden) {
                        heading.hidden = false;
                        count++;
                    }
                }
            }
            byId('credential-empty').hidden = !!count;
        });
    }
})();
