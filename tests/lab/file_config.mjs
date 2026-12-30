import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {runInNewContext} from 'node:vm';

const script = readFileSync(new URL('../../static/js/file-config.js', import.meta.url), 'utf8');
const reply = (status, data) => ({status, ok: status === 200, json: async () => data});

function fixture(...responses) {
    const calls = [], events = [];
    const input = {value: 'old-token'}, revision = {value: 'v1'};
    const editor = {value: 'title: 我的修改', addEventListener(type, fn) { this[type] = fn; }};
    const form = {
        dataset: {actor: '1'}, elements: {revision}, getAttribute: () => '/settings/',
        addEventListener(type, fn) { this[type] = fn; },
        dispatchEvent(event) { events.push(event.type); }
    };
    const feedback = {focus() {}}, reauth = {};
    const result = {innerHTML: '', replaceChildren() { this.innerHTML = ''; }};
    const ids = {
        'file-editor': form, 'config-yaml-draft': editor, 'file-feedback': feedback,
        'file-reauth': reauth, 'file-result': result, 'section-result': {},
        get 'file-preview'() { return result.innerHTML ? {focus() {}} : null; }
    };
    class FormData extends Map {
        constructor() {
            super([['yaml_text', editor.value], ['csrfmiddlewaretoken', input.value]]);
        }
    }
    let pending = 0;
    runInNewContext(script, {
        FormData, Event, AbortSignal,
        document: {getElementById: id => ids[id], querySelectorAll: () => [input]},
        location: {replace(url) { events.push(url); }},
        window: {SSPPLoading: {begin() { pending++; return () => pending--; }}},
        fetch: async (url, options) => {
            calls.push({url, ...options});
            const next = responses.shift();
            if (next instanceof Error) throw next;
            return next;
        }
    });
    async function submit(action = 'preview') {
        let prevented = false;
        await form.submit({submitter: {value: action, dataset: {}}, preventDefault() { prevented = true; }});
        assert.ok(prevented);
        assert.equal(pending, 0);
        assert.equal(editor.readOnly, false);
        assert.equal(editor.value, 'title: 我的修改');
    }
    return {calls, events, submit, revision, result, feedback, reauth, editor};
}

test('conflict drops stale confirmation and requires a fresh preview', async () => {
    const page = fixture(reply(200, {preview: 'proof'}), reply(409, {revision: 'v2', error: 'conflict'}),
                         reply(200, {preview: 'new-proof'}));
    await page.submit();
    assert.equal(page.result.innerHTML, 'proof');
    await page.submit('apply');
    assert.equal(page.result.innerHTML, '');
    assert.equal(page.revision.value, 'v2');
    assert.deepEqual(page.events, []);
    await page.submit();
    assert.equal(page.result.innerHTML, 'new-proof');
    page.editor.input();
    assert.equal(page.result.innerHTML, '');
});

test('login in a separate tab refreshes CSRF only on explicit same-user retry', async () => {
    const page = fixture({type: 'opaqueredirect'}, reply(200, {actor: '2', token: 'wrong'}),
                         reply(200, {actor: '1', token: 'fresh'}), reply(200, {job: 'created'}));
    await page.submit('apply');
    assert.equal(page.reauth.hidden, false);
    assert.equal(page.calls.length, 1);
    await page.submit('apply');
    assert.equal(page.calls.length, 2);
    assert.match(page.feedback.textContent, /管理员已改变/);
    await page.submit('apply');
    assert.equal(page.calls[2].url, '/settings/?csrf=1');
    assert.equal(page.calls[3].body.get('csrfmiddlewaretoken'), 'fresh');
    assert.equal(page.calls[3].body.get('action'), 'apply');
    assert.deepEqual(page.events, ['file-applied', '/settings/']);
});

test('MFA, size, agent, gateway and network failures keep the editor mounted', async () => {
    for (const failure of [reply(403), reply(413), reply(503, {error: 'unavailable'}), reply(502), new Error()]) {
        const page = fixture(failure);
        await page.submit('apply');
        assert.equal(page.feedback.hidden, false);
        assert.equal(page.calls[0].body.get('yaml_text'), page.editor.value);
        assert.deepEqual(page.events, []);
    }
});
