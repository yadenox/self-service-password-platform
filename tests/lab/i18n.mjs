import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {createContext, runInContext} from 'node:vm';

const source = name => readFileSync(new URL('../../static/js/' + name, import.meta.url), 'utf8');

function load(context, ...scripts) {
    const sandbox = createContext(context);
    for (const script of scripts) runInContext(source(script), sandbox, {filename: script});
    return sandbox;
}

test('uses the document language and defaults to Chinese without a DOM', () => {
    for (const [lang, locale, expected] of [
        ['en', 'en', 'Loading…'],
        ['en-GB', 'en', 'Loading…'],
        ['zh-hans', 'zh-CN', '正在加载…'],
        ['zh-CN', 'zh-CN', '正在加载…'],
        ['', 'zh-CN', '正在加载…'],
    ]) {
        const {SSPPI18n} = load({document: {documentElement: {lang}}}, 'i18n.js');
        assert.equal(SSPPI18n.locale, locale);
        assert.equal(SSPPI18n.t('正在加载…', 'Loading…'), expected);
    }
    assert.equal(load({}, 'i18n.js').SSPPI18n.locale, 'zh-CN');
});

test('uses the installed browser dictionary and falls back one message at a time', () => {
    const dictionary = JSON.parse(readFileSync(
        new URL('../fixtures/plugins/locales/ja/javascript.json', import.meta.url), 'utf8',
    ));
    const payload = {textContent: JSON.stringify({language: 'ja', javascript: dictionary})};
    const document = {documentElement: {lang: 'ja'}, getElementById: () => payload};
    const {SSPPI18n} = load({document}, 'i18n.js');
    assert.equal(SSPPI18n.locale, 'ja');
    assert.equal(SSPPI18n.t('正在加载…', 'Loading…'), '読み込み中…');
    assert.equal(SSPPI18n.t('保存', 'Save'), '保存');
    document.documentElement.lang = 'en';
    assert.equal(load({document}, 'i18n.js').SSPPI18n.t('正在加载…', 'Loading…'), 'Loading…');
});

test('localizes the loading fallback and leaves caller-provided labels intact', () => {
    const label = {};
    const overlay = {
        querySelector: () => label, addEventListener() {}, removeAttribute() {},
        showModal() { this.open = true; }, close() { this.open = false; },
    };
    let timer;
    const window = {
        addEventListener() {}, setTimeout(callback) { timer = callback; }, clearTimeout() {},
    };
    const document = {
        documentElement: {lang: 'en'}, getElementById: () => overlay,
    };
    load({window, document}, 'i18n.js', 'loading.js');
    const finish = window.SSPPLoading.begin();
    timer();
    assert.equal(label.textContent, 'Loading…');
    finish();

    window.SSPPLoading.begin('正在读取示例组织');
    timer();
    assert.equal(label.textContent, '正在读取示例组织');
});

function passwordForm(lang) {
    const tip = {dataset: {url: '/api/rules'}, textContent: 'Password requirements'};
    const password = {value: 'test-password-one', addEventListener() {}};
    const confirmation = {
        value: 'test-password-two', addEventListener() {}, reportValidity() {},
        setCustomValidity(message) { this.validationMessage = message; },
    };
    const submit = {};
    const form = {
        dataset: {employeeOperation: 'reset'},
        elements: {namedItem: field => ({new_password: password, confirm_password: confirmation})[field]},
        querySelector: selector => selector === 'button[type="submit"]' ? submit : null,
        querySelectorAll: () => [],
        addEventListener(event, handler) { this[event] = handler; },
        setAttribute() {},
    };
    const document = {
        documentElement: {lang}, readyState: 'complete', getElementById: () => null, querySelectorAll: () => [],
        querySelector: selector => selector === '#password-rules-tip' ? tip
            : selector.startsWith('#changePasswordForm') ? form : null,
    };
    const data = {
        min_length: 12, max_length: 30, require_digits: true, require_uppercase: true,
        length_hint: '密码长度需在 12-30 个字符之间', requirements: ['包含大写字母', '包含数字'],
    };
    load({
        document, window: {location: new URL('https://portal.invalid/')}, URL, AbortController,
        setTimeout, clearTimeout, fetch: async () => ({ok: true, status: 200, json: async () => ({success: true, data})}),
    }, 'i18n.js', 'app.js');
    return {tip, form, confirmation};
}

test('localizes password rules and validation in both languages', async () => {
    for (const [lang, hint, error] of [
        ['en', 'Use 12–30 characters and include uppercase letters and numbers.', 'The passwords do not match.'],
        ['zh-CN', '密码长度需在 12-30 个字符之间，并包含大写字母、数字。', '两次输入的密码不一致。'],
    ]) {
        const {tip, form, confirmation} = passwordForm(lang);
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(tip.textContent, hint);
        await form.submit({preventDefault() {}});
        assert.equal(confirmation.validationMessage, error);
    }
});
