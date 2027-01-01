import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {test} from 'node:test';
import {chromium} from 'playwright';

const rows = Array.from({length: 36}, (_, index) => {
    const field = `settings.field_${String(index + 1).padStart(2, '0')}`;
    const status = index % 2 ? 'Ready' : 'Waiting';
    return `<tr><th scope="row" data-local-search>${field}<span hidden>hidden-detail-needle</span></th>
        <td data-local-filter="status">${status}</td><td>visible-value-not-in-search</td></tr>`;
}).join('');

test('local table search, filters and linked pagination only use declared visible cells', async t => {
    const script = await readFile(new URL('../../static/js/table-pagination.js', import.meta.url));
    const css = await readFile(new URL('../../static/css/ui-components.css', import.meta.url));
    const server = createServer((request, response) => {
        if (request.url === '/pagination.js') {
            response.setHeader('Content-Type', 'application/javascript');
            response.end(script);
        } else if (request.url === '/tables.css') {
            response.setHeader('Content-Type', 'text/css');
            response.end(`${css}\n[hidden] { display: none !important; }`);
        } else {
            response.setHeader('Content-Type', 'text/html; charset=utf-8');
            response.end(`<!doctype html><html lang="en"><head><link rel="stylesheet" href="/tables.css"></head>
<body><form action="/unexpected-submit">
<div class="data-table-panel"><div class="table-wrap">
<table id="records" data-local-pagination data-pagination-top-label="Top pages" data-pagination-bottom-label="Bottom pages"
  data-pagination-range="Showing {start}–{end} of {total}" data-pagination-total="Rows shown: {total}"
  data-pagination-page-size="Rows per page" data-pagination-previous="Previous page" data-pagination-next="Next page"
  data-pagination-search="Search" data-pagination-search-placeholder="Search field names" data-pagination-all="All"
  data-pagination-clear="Clear filters" data-pagination-empty="No matching rows.">
<thead><tr><th scope="col">Field</th><th scope="col" data-local-filter="status">Status</th><th scope="col">Value</th></tr></thead>
<tbody>${rows}</tbody></table></div></div></form>
<script src="/pagination.js" type="module"></script></body></html>`);
        }
    });
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    t.after(() => new Promise(resolve => server.close(resolve)));
    const browser = await chromium.launch({executablePath: process.env.SSPP_CHROMIUM_BIN});
    t.after(() => browser.close());
    const page = await browser.newPage();
    const url = `http://127.0.0.1:${server.address().port}/`;
    await page.goto(url);

    const panel = page.locator('.data-table-panel');
    const top = panel.locator('.pagination-top');
    const bottom = panel.locator('.pagination-bottom');
    const search = panel.getByRole('searchbox', {name:'Search'});
    const status = panel.getByRole('combobox', {name:'Status'});
    const visibleRows = () => panel.locator('tbody tr:not([hidden]):not(.data-table-empty)').count();
    await search.waitFor();
    assert.equal(await visibleRows(), 10);
    assert.equal(await top.locator('.pagination-count').textContent(), 'Showing 1–10 of 36');

    await bottom.getByRole('button', {name:'Next page'}).press('Enter');
    assert.equal(await top.locator('[aria-current="page"]').textContent(), '2');
    assert.equal(await bottom.locator('.pagination-count').textContent(), 'Showing 11–20 of 36');
    await top.getByRole('combobox', {name:'Rows per page'}).selectOption('25');
    assert.equal(await bottom.getByRole('combobox', {name:'Rows per page'}).inputValue(), '25');
    assert.equal(await visibleRows(), 25);
    await bottom.getByRole('button', {name:'Next page'}).press('Enter');
    assert.equal(await bottom.locator('.pagination-count:focus').count(), 1);
    assert.equal(await top.locator('.pagination-count').textContent(), 'Showing 26–36 of 36');

    await status.selectOption('Ready');
    assert.equal(await visibleRows(), 18);
    await search.fill('FIELD_0');
    assert.equal(await visibleRows(), 4);
    await search.press('Enter');
    assert.equal(page.url(), url);
    assert.equal(await top.getByText('Rows shown: 4').isVisible(), true);
    assert.equal(await top.getByRole('button', {name:'Next page'}).isVisible(), false);
    assert.equal(await bottom.isVisible(), false);

    for (const needle of ['visible-value-not-in-search', 'hidden-detail-needle', 'Waiting']) {
        await search.fill(needle);
        assert.equal(await visibleRows(), 0);
        assert.equal(await top.isVisible(), false);
        assert.equal(await bottom.isVisible(), false);
        assert.equal(await panel.getByText('No matching rows.').isVisible(), true);
    }
    await panel.getByRole('button', {name:'Clear filters'}).click();
    assert.equal(await search.evaluate(input => input === document.activeElement), true);
    assert.equal(await visibleRows(), 25);
    assert.equal(await panel.locator('tbody tr').count(), 36);
});
