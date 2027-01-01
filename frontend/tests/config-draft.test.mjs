import assert from 'node:assert/strict';
import {test} from 'node:test';

import {ConfigDraft} from '../src/config-draft.mjs';

function fixture() {
    return new ConfigDraft({
        dataSchema: {properties: {
            'site.title': {type: 'string'},
            'directory.type': {type: 'string', enum: ['ad', 'openldap'], default: 'ad'},
            'directory.app_id': {type: 'integer'},
            'directory.bind': {type: 'string', writeOnly: true},
            'directory.port': {type: 'integer'},
            'directory.host': {type: 'string'},
            'directory.openldap.scope': {type: 'string'},
            'security.methods': {type: 'array'},
            'notifications.enabled': {type: 'boolean'},
            'extensions.json': {type: 'object'},
            'extensions.readonly': {type: 'string', readOnly: true},
        }},
        uiSchema: {fields: {
            'directory.openldap.scope': {visibleWhen: {path: 'directory.type', equals: 'openldap'}},
        }},
        data: {
            'site.title': 'Organization',
            'directory.type': 'openldap',
            'directory.app_id': 123456789,
            'directory.bind': 'old-credential',
            'directory.port': 636,
            'directory.host': 'resolved.example.test',
            'directory.openldap.scope': 'ou=people',
            'security.methods': [['email']],
            'extensions.json': {user: 'test', active: true},
        },
        sources: {
            'site.title': {source: 'deployment', removable: true},
            'directory.bind': {source: 'deployment', configured: true, removable: true},
            'directory.host': {source: 'environment', redacted: true, reference: '${SSPP_LDAP_HOST}'},
            'directory.app_id': {source: 'environment', configured: true, reference: '${SSPP_DIRECTORY_APP_ID}'},
        },
    });
}

test('projection drops old credentials and resolved environment variables', () => {
    const draft = fixture();
    assert.deepEqual(draft.view(['directory.bind', 'directory.host', 'site.title']), {'site.title': 'Organization'});
    assert.equal(draft.update('directory.bind', 'new-credential'), true);
    assert.deepEqual(draft.patch().changes, {'directory.bind': 'new-credential'});
    assert.equal(draft.update('directory.bind', ''), true);
    assert.deepEqual(draft.patch(), {changes: {}, remove: [], missing: []});
    draft.update('directory.bind', 'other-credential');
    draft.update('site.title', 'Updated');
    assert.equal(draft.clearSensitiveEdits(), true);
    assert.deepEqual(draft.patch().changes, {'site.title': 'Updated'});
});

test('explicit edits preserve empty strings, false and nested recovery groups', () => {
    const draft = fixture();
    draft.updateFromForm(['site.title', 'notifications.enabled'], {'site.title': '', 'notifications.enabled': false}, 'site.title');
    draft.updateFromForm(['notifications.enabled'], {'notifications.enabled': false}, 'notifications.enabled');
    const updated = [['email', 'totp'], ['passkey']];
    draft.update('security.methods', updated);
    updated[0].push('sms');
    assert.deepEqual(draft.patch(), {
        changes: {
            'site.title': '', 'notifications.enabled': false,
            'security.methods': [['email', 'totp'], ['passkey']],
        },
        remove: [], missing: [],
    });
});

test('clearing a sensitive replacement preserves the original environment reference and configuration', () => {
    const draft = fixture();
    assert.deepEqual(draft.view(['directory.host', 'directory.app_id']), {});
    assert.equal(draft.update('directory.host', 'replacement.example.test'), true);
    assert.equal(draft.update('directory.app_id', 987654321), true);
    assert.deepEqual(draft.patch().changes, {'directory.host': 'replacement.example.test', 'directory.app_id': 987654321});
    assert.equal(draft.update('directory.host', ''), true);
    assert.equal(draft.update('directory.app_id', undefined), true);
    assert.deepEqual(draft.patch(), {changes: {}, remove: [], missing: []});
});

test('visibility changes do not remove earlier edits or persistent values', () => {
    const draft = fixture();
    const path = 'directory.openldap.scope';
    assert.equal(draft.isVisible(path), true);
    draft.update(path, 'ou=staff');
    draft.update('directory.type', 'ad');
    assert.equal(draft.isVisible(path), false);
    draft.updateFromForm(['directory.type'], {'directory.type': 'ad'});
    assert.equal(draft.updateFromForm(['directory.type'], {[path]: 'outside-form'}), false);
    assert.deepEqual(draft.patch(), {changes: {[path]: 'ou=staff', 'directory.type': 'ad'}, remove: [], missing: []});
    draft.update('directory.type', 'openldap');
    assert.equal(draft.isVisible(path), true);
    assert.equal(draft.view([path])[path], 'ou=staff');
});

test('only explicit reset removes a configured field', () => {
    const draft = fixture();
    assert.equal(draft.updateFromForm(['site.title'], {}), false);
    assert.deepEqual(draft.patch(), {changes: {}, remove: [], missing: []});
    assert.equal(draft.reset('site.title'), true);
    assert.deepEqual(draft.patch(), {changes: {}, remove: ['site.title'], missing: []});
    assert.deepEqual(draft.view(['site.title']), {});
    draft.update('site.title', 'Organization');
    assert.deepEqual(draft.patch(), {changes: {}, remove: [], missing: []});
    draft.update('notifications.enabled', false);
    assert.equal(draft.reset('notifications.enabled'), true);
    assert.deepEqual(draft.patch(), {changes: {}, remove: [], missing: []});
});

test('missing inputs and read-only fields cannot become executable changes', () => {
    const draft = fixture();
    assert.equal(draft.updateFromForm(['directory.port'], {}, 'directory.port'), true);
    assert.equal(draft.update('extensions.readonly', 'unauthorized'), false);
    assert.equal(draft.reset('extensions.readonly'), false);
    assert.deepEqual(draft.patch(), {changes: {}, remove: [], missing: ['directory.port']});
    assert.equal(draft.update('directory.port', 636), true);
    assert.deepEqual(draft.patch(), {changes: {}, remove: [], missing: []});
});

test('unchanged objects are never added to the patch', () => {
    const draft = fixture();
    assert.equal(draft.update('extensions.json', {active: true, user: 'test'}), false);
    const data = draft.view(['extensions.json']);
    data['extensions.json'].active = false;
    assert.deepEqual(draft.view(['extensions.json']), {'extensions.json': {user: 'test', active: true}});
});

test('discard can remove edits in one module without touching the other modules', () => {
    const draft = fixture();
    draft.update('directory.bind', 'temporary-credential');
    draft.update('site.title', 'Updated');
    draft.update('directory.openldap.scope', 'ou=staff');
    draft.update('directory.type', 'ad');
    const directoryFields = ['directory.bind', 'directory.openldap.scope', 'directory.type'];
    assert.equal(draft.countEdits(directoryFields), 3);
    assert.equal(draft.discard(directoryFields), true);
    assert.deepEqual(draft.patch().changes, {'site.title': 'Updated'});
    assert.equal(draft.value('directory.bind'), undefined);
    assert.equal(draft.value('directory.openldap.scope'), 'ou=people');
    assert.equal(draft.discard(), true);
    assert.deepEqual(draft.patch(), {changes: {}, remove: [], missing: []});
});
