import assert from 'node:assert/strict';
import {test} from 'node:test';
import {credentialDisplayHint, fieldSensitiveHint, identifierMask, isIdentifierField, previewValue} from '../src/config-display.mjs';

test('only identifier fields receive the identifier mask', () => {
    for (const path of ['connector.app_id', 'plugin.workspaceId', 'provider.account_sid', 'link.target_identifier']) {
        assert.equal(isIdentifierField(path), true, path);
    }
    for (const path of ['plugin.client_secret', 'app.title', 'app.identifier_mapping', 'mail.port']) {
        assert.equal(isIdentifierField(path), false, path);
    }
    assert.equal(identifierMask('12345678'), '****');
    assert.equal(identifierMask(123456789), '1234****6789');
    assert.equal(identifierMask('甲乙丙丁🔒戊己庚辛'), '甲乙丙丁****戊己庚辛');
});

test('preview uses only server credential hints and masks public IDs in either column', () => {
    const options = {t: key => key};
    const id = {path: 'plugin.workspace_id', before: 'ABC012345', after: 987654321};
    assert.equal(previewValue(id, 'before', options), 'ABC0****2345');
    assert.equal(previewValue(id, 'after', options), '9876****4321');
    assert.equal(previewValue({...id, path: 'app.title'}, 'before', options), id.before);

    const secret = {path: 'plugin.client_secret', before: 'raw-value', after: 'different-raw-value',
        before_credential_hint: '旧甲乙丙****丁戊己庚', after_credential_hint: 'next****tail', secret: true};
    assert.equal(previewValue(secret, 'before', options), '旧甲乙丙****丁戊己庚');
    assert.equal(previewValue(secret, 'after', options), 'next****tail');
    assert.equal(previewValue({...secret, after_present: false}, 'after', options), 'source.unset');
    assert.equal(previewValue({...secret, path: 'plugin.password'}, 'before', options), '********');
    assert.equal(previewValue({...secret, after_credential_hint: 'different-raw-value'}, 'after', options), '********');
    assert.equal(previewValue({...secret, after: false}, 'after', options), 'source.unset');
    assert.equal(credentialDisplayHint('plugin.agent_secret', 'has ****tail'), undefined);
    assert.equal(credentialDisplayHint('plugin.application_secret', 'head****tail'), 'head****tail');
    assert.equal(credentialDisplayHint('plugin.corp_id', 'head****tail'), 'head****tail');
    assert.equal(credentialDisplayHint('plugin.password', '********'), '********');
    assert.equal(credentialDisplayHint('plugin.corp_id', 'head****tail\n'), undefined);
});

test('safe environment references take precedence over credential hints without revealing defaults', () => {
    const path = 'plugin.corp_id';
    assert.equal(fieldSensitiveHint(path, {source:'environment', configured:false, reference:'${CORPORATION_ID}',
        credential_hint:'old1****old2'}), '${CORPORATION_ID}');
    assert.equal(fieldSensitiveHint(path, {source:'environment', configured:true, reference:'${CORPORATION_ID:private}',
        credential_hint:'old1****old2'}), '********');
    assert.equal(fieldSensitiveHint(path, {configured:false}), undefined);
    assert.equal(fieldSensitiveHint('plugin.password', {configured:true}), '********');
    const options = {t: key => key};
    const change = {path, secret:true, before:true, after:false, before_reference:'${EXISTING_ID}',
        after_reference:'${NEW_ID}', after_present:true};
    assert.equal(previewValue(change, 'before', options), '${EXISTING_ID}');
    assert.equal(previewValue(change, 'after', options), '${NEW_ID}');
    assert.equal(previewValue({...change, after_reference:'prefix-${NEW_ID:private}'}, 'after', options), '********');
    assert.equal(previewValue({...change, after_reference:'${NEW_ID}\n'}, 'after', options), '********');
});
