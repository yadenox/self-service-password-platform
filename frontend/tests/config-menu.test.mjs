import assert from 'node:assert/strict';
import {test} from 'node:test';

import {ConfigDraft} from '../src/config-draft.mjs';
import {expandedForStorage, expandedFromStorage, groupWithinRealm, menuRealms, menuSections, selectedGroup} from '../src/config-menu.mjs';

const groups = [
    {id: 'sms.bird', label: 'Bird', category: 'delivery', categoryLabel: 'Delivery', categoryIcon: 'send',
        categoryOrder: 2, order: 1, realm: null, fields: ['sms.bird.sender']},
    {id: 'first.ldap', label: 'LDAP connection', category: 'access', categoryLabel: 'Access',
        categoryOrder: 1, order: 2, realm: 'first', realmLabel: 'Team', fields: ['realms.first.ldap.host']},
    {id: 'second.ldap', label: 'LDAP connection', category: 'access', categoryLabel: 'Access',
        categoryOrder: 1, order: 1, realm: 'second', realmLabel: 'Team', fields: ['realms.second.ldap.host']},
    {id: 'sms', label: 'SMS service', category: 'delivery', categoryLabel: 'Delivery', categoryIcon: 'send',
        categoryOrder: 2, order: 0, realm: null, fields: ['sms.provider']},
];

function fixture() {
    const fields = groups.flatMap(group => group.fields);
    return new ConfigDraft({
        dataSchema: {properties: Object.fromEntries(fields.map(path => [path, {type: 'string'}]))},
        uiSchema: {fields: {
            'sms.bird.sender': {label: 'Sender name', visibleWhen: {path: 'sms.provider', equals: 'bird'}},
        }},
        data: {'sms.provider': 'bird', 'realms.first.ldap.host': 'directory.example.test'},
    });
}

test('uses declared category names, icons and module order', () => {
    const sections = menuSections(groups, fixture());
    assert.deepEqual(sections.map(section => [section.id, section.label, section.icon]), [
        ['access', 'Access', undefined], ['delivery', 'Delivery', 'send'],
    ]);
    assert.deepEqual(sections[0].groups.map(group => group.id), ['second.ldap', 'first.ldap']);
    assert.deepEqual(sections[1].groups.map(group => group.id), ['sms', 'sms.bird']);
});

test('filters per realm while retaining shared modules and disambiguates labels', () => {
    const draft = fixture();
    assert.deepEqual([...menuRealms(groups)], [['first', 'Team (first)'], ['second', 'Team (second)']]);
    assert.deepEqual(menuSections(groups, draft, {realm: 'first'}).flatMap(section => section.groups.map(group => group.id)),
        ['first.ldap', 'sms', 'sms.bird']);
    assert.equal(groupWithinRealm(groups, draft, groups[1], 'second')?.id, 'second.ldap');
    assert.equal(groupWithinRealm(groups, draft, groups[3], 'second')?.id, 'sms');
    assert.equal(groupWithinRealm(groups, draft, groups[1], 'missing')?.realm, null);
});

test('filters visible fields by name and shows edits only for matching modules', () => {
    const draft = fixture();
    assert.deepEqual(menuSections(groups, draft, {changedOnly: true}), []);
    draft.update('sms.bird.sender', 'Staged sender');
    assert.equal(menuSections(groups, draft, {query: 'sender name', changedOnly: true})[0].groups[0].changes, 1);
    draft.update('realms.first.ldap.host', 'staged.example.test');
    assert.equal(menuSections(groups, draft, {realm: 'second', changedOnly: true})[0].id, 'delivery');
    draft.update('sms.provider', 'vonage');
    assert.deepEqual(menuSections(groups, draft, {query: 'sender name'}), []);
    assert.notEqual(selectedGroup(groups, draft, 'sms.bird')?.id, 'sms.bird');
    assert.equal(draft.patch().changes['sms.bird.sender'], 'Staged sender');
});

test('browser menu preferences can contain only declared category identifiers', () => {
    const advanced = 'example-user-credential';
    const raw = JSON.stringify(['delivery', advanced, 'delivery', {path: 'sms.bird.sender', value: advanced}]);
    assert.deepEqual([...expandedFromStorage(raw, groups)], ['delivery']);
    assert.deepEqual([...expandedFromStorage('invalid', groups)], []);
    assert.equal(expandedForStorage(new Set([advanced, 'delivery', 'access']), groups), '["access","delivery"]');
});
