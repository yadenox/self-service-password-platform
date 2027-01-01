import { ConfigDraft } from './config-draft.mjs';
import { changeSensitiveHint, fieldSensitiveHint, previewValue } from './config-display.mjs';
import { expandedForStorage, expandedFromStorage, groupWithinRealm, menuRealms, menuSections, selectedGroup } from './config-menu.mjs';
import { createTranslator } from './i18n.js';
import { mountSchemaForm } from './schema-form.jsx';
import { paginateTable } from '../../static/js/table-pagination.js';

const busyJob = state => state === 'applying' || state === 'recovering';
const expandedMenuKey = 'sspp.schema-form.expanded-categories';
const menuIconPaths = {
    globe: 'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM2 12h20M12 2c2.6 2.7 4 6.2 4 10s-1.4 7.3-4 10c-2.6-2.7-4-6.2-4-10s1.4-7.3 4-10Z',
    shield: 'M12 22s7-3.3 7-9V5l-7-3-7 3v8c0 5.7 7 9 7 9Z',
    server: 'M4 3h16a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM4 13h16a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-4a2 2 0 0 1 2-2ZM6 7h.1M6 17h.1m4-10h8m-8 10h8',
    key: 'M16 2a6 6 0 0 0-5.6 8L3 17.4V22h4.6v-3H11v-3h1.6l1.4-1.4A6 6 0 1 0 16 2ZM17 7h.1',
    link: 'M10 14l4-4m-5 7-2 2a3.6 3.6 0 0 1-5-5l5-5a3.6 3.6 0 0 1 5 0m3-2 2-2a3.6 3.6 0 0 1 5 5l-5 5a3.6 3.6 0 0 1-5 0',
    check: 'm4 12 5 5L20 6',
    bell: 'M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9ZM10 21a2.5 2.5 0 0 0 4 0',
    'message-square': 'M4 4h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H8l-6 4V6a2 2 0 0 1 2-2ZM7 9h10M7 13h6',
    puzzle: 'M4 4h6v2a2 2 0 0 0 4 0V4h6v6h-2a2 2 0 0 0 0 4h2v6h-6v-2a2 2 0 0 0-4 0v2H4v-6h2a2 2 0 0 0 0-4H4V4Z',
};

class RequestError extends Error {
    constructor(code, message, status, errors = []) {
        super(message);
        this.code = code;
        this.status = status;
        this.errors = errors;
    }
}

function element(tag, text = '', className = '') {
    const item = document.createElement(tag);
    if (text) item.textContent = text;
    if (className) item.className = className;
    return item;
}

function button(text, action, className = '') {
    const item = element('button', text, className);
    item.type = 'button';
    item.addEventListener('click', action);
    return item;
}

function startConfigForm(root) {
    const find = name => root.querySelector(`[data-form-${name}]`);
    const list = find('list');
    const search = find('search');
    const editor = find('editor');
    const title = find('title');
    const feedback = find('feedback');
    const previewButton = find('preview');
    const refreshButton = find('refresh');
    const draftCount = find('draft-count');
    const review = find('review');
    const reauth = find('reauth');
    const backups = find('backups');
    const sidebar = find('module');
    const menuToggle = find('menu-toggle');
    const menuClose = find('menu-close');
    const drawer = find('drawer');
    const scope = find('scope');
    const changedOnly = find('changed-only');
    const discardAll = find('discard');
    const discardModule = find('discard-module');
    const publication = find('state');
    const scroll = find('scroll');
    if (![list, search, editor, title, feedback, previewButton, refreshButton, review].every(Boolean)) return;

    const locale = root.dataset.locale || document.documentElement.lang || 'zh-hans';
    const t = createTranslator(locale);
    const mobileMenu = window.matchMedia('(max-width: 58rem)');
    const actionUrl = new URL(root.dataset.actionUrl || location.href, location.href);
    const documentUrl = new URL(root.dataset.documentUrl || root.dataset.indexUrl || actionUrl, location.href);
    documentUrl.searchParams.set('document', '1');
    function lookupUrl(flag) {
        const url = new URL(actionUrl);
        url.searchParams.set(flag, '1');
        return url;
    }

    let actor = root.dataset.actor || '';
    let csrf = root.dataset.csrf || root.querySelector('[name="csrfmiddlewaretoken"]')?.value || '';
    let needsToken = false;
    let snapshot;
    let draft;
    let selected;
    let renderer;
    let renderedGroupId;
    let errors = [];
    let viewDialog;
    let generation = 0;
    let busy = false;
    let applyPending = false;
    let pendingCredentialHints = new Map();
    let conflict = false;
    let unknownSubmission = false;
    let pollTimer;
    let polling = false;
    let terminalJob;
    let expanded;
    let realmNames = new Map();
    const sidebarPosition = sidebar ? document.createComment('Configuration menu') : null;
    if (sidebarPosition) sidebar.before(sidebarPosition);

    function notify(message, level = '') {
        feedback.textContent = message;
        feedback.hidden = !message;
        feedback.classList.toggle('config-success', level === 'success');
        feedback.classList.toggle('config-failure', level === 'error');
        feedback.classList.toggle('config-pending', level === 'pending');
    }

    function closeReview() {
        if (viewDialog?.open) viewDialog.close();
        review.replaceChildren();
        viewDialog = undefined;
    }

    function isReadOnly() {
        return Boolean(snapshot?.read_only || polling || applyPending);
    }

    function isLocked() {
        return Boolean(isReadOnly() || conflict || unknownSubmission);
    }

    function activeGroup() {
        return snapshot?.uiSchema.groups.find(group => group.id === selected);
    }

    function renderPublication() {
        if (!publication || !snapshot) return;
        const state = terminalJob || snapshot.job?.state;
        let flag = 'default';
        let label = 'publication.ready';
        if (snapshot.read_only) {
            flag = 'readonly';
            label = 'publication.readonly';
        } else if (conflict || unknownSubmission || ['failed', 'restored', 'conflict', 'unknown'].includes(state)) {
            flag = 'error';
            label = 'publication.error';
        } else if (polling || applyPending || snapshot.pending) {
            flag = 'pending';
            label = 'publication.pending';
        } else if (draft.edits.size) {
            flag = 'pending';
            label = 'publication.draft';
        } else if (state === 'succeeded') {
            flag = 'success';
            label = 'publication.success';
        }
        publication.dataset.state = flag;
        publication.textContent = t(label);
        publication.hidden = false;
    }

    function updateDiscardButton(control, count) {
        if (!control) return;
        control.hidden = !count;
        control.disabled = !count || busy || polling;
    }

    function updateActions() {
        const editCount = draft?.edits.size || 0;
        previewButton.disabled = !snapshot || !editCount || busy || isLocked();
        if (snapshot) previewButton.hidden = Boolean(snapshot.read_only);
        refreshButton.disabled = busy || polling;
        if (draftCount) {
            draftCount.hidden = !editCount;
            draftCount.textContent = editCount ? t(editCount === 1 ? 'editor.changeCountOne' : 'editor.changeCountMany', {count: editCount}) : '';
        }
        if (changedOnly) {
            if (!editCount) changedOnly.checked = false;
            changedOnly.disabled = !editCount;
        }
        updateDiscardButton(discardAll, editCount);
        updateDiscardButton(discardModule, draft?.countEdits(activeGroup()?.fields || []) || 0);
        renderPublication();
        editor.setAttribute('aria-busy', busy || polling ? 'true' : 'false');
    }

    async function request(url, body) {
        if (url.origin !== location.origin) throw new RequestError('unavailable', '', 0);
        const mutating = body !== undefined;
        const response = await fetch(url.href, {
            method: mutating ? 'POST' : 'GET',
            credentials: 'same-origin', mode: 'same-origin', cache: 'no-store', redirect: 'manual',
            headers: mutating ? {'Accept': 'application/json', 'Content-Type': 'application/json', 'X-CSRFToken': csrf}
                : {'Accept': 'application/json'},
            body: mutating ? JSON.stringify(body) : undefined,
            signal: AbortSignal.timeout(mutating ? 30000 : 8000),
        });
        if (response.type === 'opaqueredirect' || response.redirected || response.status === 401) {
            throw new RequestError('reauth_required', '', response.status);
        }
        const contentType = response.headers.get('Content-Type') || '';
        const result = contentType.toLowerCase().includes('application/json') ? await response.json() : null;
        if (response.status === 403 && !result?.code) throw new RequestError('reauth_required', '', 403);
        if (!response.ok || !result || typeof result !== 'object') {
            throw new RequestError(result?.code, result?.error, response.status, result?.errors);
        }
        return result;
    }

    function verifyActor(value) {
        const current = String(value ?? '');
        if (!current || actor && current !== actor) throw new RequestError('actor_changed', '', 403);
        actor = current;
    }

    async function post(payload) {
        if (needsToken) {
            const login = await request(lookupUrl('csrf'));
            verifyActor(login.actor);
            if (!login.token) throw new RequestError('reauth_required', '', 403);
            csrf = login.token;
            needsToken = false;
            if (reauth) reauth.hidden = true;
        }
        return request(actionUrl, payload);
    }

    function showError(error, {applying = false} = {}) {
        const message = error instanceof RequestError ? error.message : '';
        if (error.code === 'reauth_required') {
            needsToken = true;
            closeReview();
            if (reauth) reauth.hidden = false;
            notify(t('errors.reauthenticate'), 'error');
        } else if (error.code === 'actor_changed') {
            conflict = true;
            draft?.clearSensitiveEdits();
            closeReview();
            notify(t('errors.actorChanged'), 'error');
        } else if (error.code === 'read_only') {
            if (snapshot) snapshot.read_only = true;
            closeReview();
            notify(message || t('errors.readOnly'), 'error');
        } else if (error.code === 'conflict') {
            conflict = true;
            closeReview();
            notify(t('errors.conflict'), 'error');
        } else if (error.code === 'preview_invalid') {
            closeReview();
            notify(message || t('errors.previewExpired'), 'error');
        } else if (applying && (!error.status || error.status >= 500)) {
            unknownSubmission = true;
            closeReview();
            notify(t('errors.unknownSubmission'), 'error');
        } else {
            showFieldErrors(error.errors);
            notify(message || t('errors.requestFailed'), 'error');
        }
    }

    function showFieldErrors(items) {
        errors = Array.isArray(items) ? items.filter(item => item && typeof item === 'object').map(item => ({
            path: item.path,
            message: item.message || t(item.code === 'required' ? 'validation.required' : 'validation.invalid'),
        })) : [];
        const path = errors.find(item => typeof item.path === 'string' && draft?.canEdit(item.path) && draft.isVisible(item.path))?.path;
        const group = path && snapshot.uiSchema.groups.find(item => item.fields.includes(path));
        if (!group) return;

        closeReview();
        search.value = '';
        if (changedOnly) changedOnly.checked = false;
        if (scope && group.realm && scope.value && scope.value !== group.realm) scope.value = group.realm;
        selectGroup(group.id);
        requestAnimationFrame(() => {
            if (selected !== group.id) return;
            const row = Array.from(editor.querySelectorAll('[data-field-path]')).find(item => item.dataset.fieldPath === path);
            row?.scrollIntoView({block: 'nearest'});
        });
    }

    function rememberExpanded() {
        try {
            sessionStorage.setItem(expandedMenuKey, expandedForStorage(expanded, snapshot.uiSchema.groups));
        } catch { /* The menu still works where browser storage is unavailable. */ }
    }

    function renderScopes() {
        if (!scope || !snapshot) return;
        const previous = scope.value;
        scope.replaceChildren(new Option(t('editor.allRealms'), ''), ...Array.from(realmNames, ([id, label]) => new Option(label, id)));
        const show = realmNames.size > 1 || (realmNames.size === 1 && !realmNames.has('default'));
        scope.value = show && realmNames.has(previous) ? previous : '';
        scope.disabled = !show;
        const wrapper = scope.closest('.schema-directory-scope') || scope;
        wrapper.hidden = !show;
    }

    function selectScope() {
        if (!snapshot) return;
        const group = groupWithinRealm(snapshot.uiSchema.groups, draft, activeGroup(), scope.value);
        if (group?.id !== selected) {
            search.value = '';
            updateSelected(group, {remember: true});
            renderEditor();
            updateActions();
            scroll?.scrollTo({top: 0});
        }
        renderList();
    }

    function addMenuIcon(parent, name) {
        if (!Object.hasOwn(menuIconPaths, name)) return;
        const namespace = 'http://www.w3.org/2000/svg';
        const icon = document.createElementNS(namespace, 'svg');
        icon.setAttribute('class', 'config-form-module-icon');
        icon.setAttribute('viewBox', '0 0 24 24');
        icon.setAttribute('fill', 'none');
        icon.setAttribute('stroke', 'currentColor');
        icon.setAttribute('stroke-width', '1.7');
        icon.setAttribute('stroke-linecap', 'round');
        icon.setAttribute('stroke-linejoin', 'round');
        icon.setAttribute('aria-hidden', 'true');
        const path = document.createElementNS(namespace, 'path');
        path.setAttribute('d', menuIconPaths[name]);
        icon.append(path);
        parent.append(icon);
    }

    function addChangeIndicator(parent, count, key) {
        if (!count) return;
        const mark = element('span', String(count), 'config-form-module-changes');
        mark.setAttribute('aria-label', t(key, {count}));
        parent.append(mark);
    }

    function renderList() {
        if (!snapshot) return;
        const query = search.value.trim();
        const sections = menuSections(snapshot.uiSchema.groups, draft, {
            query, realm: scope?.value, changedOnly: changedOnly?.checked && draft.edits.size > 0,
        });
        const focused = list.contains(document.activeElement) ? document.activeElement.dataset : null;
        const scrollTop = list.scrollTop;
        const content = document.createDocumentFragment();
        let restoreFocus;
        for (const section of sections) {
            const category = element('details', '', 'config-form-module-group');
            category.open = Boolean(query) || expanded.has(section.id);
            const heading = element('summary', '', 'config-form-module-summary');
            heading.dataset.menuCategory = section.id;
            addMenuIcon(heading, section.icon);
            heading.append(element('span', section.label || t('editor.modules')));
            addChangeIndicator(heading, section.changes, 'editor.categoryChanges');
            if (focused?.menuCategory === section.id) restoreFocus = heading;
            category.append(heading);

            const items = element('div', '', 'config-form-module-items');
            for (const group of section.groups) {
                const item = button('', () => selectGroup(group.id), 'config-form-module-button');
                item.dataset.menuGroup = group.id;
                const label = group.label || group.id;
                item.append(element('span', label, 'config-form-module-label'));
                const realm = realmNames.get(group.realm);
                if (realm && !label.toLocaleLowerCase().includes(realm.toLocaleLowerCase())) {
                    item.append(element('span', realm, 'config-form-module-realm'));
                }
                addChangeIndicator(item, group.changes, 'editor.moduleChanges');
                if (group.id === selected) item.setAttribute('aria-current', 'true');
                if (focused?.menuGroup === group.id && category.open) restoreFocus = item;
                items.append(item);
            }
            category.append(items);
            heading.addEventListener('click', event => {
                // Save before another filter or edit can rebuild the directory.
                event.preventDefault();
                category.open = !category.open;
                if (query) return;
                if (category.open) expanded.add(section.id);
                else expanded.delete(section.id);
                rememberExpanded();
            });
            content.append(category);
        }
        if (!sections.length) content.append(element('p', t('editor.noResults')));
        list.replaceChildren(content);
        list.scrollTop = scrollTop;
        if (focused && restoreFocus) restoreFocus.focus({preventScroll: true});
    }

    function updateSelected(group, {remember = false} = {}) {
        selected = group?.id;
        if (group) expanded.add(group.category || 'modules');
        if (remember && group) rememberExpanded();
        for (const input of document.querySelectorAll('input[name="group"][data-config-language-group]')) {
            input.value = selected || '';
        }
        if (actionUrl.origin !== location.origin || actionUrl.pathname !== location.pathname) return;
        const url = new URL(actionUrl);
        url.search = '';
        url.searchParams.set('mode', 'form');
        if (group) url.searchParams.set('group', group.id);
        if (url.href !== location.href) history.replaceState(history.state, '', url);
    }

    function selectGroup(id) {
        const group = snapshot?.uiSchema.groups.find(item => item.id === id && draft.visiblePaths(item.fields).length);
        if (!group) return;
        updateSelected(group, {remember: true});
        renderList();
        renderEditor();
        updateActions();
        focusEditor();
    }

    function focusEditor() {
        closeDrawer({focus: false});
        scroll?.scrollTo({top: 0});
        title.focus({preventScroll: true});
        if (mobileMenu.matches) title.scrollIntoView({block: 'start'});
    }

    function syncMenuToggle() {
        menuToggle?.setAttribute('aria-expanded', String(Boolean(drawer?.open)));
    }

    function closeDrawer({focus = true} = {}) {
        if (!drawer?.open) return;
        drawer.close();
        sidebarPosition?.after(sidebar);
        syncMenuToggle();
        if (focus) menuToggle?.focus({preventScroll: true});
    }

    function toggleMenu() {
        if (!mobileMenu.matches || !drawer || !sidebar) return;
        if (drawer.open) {
            closeDrawer();
        } else {
            drawer.append(sidebar);
            drawer.showModal();
            syncMenuToggle();
            search.focus();
        }
    }

    function discardEdits(group) {
        if (!draft || busy || polling) return;
        const count = group ? draft.countEdits(group.fields) : draft.edits.size;
        if (!count) return;
        const prompt = group ? t('actions.confirmDiscardModule', {name: group.label || group.id}) : t('actions.confirmDiscard');
        if (!window.confirm(prompt) || !draft.discard(group?.fields)) return;
        afterEdit();
        if (!isLocked()) notify(t('actions.discarded'), 'success');
    }

    function fieldMetadata(path) {
        const source = draft.sources.get(path) || {};
        const action = draft.edits.get(path)?.action;
        const readOnly = isReadOnly();
        const badges = {
            deployment: t('source.deployment'),
            environment: t('source.environment'),
            inherited: t('source.inherited'),
            default: t('source.default'),
            unset: t('source.unset'),
        };
        let badge = badges[source.source] || badges.unset;
        if (source.configured && draft.isWriteOnly(path)) {
            badge += t('source.credentialConfigured');
        }
        if (action === 'remove') badge = t('source.resetPending');
        let credentialHint;
        if (readOnly && pendingCredentialHints.has(path)) {
            credentialHint = pendingCredentialHints.get(path);
        } else if (action !== 'remove' && draft.isSensitive(path)) {
            credentialHint = fieldSensitiveHint(path, source);
        }
        return {...draft.fields.get(path), badge, credentialHint, canReset: !readOnly && draft.canReset(path), changed: Boolean(action)};
    }

    function afterEdit() {
        generation += 1;
        errors = [];
        closeReview();
        if (!isLocked()) notify('');
        const available = selectedGroup(snapshot.uiSchema.groups, draft, selected);
        if (available?.id !== selected) updateSelected(available);
        renderList();
        renderEditor();
        updateActions();
    }

    function renderEditor() {
        if (!snapshot) return;
        const group = activeGroup();
        if (renderer && renderedGroupId !== group?.id) {
            renderer.destroy();
            renderer = undefined;
        }
        if (!group) return;
        const label = group.label || group.id;
        const realm = realmNames.get(group.realm);
        title.textContent = realm && !label.toLocaleLowerCase().includes(realm.toLocaleLowerCase()) ? `${label} · ${realm}` : label;
        const paths = draft.visiblePaths(group.fields);
        const schema = {
            ...snapshot.dataSchema,
            properties: Object.fromEntries(paths.map(path => {
                const property = {...draft.properties.get(path)};
                delete property.default;
                return [path, property];
            })),
            required: (snapshot.dataSchema.required || []).filter(path => paths.includes(path) && draft.edits.get(path)?.action === 'set'),
        };
        const uiSchema = {
            groups: [{...group, fields: paths}],
            fields: Object.fromEntries(paths.map(path => [path, fieldMetadata(path)])),
        };
        const readOnly = isReadOnly();
        const dataPaths = readOnly ? paths.filter(path => !draft.isSensitive(path) && !pendingCredentialHints.has(path)) : paths;
        const options = {
            schema, uiSchema, data: draft.view(dataPaths), locale, errors, readOnly,
            onChange(data, {path} = {}) {
                if (selected !== group.id || isReadOnly()) return;
                const fieldPath = Array.isArray(path) ? path[0] : path;
                if (draft.updateFromForm(paths, data, fieldPath)) afterEdit();
            },
            onReset(path) {
                if (selected === group.id && !isReadOnly() && draft.reset(path)) afterEdit();
            },
        };
        if (renderer) renderer.update(options);
        else renderer = mountSchemaForm(editor, options);
        renderedGroupId = group.id;
    }

    function previewTable(changes) {
        const table = element('table', '', 'config-form-diff');
        const headers = element('tr');
        const columns = [t('preview.field'), t('preview.current'), t('preview.proposed')];
        for (const [index, label] of columns.entries()) {
            const cell = element('th', label);
            cell.scope = 'col';
            if (index === 0) cell.dataset.localFilter = 'field';
            headers.append(cell);
        }
        const head = element('thead');
        head.append(headers);
        const rows = element('tbody');
        for (const change of changes) {
            const row = element('tr');
            const name = element('th');
            name.scope = 'row';
            name.dataset.localSearch = '';
            name.dataset.localFilter = 'field';
            name.append(element('code', change.path));
            row.append(name);
            const sensitive = draft.isSensitive(change.path);
            for (const phase of ['before', 'after']) {
                const cell = element('td');
                cell.append(element('code', previewValue(change, phase, {sensitive, t})));
                row.append(cell);
            }
            rows.append(row);
        }
        table.append(head, rows);
        return table;
    }

    function showPreview(result, payload, previewGeneration) {
        if (result.revision !== snapshot.revision) throw new RequestError('conflict', '', 409);
        if (!Array.isArray(result.diff) || typeof result.proof !== 'string') throw new RequestError('unavailable', '', 503);
        if (!result.diff.length && !result.hidden_changes) {
            notify(t('preview.noChanges'));
            return;
        }

        closeReview();
        const dialog = element('dialog', '', 'config-form-review');
        viewDialog = dialog;
        const heading = element('h2', t('preview.heading'));
        heading.id = 'config-form-review-title';
        dialog.setAttribute('aria-labelledby', heading.id);
        dialog.append(heading);
        let table;
        if (result.diff.length) {
            dialog.append(element('p', t('preview.changeTotal', {count: result.diff.length})));
            table = previewTable(result.diff);
            table.id = 'config-form-review-diff';
            const viewport = element('div', '', 'table-wrap');
            viewport.tabIndex = 0;
            viewport.setAttribute('role', 'region');
            viewport.setAttribute('aria-label', t('preview.heading'));
            viewport.append(table);
            const panel = element('div', '', 'data-table-panel');
            panel.append(viewport);
            dialog.append(panel);
        }
        if (result.hidden_changes) {
            dialog.append(element('p', t('preview.otherChanges')));
        }
        const prompt = element('p', t('preview.applyHelp'));
        const form = element('form');
        const noteLabel = element('label', t('preview.note'));
        const note = element('input');
        note.type = 'text';
        note.maxLength = 100;
        note.autocomplete = 'off';
        noteLabel.append(note);
        const actions = element('div', '', 'config-form-actions');
        const confirm = element('button', t('actions.applyAndRestart'));
        confirm.type = 'submit';
        const cancel = button(t('actions.backToEditing'), closeReview, 'quiet');
        actions.append(confirm, cancel);
        form.append(prompt, noteLabel, actions);
        dialog.append(form);
        dialog.addEventListener('cancel', event => {
            event.preventDefault();
            if (!applyPending) closeReview();
        });
        form.addEventListener('submit', async event => {
            event.preventDefault();
            if (busy || isLocked() || generation !== previewGeneration || snapshot.revision !== result.revision) return;
            confirm.disabled = cancel.disabled = note.disabled = true;
            const label = confirm.textContent;
            confirm.textContent = t('status.applying');
            pendingCredentialHints = new Map(result.diff
                .filter(change => change.secret || change.after_reference !== undefined || draft.isSensitive(change.path))
                .map(change => [change.path, changeSensitiveHint(change, 'after')]));
            await perform(t('status.submitting'), async () => {
                const response = await post({...payload, action: 'apply', proof: result.proof, note: note.value.trim()});
                if (typeof response.job !== 'string' || !response.job) throw new RequestError('unavailable', '', 503);
                generation += 1;
                draft = new ConfigDraft(snapshot);
                closeReview();
                watchJob(response.job);
            }, {applying: true});
            if (!polling) pendingCredentialHints.clear();
            if (dialog.open) {
                confirm.textContent = label;
                confirm.disabled = cancel.disabled = note.disabled = false;
            }
        });
        review.append(dialog);
        dialog.showModal();
        if (table) {
            paginateTable(table, {
                label: t('preview.pagination'), top: t('preview.topPagination'), bottom: t('preview.bottomPagination'),
                range: t('preview.pageRange'), total: t('preview.pageTotal'), pageSize: t('preview.pageSize'),
                previous: t('preview.previousPage'), next: t('preview.nextPage'),
                search: t('preview.search'), searchPlaceholder: t('preview.searchPlaceholder'),
                all: t('preview.allFields'), clear: t('preview.clearFilters'), empty: t('preview.emptyResults'),
            });
        }
        cancel.focus();
    }

    async function perform(message, work, {applying = false} = {}) {
        if (busy) return;
        busy = true;
        applyPending = applying;
        updateActions();
        if (applying) renderEditor();
        notify(message, 'pending');
        try {
            await work();
        } catch (error) {
            showError(error, {applying});
        } finally {
            busy = false;
            applyPending = false;
            renderEditor();
            renderBackups();
            updateActions();
        }
    }

    function previewEdits() {
        if (!draft || !draft.edits.size || busy || isLocked()) return;
        const {changes, remove, missing} = draft.patch();
        if (missing.length) {
            const group = snapshot.uiSchema.groups.find(item => item.fields.includes(missing[0]));
            errors = missing.map(path => ({path, message: t('errors.missingValue')}));
            if (group) selectGroup(group.id);
            notify(t('errors.missingEdits'), 'error');
            return;
        }
        if (renderer?.validate() === false) {
            notify(t('errors.invalidFields'), 'error');
            return;
        }
        const payload = {revision: snapshot.revision, changes, remove};
        const previewGeneration = generation;
        void perform(t('status.preparingPreview'), async () => {
            let response;
            try {
                response = await post({...payload, action: 'preview'});
            } catch (error) {
                if (error.code === 'invalid' && generation !== previewGeneration) return;
                throw error;
            }
            if (generation === previewGeneration) {
                notify('');
                showPreview(response, payload, previewGeneration);
            }
        });
    }

    function renderBackups() {
        if (!backups || !snapshot) return;
        backups.replaceChildren();
        backups.closest('.schema-form-backups')?.toggleAttribute('hidden', Boolean(snapshot.read_only));
        if (snapshot.read_only) return;
        const backup = button(t('actions.backup'), () => {
            if (busy || isLocked()) return;
            void perform(t('status.backingUp'), async () => {
                const result = await post({action: 'backup', revision: snapshot.revision});
                if (result.revision !== snapshot.revision) throw new RequestError('conflict', '', 409);
                if (Array.isArray(result.backups)) snapshot.backups = result.backups;
                notify(result.notice || t('status.backedUp'), 'success');
            });
        }, 'quiet');
        backup.disabled = isLocked();
        backups.append(backup);
        if (!snapshot.backups?.length) return;
        const items = element('ul', '', 'config-form-backup-list');
        for (const item of snapshot.backups) {
            const row = element('li');
            const label = item.time ? `${item.time} UTC` : item.name;
            row.append(element('span', label));
            const restore = button(t('actions.compareAndRestore'), () => {
                if (busy || isLocked()) return;
                if (draft.edits.size && !window.confirm(t('actions.confirmRestore'))) return;
                const payload = {revision: snapshot.revision, backup: item.name};
                const previewGeneration = generation;
                void perform(t('status.comparingBackup'), async () => {
                    const response = await post({...payload, action: 'history'});
                    if (generation === previewGeneration) {
                        notify('');
                        showPreview(response, payload, previewGeneration);
                    }
                });
            }, 'quiet');
            restore.disabled = isLocked();
            row.append(restore);
            items.append(row);
        }
        backups.append(items);
    }

    async function loadSnapshot({preserveFeedback = false} = {}) {
        const incoming = await request(documentUrl);
        verifyActor(incoming.actor);
        if (typeof incoming.revision !== 'string' || !incoming.revision || !incoming.dataSchema?.properties
            || !Array.isArray(incoming.uiSchema?.groups)) throw new RequestError('unavailable', '', 503);
        const requested = selected || new URLSearchParams(location.search).get('group');
        snapshot = incoming;
        pendingCredentialHints.clear();
        realmNames = menuRealms(incoming.uiSchema.groups);
        for (const banner of root.querySelectorAll('[data-form-initial-status]')) banner.hidden = true;
        draft = new ConfigDraft(incoming);
        generation += 1;
        conflict = unknownSubmission = false;
        terminalJob = undefined;
        errors = [];
        closeReview();
        if (!expanded) {
            try {
                expanded = expandedFromStorage(sessionStorage.getItem(expandedMenuKey), incoming.uiSchema.groups);
            } catch {
                expanded = new Set();
            }
        }
        updateSelected(selectedGroup(incoming.uiSchema.groups, draft, requested));
        renderScopes();
        renderList();
        renderEditor();
        renderBackups();
        updateActions();
        if (busyJob(incoming.job?.state) && incoming.job.id && !incoming.read_only) {
            watchJob(incoming.job.id);
        } else if (!preserveFeedback) {
            if (incoming.read_only) notify(t('errors.readOnly'));
            else if (['restored', 'failed', 'conflict'].includes(incoming.job?.state)) notify(jobMessages[incoming.job.state], 'error');
            else if (incoming.pending) {
                notify(t('status.diskDiffers'), 'pending');
            } else notify('');
        }
    }

    const jobMessages = {
        applying: t('job.applying'),
        recovering: t('job.recovering'),
        succeeded: t('job.succeeded'),
        restored: t('job.restored'),
        failed: t('job.failed'),
        conflict: t('job.conflict'),
    };

    function watchJob(jobId) {
        window.clearTimeout(pollTimer);
        const deadline = Date.now() + 480000;
        polling = true;
        renderEditor();
        renderBackups();
        updateActions();
        notify(jobMessages.applying, 'pending');

        async function finish(state) {
            polling = false;
            const message = jobMessages[state] || t('job.unverified');
            try {
                await loadSnapshot({preserveFeedback: true});
                if (!polling) {
                    terminalJob = state;
                    notify(message, state === 'succeeded' ? 'success' : 'error');
                    updateActions();
                }
            } catch (error) {
                // The old revision must not be applied while the refreshed file cannot be read.
                unknownSubmission = true;
                showError(error, {applying: true});
                renderEditor();
                renderBackups();
                updateActions();
            }
        }

        async function poll() {
            if (Date.now() >= deadline) {
                polling = false;
                unknownSubmission = true;
                notify(t('job.timeout'), 'error');
                renderEditor();
                renderBackups();
                updateActions();
                return;
            }
            try {
                const result = await request(lookupUrl('status'));
                if (result.id !== jobId) return finish('unknown');
                if (Object.hasOwn(jobMessages, result.state) && !busyJob(result.state)) return finish(result.state);
                if (busyJob(result.state)) notify(jobMessages[result.state], 'pending');
            } catch (error) {
                if (error.code === 'reauth_required') showError(error);
                else notify(t('job.retry'), 'pending');
            }
            pollTimer = window.setTimeout(poll, 2500);
        }

        pollTimer = window.setTimeout(poll, 1500);
    }

    search.addEventListener('input', renderList);
    scope?.addEventListener('change', selectScope);
    changedOnly?.addEventListener('change', renderList);
    discardAll?.addEventListener('click', () => discardEdits());
    discardModule?.addEventListener('click', () => {
        const group = activeGroup();
        if (group) discardEdits(group);
    });
    menuToggle?.addEventListener('click', toggleMenu);
    menuClose?.addEventListener('click', () => closeDrawer());
    if (sidebar && menuToggle) {
        menuToggle.hidden = false;
        if (menuClose) menuClose.hidden = false;
    }
    sidebar?.querySelector('.schema-form-skip')?.addEventListener('click', event => {
        if (!drawer?.open) return;
        event.preventDefault();
        focusEditor();
    });
    drawer?.addEventListener('cancel', event => {
        event.preventDefault();
        closeDrawer();
    });
    drawer?.addEventListener('click', event => {
        if (event.target === drawer) closeDrawer();
    });
    mobileMenu.addEventListener('change', event => {
        if (!event.matches && drawer?.open) {
            closeDrawer({focus: false});
            search.focus({preventScroll: true});
        } else if (event.matches && sidebar?.contains(document.activeElement)) {
            menuToggle?.focus({preventScroll: true});
        }
    });
    syncMenuToggle();
    previewButton.addEventListener('click', previewEdits);
    refreshButton.addEventListener('click', () => {
        if (busy || polling) return;
        if (draft?.edits.size && !window.confirm(t('actions.confirmReload'))) return;
        void perform(t('status.loading'), loadSnapshot);
    });
    window.addEventListener('beforeunload', event => {
        if (!draft?.edits.size) return;
        event.preventDefault();
        event.returnValue = '';
    });
    window.addEventListener('pagehide', () => {
        if (draft?.clearSensitiveEdits()) {
            generation += 1;
            renderer?.destroy();
            renderer = undefined;
        }
        closeReview();
    });
    window.addEventListener('pageshow', event => {
        if (event.persisted) {
            renderEditor();
            updateActions();
        }
    });
    void perform(t('status.loading'), loadSnapshot);
}

const root = document.querySelector('[data-config-form]');
if (root) startConfigForm(root);
