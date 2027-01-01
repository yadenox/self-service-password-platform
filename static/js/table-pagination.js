const pageSizes = [10, 25, 50, 100];

function text(cell) {
    if (!cell || !cell.getClientRects().length || cell.getAttribute('aria-hidden') === 'true') return '';
    return cell.innerText.replace(/\s+/g, ' ').trim();
}

export function paginateTable(table, labels) {
    const body = table.tBodies[0];
    if (!body) return;

    const rows = Array.from(body.rows).filter(row => !row.hidden).map(row => {
        const cells = Array.from(row.cells);
        const filters = new Map(cells.filter(cell => cell.dataset.localFilter).map(cell => [cell.dataset.localFilter, text(cell)]));
        const keywords = cells.filter(cell => cell.hasAttribute('data-local-search')).map(text).join(' ').trim();
        return {row, filters, keywords: keywords.toLocaleLowerCase()};
    });
    const headers = Array.from(table.tHead?.querySelectorAll('th[data-local-filter]') ?? []);
    const filters = headers.map(header => {
        const key = header.dataset.localFilter;
        const values = [...new Set(rows.map(row => row.filters.get(key)).filter(Boolean))];
        return {key, label: text(header), values};
    }).filter(filter => filter.label && filter.values.length > 1);
    const searchable = rows.some(row => row.keywords);
    if (rows.length <= pageSizes[0] && !searchable && !filters.length) return;

    const document = table.ownerDocument;
    const viewport = table.closest('.table-wrap') || table;
    let panel = viewport.closest('.data-table-panel');
    if (!panel) {
        panel = create('div', 'data-table-panel');
        viewport.before(panel);
        panel.append(viewport);
    }

    let start = 0;
    let pageSize = pageSizes[0];
    let search;
    let clear;
    const selections = new Map();
    const pages = [];
    const empty = create('tr', 'data-table-empty');
    const emptyCell = empty.insertCell();
    emptyCell.colSpan = Math.max(1, table.tHead?.rows[0]?.cells.length ?? 0, rows[0]?.row.cells.length ?? 0);
    emptyCell.textContent = labels.empty;

    if (searchable || filters.length) {
        const toolbar = create('div', 'data-table-toolbar');
        const fields = create('div', 'data-table-filters');
        if (searchable) {
            search = create('input');
            search.type = 'search';
            search.placeholder = labels.searchPlaceholder;
            search.addEventListener('input', resetPage);
            search.addEventListener('keydown', event => { if (event.key === 'Enter') event.preventDefault(); });
            fields.append(controlLabel('data-table-search', labels.search, search));
        }
        for (const {key, label, values} of filters) {
            const select = create('select');
            select.add(option(labels.all, ''));
            for (const value of values) select.add(option(value, value));
            select.addEventListener('change', resetPage);
            selections.set(key, select);
            fields.append(controlLabel('data-table-filter', label, select));
        }
        const actions = create('div', 'data-table-actions');
        clear = create('button', 'quiet data-table-clear', labels.clear);
        clear.type = 'button';
        clear.setAttribute('aria-controls', table.id);
        clear.addEventListener('click', () => {
            if (search) search.value = '';
            for (const select of selections.values()) select.value = '';
            resetPage();
            (search || selections.values().next().value)?.focus();
        });
        actions.append(clear);
        toolbar.append(fields, actions);
        panel.prepend(toolbar);
    }

    viewport.before(pagination('top', labels.top || labels.label));
    viewport.after(pagination('bottom', labels.bottom || labels.label));
    render();

    function create(tag, className = '', content = '') {
        const element = document.createElement(tag);
        if (className) element.className = className;
        if (content) element.textContent = content;
        return element;
    }

    function option(label, value) {
        const item = create('option', '', label);
        item.value = value;
        return item;
    }

    function controlLabel(className, label, input) {
        const wrapper = create('label', className);
        input.setAttribute('aria-controls', table.id);
        wrapper.append(create('span', '', label), input);
        return wrapper;
    }

    function pagination(position, label) {
        const container = create('div', `pagination pagination-${position}`);
        const count = create('span', 'pagination-count');
        if (position === 'top') count.setAttribute('role', 'status');
        count.tabIndex = -1;
        const links = create('nav', 'pagination-links');
        links.setAttribute('aria-label', label);
        const current = create('span');
        current.setAttribute('aria-current', 'page');
        const previous = pageButton(labels.previous, -1, count);
        const next = pageButton(labels.next, 1, count);
        const sizes = create('div', 'pagination-sizes');
        const select = create('select');
        for (const size of pageSizes) select.add(option(String(size), String(size)));
        select.addEventListener('change', () => {
            pageSize = Number(select.value);
            resetPage();
        });
        sizes.append(controlLabel('', labels.pageSize, select));
        pages.push({container, position, count, links, current, previous, next, sizes, select});
        links.append(previous, current, next);
        container.append(count, links, sizes);
        return container;
    }

    function pageButton(label, step, count) {
        const button = create('button', 'quiet', label);
        button.type = 'button';
        button.setAttribute('aria-controls', table.id);
        button.addEventListener('click', () => {
            if (button.disabled) return;
            const hadFocus = document.activeElement === button;
            start += step * pageSize;
            render();
            if (hadFocus && button.disabled) count.focus({preventScroll: true});
        });
        return button;
    }

    function resetPage() {
        start = 0;
        render();
    }

    function render() {
        const query = search?.value.toLocaleLowerCase().trim() ?? '';
        const keywords = query ? query.split(/\s+/) : [];
        const active = [...selections].filter(([, select]) => select.value);
        let total = 0;
        for (const entry of rows) {
            const matched = keywords.every(word => entry.keywords.includes(word))
                && active.every(([key, select]) => entry.filters.get(key) === select.value);
            entry.row.hidden = !matched || total < start || total >= start + pageSize;
            if (matched) total += 1;
        }
        if (total) empty.remove();
        else if (empty.parentElement !== body) body.append(empty);
        if (clear) clear.disabled = !query && !active.length;
        const end = Math.min(start + pageSize, total);
        const range = {start: start + 1, end, total};
        const moreThanOnePage = total > pageSize;
        const canResize = total > pageSizes[0];
        for (const {container, position, count, links, current, previous, next, sizes, select} of pages) {
            container.hidden = total === 0 || position === 'bottom' && !canResize;
            links.hidden = !moreThanOnePage;
            sizes.hidden = !canResize;
            select.value = String(pageSize);
            current.textContent = String(Math.floor(start / pageSize) + 1);
            previous.disabled = start === 0;
            next.disabled = end === total;
            count.textContent = (moreThanOnePage ? labels.range : labels.total)
                .replace(/\{(start|end|total)\}/g, (_, key) => range[key]);
        }
    }
}

for (const table of globalThis.document?.querySelectorAll('table[data-local-pagination]') ?? []) {
    const data = table.dataset;
    paginateTable(table, {
        label: data.paginationLabel, top: data.paginationTopLabel, bottom: data.paginationBottomLabel,
        range: data.paginationRange, total: data.paginationTotal, pageSize: data.paginationPageSize,
        previous: data.paginationPrevious, next: data.paginationNext,
        search: data.paginationSearch, searchPlaceholder: data.paginationSearchPlaceholder,
        all: data.paginationAll, clear: data.paginationClear, empty: data.paginationEmpty,
    });
}
