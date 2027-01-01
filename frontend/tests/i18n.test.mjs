import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {createTranslator, normalizeLocale} from '../src/i18n.js';
import english from '../src/locales/en.js';
import chinese from '../src/locales/zh-hans.js';
import {schemaValidator} from '../src/schema-validator.js';

test('the English and Simplified Chinese bundles contain the same message keys', () => {
    assert.deepEqual(Object.keys(english).sort(), Object.keys(chinese).sort());
    for (const messages of [english, chinese]) {
        for (const [key, message] of Object.entries(messages)) {
            assert.match(key, /^[a-z][A-Za-z0-9]*(?:\.[a-z][A-Za-z0-9]*)+$/);
            assert.equal(typeof message, 'string');
            assert.notEqual(message.trim(), '');
        }
    }
});

test('normalizes locale variants and falls back to Simplified Chinese', () => {
    assert.equal(normalizeLocale('en-GB'), 'en');
    assert.equal(normalizeLocale('EN'), 'en');
    for (const language of ['zh', 'zh-CN', 'zh-Hans', 'und', 'constructor', undefined]) {
        assert.equal(normalizeLocale(language), 'zh-hans');
        assert.equal(createTranslator(language)('form.controls.restoreDefault'), '恢复默认');
    }
    const t = createTranslator('en');
    assert.equal(t('form.controls.restoreDefault'), 'Restore default');
    assert.equal(t('missing.key'), 'missing.key');
    assert.equal(t('toString'), 'toString');
});

test('loads the active language pack at runtime with Chinese fallback', context => {
    const frontend = JSON.parse(readFileSync(
        new URL('../../tests/fixtures/plugins/locales/ja/frontend.json', import.meta.url), 'utf8',
    ));
    const payload = {textContent: JSON.stringify({language: 'ja', frontend})};
    const previous = Object.getOwnPropertyDescriptor(globalThis, 'document');
    context.after(() => previous ? Object.defineProperty(globalThis, 'document', previous) : delete globalThis.document);
    Object.defineProperty(globalThis, 'document', {configurable: true, value: {
        documentElement: {lang: 'ja'}, getElementById: () => payload,
    }});
    assert.equal(normalizeLocale('ja'), 'ja');
    const t = createTranslator('ja');
    assert.equal(t('form.controls.restoreDefault'), '既定値に戻す');
    assert.equal(t('editor.changeCountMany', {count: 2}), '2 件の変更');
    assert.equal(t('widgets.selectedCount', {count: 2}), '已选择 2 项');
});

test('interpolates named text and numbers without interpreting their content', () => {
    const t = createTranslator('en');
    const name = '<img src=x> $& {other}';
    assert.equal(t('widgets.removeSelection', {name, other: 'unused'}), `Remove ${name}`);
    assert.equal(t('widgets.removeSelection', Object.create({name})), 'Remove {name}');
    assert.equal(t('widgets.selectedCount', {count: 0}), '0 selected');
    assert.equal(t('editor.changeCountOne', {count: 1}), '1 change');
    assert.equal(t('editor.changeCountMany', {count: 2}), '2 changes');
    assert.equal(t('form.rjsf.titleOption', {value1: 'Mode', value2: 2}), 'Mode option 2');
    assert.equal(createTranslator('zh-hans')('widgets.selectedCount', {count: 2}), '已选择 2 项');
});

test('localizes Schema validation messages without changing field paths', () => {
    const schema = {
        type: 'object', required: ['app.title'], properties: {'app.title': {type: 'string', pattern: '^Site'}},
    };
    const variants = [
        ['en-US', 'This field is required.', 'Check the format of this value.'],
        ['zh-hans', '这个字段必填。', '请核对填写格式。'],
        [false, 'This field is required.', 'Check the format of this value.'],
        [true, '这个字段必填。', '请核对填写格式。'],
    ];
    for (const [locale, required, format] of variants) {
        const validator = schemaValidator(locale);
        const result = validator.validateFormData({}, schema);
        assert.deepEqual(result.errors[0].path, ['app.title']);
        assert.deepEqual(result.errorSchema['app.title'].__errors, [required]);
        const pattern = validator.rawValidation(schema, {'app.title': 'Invalid'}).errors.find(error => error.name === 'pattern');
        assert.equal(pattern.message, format);
        assert.equal(validator.isValid(schema, {'app.title': 'Site'}, schema), true);
    }
});
