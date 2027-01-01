(() => {
    const t = globalThis.SSPPI18n?.t ?? (chinese => chinese);

    const editor = document.querySelector('#config-yaml-draft, [data-yaml-content]');
    if (!editor) return;

    const tools = document.createElement('div');
    tools.className = 'yaml-tools';
    const position = document.createElement('span');
    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'quiet';
    toggle.setAttribute('aria-controls', editor.id);
    tools.append(position, toggle);
    editor.before(tools);

    function resize(expanded) {
        editor.classList.toggle('yaml-expanded', expanded);
        toggle.setAttribute('aria-expanded', String(expanded));
        toggle.textContent = expanded ? t('收起编辑区', 'Collapse editor') : t('展开编辑区', 'Expand editor');
    }
    resize(false);
    toggle.addEventListener('click', () => {
        resize(!editor.classList.contains('yaml-expanded'));
        editor.focus({preventScroll: true});
        tools.scrollIntoView({block: 'nearest'});
    });

    function locate() {
        const before = editor.value.slice(0, editor.selectionStart);
        const row = before.split('\n').length;
        const column = before.length - before.lastIndexOf('\n');
        position.textContent = t(`第 ${row} 行，第 ${column} 列`, `Line ${row}, column ${column}`);
    }
    for (const name of ['input', 'keyup', 'click', 'select', 'yaml-loaded']) editor.addEventListener(name, locate);
    locate();

    editor.addEventListener('keydown', event => {
        if (event.isComposing || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
        if (event.key === 'Escape' && editor.classList.contains('yaml-expanded')) resize(false);
        if (editor.readOnly || event.key !== 'Enter' || editor.selectionStart !== editor.selectionEnd) return;
        const cursor = editor.selectionStart;
        const before = editor.value.slice(0, cursor);
        const line = before.slice(before.lastIndexOf('\n') + 1);
        const indent = line.match(/^ */)[0] + (line.trimEnd().endsWith(':') ? '  ' : '');
        if (!indent) return;
        event.preventDefault();
        editor.setRangeText('\n' + indent, cursor, cursor, 'end');
        editor.dispatchEvent(new Event('input', {bubbles: true}));
    });

    if (editor.id !== 'config-yaml-draft') return;
    const area = document.createElement('div');
    area.className = 'yaml-area';
    const gutter = document.createElement('pre');
    gutter.setAttribute('aria-hidden', 'true');
    editor.before(area);
    area.append(gutter, editor);
    const syncLines = () => {
        const count = editor.value.split('\n').length;
        if (gutter.dataset.count !== String(count)) {
            gutter.textContent = Array.from({length: count}, (_, i) => i + 1).join('\n');
            gutter.dataset.count = String(count);
        }
        gutter.scrollTop = editor.scrollTop;
    };
    editor.addEventListener('scroll', () => { gutter.scrollTop = editor.scrollTop; });
    editor.addEventListener('input', syncLines);
    syncLines();

    const search = document.createElement('div');
    search.hidden = true;
    search.className = 'yaml-find';
    tools.after(search);
    function button(parent, label, action) {
        const control = document.createElement('button');
        control.type = 'button';
        control.className = 'quiet';
        control.textContent = label;
        control.addEventListener('click', action);
        parent.append(control);
        return control;
    }
    const find = document.createElement('input');
    const replacement = document.createElement('input');
    for (const [input, label] of [[find, t('查找文本', 'Find text')], [replacement, t('替换为', 'Replace with')]]) {
        input.type = 'text';
        input.setAttribute('aria-label', label);
        input.placeholder = label;
        input.autocomplete = 'off';
        search.append(input);
    }
    const info = document.createElement('span');
    info.setAttribute('role', 'status');
    function next() {
        if (!find.value) return find.focus();
        let index = editor.value.indexOf(find.value, editor.selectionEnd);
        if (index < 0) index = editor.value.indexOf(find.value);
        info.textContent = index < 0 ? t('未找到', 'No matches') : '';
        if (index < 0) return;
        const row = editor.value.slice(0, index).split('\n').length - 1;
        editor.focus({preventScroll: true});
        editor.setSelectionRange(index, index + find.value.length);
        editor.scrollTop = row * parseFloat(getComputedStyle(editor).lineHeight) - editor.clientHeight / 3;
        locate();
    }
    function openFind(open) {
        search.hidden = !open;
        findToggle.setAttribute('aria-expanded', String(open));
        if (open) {
            const selected = editor.value.slice(editor.selectionStart, editor.selectionEnd);
            if (selected && !selected.includes('\n')) find.value = selected;
            find.select();
            find.focus();
        } else editor.focus();
    }
    const findToggle = button(tools, t('查找与替换', 'Find and replace'), () => openFind(search.hidden));
    tools.append(toggle);
    button(search, t('查找下一个', 'Find next'), next);
    button(search, t('替换当前项', 'Replace current match'), () => {
        if (editor.readOnly) return;
        const selected = editor.value.slice(editor.selectionStart, editor.selectionEnd);
        if (selected && selected === find.value) {
            editor.setRangeText(replacement.value, editor.selectionStart, editor.selectionEnd, 'end');
            editor.dispatchEvent(new Event('input', {bubbles: true}));
        }
        next();
    });
    search.append(info);
    search.addEventListener('keydown', event => {
        if (event.isComposing) return;
        if (event.key === 'Enter' && event.target.tagName === 'INPUT') {
            event.preventDefault();
            next();
        }
        if (event.key === 'Escape') openFind(false);
    });
    editor.addEventListener('keydown', event => {
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'f') {
            event.preventDefault();
            openFind(true);
        }
        if (event.key === 'Escape' && !search.hidden) openFind(false);
    });
    const confirmLeave = event => {
        window.SSPPLoading?.cancelNavigation();
        event.preventDefault();
        event.returnValue = '';
    };
    const stop = () => window.removeEventListener('beforeunload', confirmLeave);
    function updateLeaveWarning() {
        const dirty = editor.hasAttribute('data-unsaved') || editor.value !== editor.defaultValue ||
            editor.form.querySelector('input[type=checkbox]:checked') ||
            Array.from(editor.form.querySelectorAll('input[type=password]')).some(input => input.value);
        if (dirty) window.addEventListener('beforeunload', confirmLeave);
        else stop();
    }
    updateLeaveWarning();
    editor.form.addEventListener('input', updateLeaveWarning);
    editor.form.addEventListener('submit', event => {
        if (!event.defaultPrevented) stop();
    });
    editor.form.addEventListener('file-applied', stop);
})();
