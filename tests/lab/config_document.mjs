import test from 'node:test';
import assert from 'node:assert/strict';
import tools from '../../static/js/config-document.js';

test('maps navigation paths to their original lines without exposing values', () => {
    const source = '# heading\nrealms:\n  "east-1":\n    ldap:\n      host: example.org\nsms:\n  provider: test';
    const tree = tools.outline(source);
    assert.deepEqual(tree.map(r => [r.path, r.line, r.end]), [['realms', 1, 5], ['sms', 5, 7]]);
    assert.equal(tree[0].children[0].children[0].children[0].path, 'realms.east-1.ldap.host');
    assert.ok(!JSON.stringify(tree).includes('example.org'));
});
test('ignores comment headings, lists and literal scalar bodies', () => {
    const tree = tools.outline('a:\n  # b:\n  c: |-\n    not_a_section:\n  d: >\n    x: 2\n  e:\n    - example\n');
    assert.deepEqual(tree[0].children.map(r => r.path), ['a.c', 'a.d', 'a.e']);
});
test('applies descending insertion lines, without altering existing text', () => {
    const source = "# 文档\napp:\n  title: 'a' # keep\nsms:\n  provider: demo\n";
    assert.equal(tools.insert(source, []), source);
    assert.equal(tools.insert(source, [{line: 4, text: '  demo:\n    region: a'}, {line: 2, text: '  count: 3'}]),
        "# 文档\napp:\n  count: 3\n  title: 'a' # keep\nsms:\n  demo:\n    region: a\n  provider: demo\n");
});

test('binds guidance to the full path and current line without changing the original text', () => {
    const rows = tools.outline('# keep\nsms:\n  enabled: true\nmock:\n  enabled: false\n  custom: value\n');
    const notes = tools.lineHints(rows, {'sms.enabled': '短信', 'mock.enabled': '模拟'});
    assert.deepEqual([...notes], [[2, 'sms.enabled · 短信'], [4, 'mock.enabled · 模拟']]);
    assert.equal(tools.lineHints(rows, {}).size, 0);
});
