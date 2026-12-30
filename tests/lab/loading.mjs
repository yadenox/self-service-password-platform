// node --test tests/lab/loading.mjs — synthetic events and clock, no network or browser.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {runInNewContext} from 'node:vm';

const source = name => readFileSync(new URL('../../static/js/' + name, import.meta.url), 'utf8');
function fixture() {
    const timers = new Map(), handlers = new Map(), label = {};
    const overlay = {
        open: false, hidden: true, querySelector: () => label, addEventListener() {},
        showModal() { this.open = true; }, close() { this.open = false; }, removeAttribute() {},
    };
    const location = new URL('https://portal.invalid/account');
    const window = {
        location,
        setTimeout(fn, ms) { timers.set(fn, ms); return fn; },
        clearTimeout(fn) { timers.delete(fn); },
        addEventListener(name, fn, capture) {
            if (!handlers.has(name)) handlers.set(name, []);
            if (capture) handlers.get(name).unshift(fn);
            else handlers.get(name).push(fn);
        },
    };
    const ctx = {window, location, URL, AbortController, setTimeout: window.setTimeout,
        clearTimeout: window.clearTimeout, document: {getElementById: () => overlay,
            readyState: 'loading', addEventListener() {}}};
    runInNewContext(source('loading.js'), ctx);
    runInNewContext(source('app.js'), ctx);
    function emit(name, props = {}) {
        const event = {button: 0, preventDefault() { this.defaultPrevented = true; },
            stopImmediatePropagation() { this.stop = true; }, ...props};
        for (const fn of handlers.get(name)) { fn(event); if (event.stop) break; }
        return !!event.defaultPrevented;
    }
    function tick(ms) {
        for (const [fn, delay] of [...timers]) {
            if (!timers.has(fn)) continue;
            if (delay > ms) timers.set(fn, delay - ms);
            else { timers.delete(fn); fn(); }
        }
    }
    return {ctx, overlay, label, tick, emit, loading: window.SSPPLoading, request: window.SSPPApp.request};
}
const link = (href, attrs = {}) => ({href, dataset: {}, hasAttribute: () => false, closest() { return this; }, ...attrs});
const form = {action: '/settings', method: 'post', getAttribute(name) { return this[name]; }, dataset: {}, hasAttribute: () => false};

test('short requests do not flash, concurrent tasks release independently', () => {
    const {overlay, tick, label, loading} = fixture();
    const short = loading.begin();
    tick(199);
    short();
    tick(1);
    assert.equal(overlay.open, false);
    const first = loading.begin('first');
    tick(150);
    const second = loading.begin('second');
    tick(50);
    assert.equal(overlay.open, true);
    assert.equal(label.textContent, 'first');
    first(); first();
    assert.equal(label.textContent, 'second');
    second();
    assert.equal(overlay.hidden, true);
});

test('navigation blocks double click immediately, recovers after cancellation, timeout and page restore', () => {
    const {emit, tick, overlay, loading} = fixture(), target = link('/other#details');
    for (const release of [() => loading.cancelNavigation(), () => tick(30000),
        () => emit('pagehide'), () => emit('pageshow', {persisted: true})]) {
        assert.equal(emit('click', {target}), false);
        assert.equal(emit('click', {target}), true);
        tick(200);
        assert.equal(overlay.open, true);
        release();
        assert.equal(overlay.hidden, true);
    }
});

test('hash, downloads, modified clicks, other windows and cancelled submissions stay unmasked', () => {
    const {emit, tick, overlay} = fixture();
    for (const target of [link('/account#top'), link('/file', {hasAttribute: key => key === 'download'}),
        link('/other', {target: '_blank'}), link('https://other.invalid/')]) emit('click', {target});
    emit('click', {target: link('/other'), ctrlKey: true});
    emit('submit', {target: form, defaultPrevented: true});
    emit('submit', {target: {...form, hasAttribute: name => name === 'data-loading-skip'}});
    tick(300);
    assert.equal(overlay.open, false);
});

test('submitter remains enabled and a second submit cannot change the action', () => {
    const {emit, tick, label} = fixture();
    const submitter = {...form, dataset: {loadingMessage: 'saving'}, getAttribute: () => null, disabled: false};
    assert.equal(emit('submit', {target: form, submitter}), false);
    assert.equal(emit('submit', {target: form}), true);
    tick(200);
    assert.equal(label.textContent, 'saving');
    assert.equal(submitter.disabled, false);
});

test('automatic reads stay quiet, manual requests wait through JSON decoding', async () => {
    const {ctx, overlay, tick, request} = fixture();
    let resolve;
    ctx.fetch = async () => ({ok: true, status: 200, json: () => new Promise(done => { resolve = done; })});
    for (const [method, prompt, visible] of [['GET', null, false], ['GET', 'manual', true], ['POST', null, true]]) {
        const result = request('/api', null, method, prompt);
        await new Promise(setImmediate);
        tick(201);
        assert.equal(overlay.open, visible);
        resolve({success: true});
        assert.equal((await result).response.success, true);
        assert.equal(overlay.hidden, true);
    }
});

test('a network error or timeout releases the overlay', async () => {
    const {ctx, tick, request, overlay} = fixture();
    ctx.fetch = async () => { throw new Error('offline'); };
    await request('/api', null, 'POST');
    tick(200);
    assert.equal(overlay.open, false);
    ctx.fetch = (_, {signal}) => new Promise((resolve, reject) => signal.addEventListener('abort', reject));
    const stalled = request('/api', null, 'POST');
    tick(210);
    assert.equal(overlay.open, true);
    tick(30000);
    assert.equal((await stalled).response, null);
    assert.equal(overlay.hidden, true);
});

test('the console masks a manual directory check but never the restart poll', async () => {
    const {ctx, tick, overlay, label} = fixture();
    const submit = {}, message = {textContent: '', classList: {remove() {}, add() {}}};
    let send, polls = 0;
    const directory = {
        ...form, action: '/check', elements: {csrfmiddlewaretoken: {value: 'fixture'}, namedItem: () => null},
        querySelector: name => name.startsWith('button') ? submit : message,
        addEventListener: (_, fn) => { send = fn; },
    };
    const progress = {dataset: {url: '/poll', job: 'a'.repeat(32), version: '1', state: 'accepted'},
        querySelector: () => message};
    ctx.URLSearchParams = URLSearchParams;
    ctx.document.querySelector = name => name === '[data-config-restart-status]' ? progress : null;
    ctx.document.querySelectorAll = name => name === '[data-config-directory-check]' ? [directory] : [];
    ctx.fetch = async (url, {signal}) => {
        if (url === '/poll') polls++;
        return new Promise((resolve, reject) => signal.addEventListener('abort', reject));
    };
    runInNewContext(source('config-settings.js'), ctx);
    tick(250);
    assert.equal(polls, 1);
    assert.equal(overlay.open, false);
    const result = send({currentTarget: directory, preventDefault() {}});
    tick(250);
    assert.equal(overlay.open, true);
    assert.equal(label.textContent, '正在检查目录连接…');
    tick(60000);
    await result;
    assert.equal(overlay.hidden, true);
    assert.equal(submit.disabled, false);
});

test('a late result from the previous page cannot release new work', () => {
    const {emit, tick, loading, overlay} = fixture();
    const old = loading.begin();
    emit('pagehide');
    const current = loading.begin();
    old();
    tick(200);
    assert.equal(overlay.open, true);
    current();
    assert.equal(overlay.hidden, true);
});
