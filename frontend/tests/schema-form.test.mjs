import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';
import {build} from 'esbuild';
import {chromium} from 'playwright';

const project = fileURLToPath(new URL('../', import.meta.url));
const entry = `
import {mountSchemaForm} from './src/schema-form.jsx';
const form = mountSchemaForm(document.querySelector('main'), {
    locale: document.documentElement.lang, data: {'mailer.mode':'smtp','mailer.enabled':false,'mailer.name':'Example','recovery.reset':[['email']]},
    schema: {
        type: 'object',
        properties: {
            'mailer.name': {type:'string', title:'Name', minLength:3},
            'mailer.mode': {type:'string', title:'Mode', enum:['smtp','graph']},
            'mailer.enabled': {type:'boolean', title:'Enable credentials'},
            'realms.research.servers': {type:'array', title:'Servers', items:{type:'object', properties:{
                host:{type:'string',title:'Host'}, port:{type:'integer',title:'Port',minimum:1},
            }}},
            'recovery.reset': {type:'array',title:'Recovery groups',items:{
                type:'array',uniqueItems:true,items:{type:'string',enum:['email','passkey']},
            }},
        },
        required: ['mailer.name'],
        if:{required:['mailer.enabled'],properties:{'mailer.enabled':{const:true}}},
        then:{properties:{'mailer.secret':{type:'string',title:'Client secret',writeOnly:true}}},
    },
    uiSchema: {fields:{
        'mailer.name': {badge:'Default',canReset:true},
        'mailer.mode': {choices:[['smtp','SMTP'],['graph','Graph API']]},
        'mailer.secret': {secret:true,'ui:widget':'multiSelect'},
        'realms.research.servers': {},
        'recovery.reset': {choices:[['email','Email code'],['passkey','Security key']]},
    }},
    onChange(data, details) {
        window.events.push({data, ...details});
        form.update({data});
    },
    onReset(path) { window.reset=path; },
});
window.form=form;
window.events=[];
`;

async function openFixture(t, source, pageOptions, pack) {
    const bundle = await build({
        stdin: {contents: source, sourcefile: 'schema-form-fixture.js', resolveDir: project},
        bundle: true, write: false, define: {'process.env.NODE_ENV': '"production"'},
    });
    const css = await readFile(new URL('../../static/css/schema-widgets.css', import.meta.url));
    const server = createServer((request, response) => {
        response.setHeader('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; form-action 'self'");
        if (request.url === '/fixture.js') {
            response.setHeader('Content-Type', 'application/javascript');
            response.end(bundle.outputFiles[0].contents);
        } else if (request.url === '/schema-widgets.css') {
            response.setHeader('Content-Type', 'text/css');
            response.end(css);
        } else {
            response.setHeader('Content-Type', 'text/html; charset=utf-8');
            const payload = pack ? `<script id="sspp-language-pack" type="application/json">${JSON.stringify(pack)}</script>` : '';
            response.end(`<!doctype html><html lang="${pack?.language || 'en'}"><head><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/schema-widgets.css"></head><body><form><main class="schema-editor"></main></form>
${payload}<script src="/fixture.js"></script></body></html>`);
        }
    });
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    t.after(() => new Promise(resolve => server.close(resolve)));

    const browser = await chromium.launch({executablePath: process.env.SSPP_CHROMIUM_BIN});
    t.after(() => browser.close());
    const page = await browser.newPage(pageOptions);
    page.setDefaultTimeout(5_000);
    const platformErrors = [];
    page.on('pageerror', error => platformErrors.push(error.message));
    await page.addInitScript(() => {
        window.cspViolations = [];
        document.addEventListener('securitypolicyviolation', event => window.cspViolations.push(event.blockedURI));
    });
    await page.goto(`http://127.0.0.1:${server.address().port}/`);
    return {page, platformErrors};
}

test('the form renders plugin translations under the same script policy', async t => {
    const frontend = JSON.parse(await readFile(
        new URL('../../tests/fixtures/plugins/locales/ja/frontend.json', import.meta.url), 'utf8',
    ));
    const {page, platformErrors} = await openFixture(t, entry, undefined, {language: 'ja', frontend});

    await page.getByRole('button', {name: '既定値に戻す · Name', exact: true}).waitFor();
    await page.locator('[data-field-path="realms.research.servers"]').getByRole('button', {name: '添加', exact: true}).waitFor();
    assert.deepEqual(platformErrors, []);
    assert.deepEqual(await page.evaluate(() => window.cspViolations), []);
});

test('dynamic schema renders and validates under a self-only script policy', async t => {
    const {page, platformErrors} = await openFixture(t, entry);

    await page.getByLabel('Mode').waitFor();
    assert.deepEqual(await page.getByLabel('Mode').locator('option:not([value=""])').allTextContents(), ['SMTP', 'Graph API']);
    assert.equal(await page.locator('form').count(), 1);
    assert.equal(await page.getByText('Default', {exact:true}).count(), 1);
    assert.deepEqual(await page.evaluate(() => window.events), []);
    assert.equal(await page.getByLabel('Client secret').count(), 0);
    await page.getByRole('checkbox', {name: 'Enable credentials'}).check();
    assert.equal(await page.getByLabel('Client secret').getAttribute('type'), 'password');
    assert.equal(await page.getByLabel('Client secret').getAttribute('autocomplete'), 'new-password');
    assert.equal(await page.getByLabel('Client secret').inputValue(), '');
    await page.getByLabel('Client secret').fill('temporary-fixture-secret');
    await page.getByLabel('Client secret').clear();
    assert.deepEqual(await page.evaluate(() => window.events.at(-1).path), ['mailer.secret']);
    assert.equal(await page.evaluate(() => window.events.at(-1).data['mailer.secret']), '');

    const servers = page.locator('[data-field-path="realms.research.servers"]');
    await servers.getByRole('button', {name:'Add', exact:true}).click();
    assert.deepEqual(await page.evaluate(() => window.events.at(-1).path), ['realms.research.servers']);
    await servers.getByRole('textbox', {name:'Host'}).fill('directory.example.invalid');
    assert.deepEqual(await page.evaluate(() => window.events.at(-1).path), ['realms.research.servers', 0, 'host']);
    await servers.getByRole('spinbutton', {name:'Port'}).fill('389');
    assert.deepEqual(await page.evaluate(() => window.events.at(-1).data['realms.research.servers']), [
        {host:'directory.example.invalid',port:389},
    ]);
    const recovery = page.locator('[data-field-path="recovery.reset"] select[multiple]');
    assert.deepEqual(await recovery.locator('option').allTextContents(), ['Email code', 'Security key']);
    await recovery.selectOption([{label:'Email code'}, {label:'Security key'}]);
    assert.deepEqual(await page.evaluate(() => window.events.at(-1).path), ['recovery.reset', 0]);
    assert.deepEqual(await page.evaluate(() => window.events.at(-1).data['recovery.reset']), [['email', 'passkey']]);
    await page.locator('[data-field-path="mailer.name"]').getByRole('textbox').clear();
    assert.equal(await page.evaluate(() => window.events.at(-1).data['mailer.name']), '');
    assert.equal(await page.evaluate(() => window.form.validate()), false);
    await page.getByText('This value is too short.', {exact:true}).waitFor();
    await page.getByRole('button', {name:'Restore default · Name'}).click();
    assert.equal(await page.evaluate(() => window.reset), 'mailer.name');

    await page.evaluate(() => window.form.update({locale:'zh-hans', errors:[{
        path:['realms.research.servers',0,'port'], message:'请核对目录端口。',
    }]}));
    await servers.getByText('请核对目录端口。', {exact:true}).waitFor();
    await servers.getByRole('button', {name:'移除', exact:true}).click();
    assert.deepEqual(await page.evaluate(() => window.events.at(-1).path), ['realms.research.servers']);
    assert.deepEqual(await page.evaluate(() => window.cspViolations), []);
    assert.deepEqual(platformErrors, []);
});

test('identifier widgets reveal values only for editing and retain existing data types', async t => {
    const source = `
import {ConfigDraft} from './src/config-draft.mjs';
import {mountSchemaForm} from './src/schema-form.jsx';
const dataSchema = {type:'object',properties:{
    'integration.workspace_id':{type:'string',title:'Workspace ID'},
    'directory.agent_id':{type:'integer',title:'Agent ID'},
    'integration.client_id':{type:'string',title:'Client ID'},
    'integration.client_secret':{type:'string',title:'Client secret',writeOnly:true},
    'integration.password':{type:'string',title:'Password',writeOnly:true},
    'integration.name':{type:'string',title:'Name'},
}};
const uiSchema = {fields:{
    'integration.client_secret':{credentialHint:'init****tail'},
    'integration.password':{credentialHint:'pass****tail'},
}};
const paths = Object.keys(dataSchema.properties);
const draft = new ConfigDraft({dataSchema, uiSchema, data:{'integration.workspace_id':'wksp-12345678',
    'directory.agent_id':123456789,'integration.client_id':'short','integration.name':'Visible name'}});
const form = mountSchemaForm(document.querySelector('main'), {
    schema:dataSchema, uiSchema, locale:'en',data:draft.view(paths),
    onChange(data, {path}) {
        draft.updateFromForm(paths, data, path[0]);
        form.update({data:draft.view(paths)});
    },
});
window.patch = () => draft.patch();
window.lock = () => form.update({readOnly:true});
`;
    const {page, platformErrors} = await openFixture(t, source);
    const workspace = page.getByRole('textbox', {name:'Workspace ID'});
    const agent = page.getByRole('textbox', {name:'Agent ID'});
    await workspace.waitFor();
    assert.equal(await workspace.inputValue(), 'wksp****5678');
    assert.equal(await agent.inputValue(), '1234****6789');
    assert.equal(await page.getByRole('textbox', {name:'Client ID'}).inputValue(), '****');
    assert.equal(await page.getByRole('textbox', {name:'Name'}).inputValue(), 'Visible name');
    assert.equal(await page.getByLabel('Client secret').getAttribute('placeholder'), 'init****tail');
    assert.equal(await page.getByLabel('Client secret').inputValue(), '');
    assert.equal(await page.getByLabel('Password').getAttribute('placeholder'), '');
    assert.deepEqual(await page.evaluate(() => window.patch().changes), {});

    await page.getByRole('button', {name:'Edit ID · Workspace ID'}).click();
    assert.equal(await workspace.inputValue(), 'wksp-12345678');
    await workspace.fill('next-56789012');
    await page.getByRole('button', {name:'Edit ID · Agent ID'}).click();
    assert.equal(await workspace.inputValue(), 'next****9012');
    const numeric = page.getByRole('spinbutton', {name:'Agent ID'});
    assert.equal(await numeric.inputValue(), '123456789');
    await numeric.fill('987654321');
    await page.evaluate(() => window.lock());
    await agent.waitFor();
    assert.equal(await agent.inputValue(), '9876****4321');
    assert.equal(await page.getByRole('button', {name:/Edit ID/}).count(), 0);
    assert.deepEqual(await page.evaluate(() => window.patch().changes), {
        'integration.workspace_id': 'next-56789012', 'directory.agent_id': 987654321,
    });
    assert.deepEqual(platformErrors, []);
});

test('environment references and credential masks stay separate from values across control types', async t => {
    const source = `
import {fieldSensitiveHint} from './src/config-display.mjs';
import {ConfigDraft} from './src/config-draft.mjs';
import {mountSchemaForm} from './src/schema-form.jsx';
const schema = {type:'object',properties:{
    'office.corp_id':{type:'string',title:'Organization ID'},
    'office.agent_id':{type:'integer',title:'Agent ID'},
    'office.client_secret':{type:'string',title:'Client secret',writeOnly:true},
    'office.password':{type:'string',title:'Password',writeOnly:true},
    'office.empty':{type:'string',title:'Unset credential',writeOnly:true},
    'office.enabled':{type:'boolean',title:'Enabled'},
    'office.mode':{type:'string',title:'Mode',enum:['on','off']},
    'office.targets':{type:'array',title:'Targets',items:{type:'string'}},
}};
const env = name => ({source:'environment',configured:true,reference:'$' + '{' + name + '}'});
const sources = {
    'office.corp_id':env('CORP_ID'), 'office.agent_id':env('AGENT_ID'),
    'office.client_secret':env('CLIENT_SECRET'),
    'office.password':{source:'deployment',configured:true,redacted:true},
    'office.empty':{source:'unset',configured:false},
    'office.enabled':env('FEATURE_ENABLED'), 'office.mode':env('FEATURE_MODE'),
    'office.targets':{source:'environment',configured:true,redacted:true},
};
const uiSchema = {fields:Object.fromEntries(Object.entries(sources).map(([path, source]) => [
    path, {credentialHint:fieldSensitiveHint(path, source)},
]))};
const paths = Object.keys(schema.properties);
const draft = new ConfigDraft({dataSchema:schema, uiSchema, sources, data:{'office.corp_id':'resolved-id',
    'office.agent_id':12345,'office.client_secret':'resolved-secret'}});
const form = mountSchemaForm(document.querySelector('main'), {
    schema,uiSchema,locale:'en',data:draft.view(paths),
    onChange(data, {path}) {
        draft.updateFromForm(paths, data, path[0]);
        form.update({data:draft.view(paths)});
    },
});
window.patch = () => draft.patch();
window.lock = () => form.update({readOnly:true,data:draft.view(paths.filter(path => !draft.isSensitive(path)))});
`;
    const {page, platformErrors} = await openFixture(t, source);
    const field = path => page.locator(`[data-field-path="office.${path}"]`);
    const corp = field('corp_id').locator('input');
    const agent = field('agent_id').locator('input');
    await corp.waitFor();
    for (const [input, placeholder] of [[corp, '${CORP_ID}'], [agent, '${AGENT_ID}'],
        [field('client_secret').locator('input'), '${CLIENT_SECRET}'], [field('password').locator('input'), '********']]) {
        assert.equal(await input.inputValue(), '');
        assert.equal(await input.getAttribute('placeholder'), placeholder);
    }
    assert.equal(await field('empty').locator('input').getAttribute('placeholder'), '');
    assert.equal(await field('enabled').locator('code').textContent(), '${FEATURE_ENABLED}');
    assert.equal(await field('mode').locator('code').textContent(), '${FEATURE_MODE}');
    assert.equal(await field('targets').locator('code').textContent(), '********');
    assert.deepEqual(await page.evaluate(() => window.patch()), {changes:{}, remove:[], missing:[]});

    await corp.fill('replacement-id');
    await agent.fill('67890');
    assert.deepEqual(await page.evaluate(() => window.patch().changes), {'office.corp_id':'replacement-id','office.agent_id':67890});
    await agent.clear();
    await field('corp_id').getByRole('button', {name:'Edit ID · Organization ID'}).click();
    await corp.clear();
    await page.evaluate(() => window.lock());
    assert.equal(await corp.inputValue(), '');
    assert.equal(await agent.inputValue(), '');
    assert.equal(await corp.getAttribute('placeholder'), '${CORP_ID}');
    assert.equal(await agent.getAttribute('placeholder'), '${AGENT_ID}');
    assert.deepEqual(await page.evaluate(() => window.patch()), {changes:{}, remove:[], missing:[]});
    assert.deepEqual(platformErrors, []);
});

const widgetEntry = `
import {mountSchemaForm} from './src/schema-form.jsx';
const choices = [['entra','Entra'],['slack','Slack'],['oidc','OpenID Connect']];
const auth = {type:'array',uniqueItems:true,items:{type:'string',enum:choices.map(([value])=>value)}};
window.events=[];
window.form=mountSchemaForm(document.querySelector('main'), {
    locale:'en',data:{'auth.providers':['oidc','entra'],'approvals.operations':['unlock'],'app.allowed_hosts':['portal.example.invalid'],
        'login.order':['directory','slack'],'auth.notes':['slack']},
    schema:{type:'object',properties:{
        'auth.providers':{...auth,title:'Providers'},
        'approvals.operations':{type:'array',title:'Operations',uniqueItems:true,items:{type:'string',enum:['reset','unlock']}},
        'app.allowed_hosts':{type:'array',title:'Allowed hosts',items:{type:'string'}},
        'login.order':{type:'array',title:'Login order',items:{type:'string'}},
        'auth.notes':{...auth,title:'Provider preferences'},
    }},
    uiSchema:{fields:{
        'auth.providers':{'ui:widget':'multiSelect','ui:options':{enumDisabled:['slack']},choices,canReset:true},
        'approvals.operations':{'ui:widget':'checkboxes','ui:options':{inline:true},choices:[['reset','Reset'],['unlock','Unlock']]},
        'app.allowed_hosts':{'ui:widget':'tags'}, 'login.order':{},
        'auth.notes':{'ui:widget':'multiSelect','ui:options':{searchable:false,clearable:false,showSelectedTags:false},choices},
    }},
    onChange(data,{path}) {window.events.push({data,path});window.form.update({data});},
    onReset(path) {window.reset=path;},
});
`;

test('array controls keep IDs and order while editing under strict CSP', async t => {
    const {page, platformErrors} = await openFixture(t, widgetEntry, {
        viewport: {width:390, height:820}, isMobile: true, hasTouch: true,
    });
    const fields = path => page.locator(`[data-field-path="${path}"]`);
    const providers = fields('auth.providers');
    const trigger = providers.getByRole('button', {name:'Providers · Choose options'});
    const filter = providers.getByRole('searchbox', {name:'Search options'});
    const chips = providers.locator('.schema-option-tag > span');
    const emitted = () => page.evaluate(() => window.events.at(-1));
    const active = locator => locator.evaluate(element => document.activeElement === element);
    await trigger.waitFor();
    assert.deepEqual(await chips.allTextContents(), ['OpenID Connect', 'Entra']);
    await trigger.press('Enter');
    assert.equal(await active(filter), true);
    await filter.fill('absent');
    await providers.getByText('No options match your search.').waitFor();
    await filter.fill('slack');
    await filter.press('ArrowDown');
    const slack = providers.getByRole('checkbox', {name:'Slack'});
    assert.equal(await active(slack), true);
    await slack.press('Space');
    assert.deepEqual((await emitted()).data['auth.providers'], ['oidc', 'entra', 'slack']);
    assert.deepEqual((await emitted()).path, ['auth.providers']);
    await slack.press('Escape');
    assert.equal(await active(trigger), true);
    assert.equal(await trigger.getAttribute('aria-expanded'), 'false');
    await providers.getByRole('button', {name:'Remove Entra'}).click();
    assert.deepEqual((await emitted()).data['auth.providers'], ['oidc', 'slack']);
    await providers.getByRole('button', {name:'Clear selections'}).click();
    assert.deepEqual((await emitted()).data['auth.providers'], []);
    assert.equal(await page.evaluate(() => window.reset), undefined);
    await providers.getByRole('button', {name:'Restore default · Providers'}).click();
    assert.equal(await page.evaluate(() => window.reset), 'auth.providers');

    const operations = fields('approvals.operations');
    assert.equal(await operations.locator('.schema-choice-inline').count(), 1);
    await operations.getByRole('checkbox', {name:'Reset'}).check();
    assert.deepEqual((await emitted()).data['approvals.operations'], ['unlock', 'reset']);
    await operations.getByRole('checkbox', {name:'Unlock'}).uncheck();
    assert.deepEqual((await emitted()).data['approvals.operations'], ['reset']);

    const hosts = fields('app.allowed_hosts');
    const tagInput = hosts.getByRole('textbox');
    await tagInput.fill('literal, unsplit');
    await tagInput.press('Enter');
    assert.deepEqual((await emitted()).data['app.allowed_hosts'], ['portal.example.invalid', 'literal, unsplit']);
    await hosts.getByRole('button', {name:'Remove portal.example.invalid'}).click();
    assert.deepEqual((await emitted()).data['app.allowed_hosts'], ['literal, unsplit']);

    const order = fields('login.order');
    await order.getByRole('button', {name:'Move up', exact:true}).last().click();
    assert.deepEqual((await emitted()).data['login.order'], ['slack', 'directory']);

    const preferences = fields('auth.notes');
    await preferences.getByRole('button', {name:'1 selected'}).click();
    assert.equal(await active(preferences.getByRole('checkbox', {name:'Entra'})), true);
    assert.equal(await preferences.getByRole('searchbox').count(), 0);
    assert.equal(await preferences.getByRole('button', {name:'Clear selections'}).count(), 0);
    await preferences.getByRole('checkbox', {name:'OpenID Connect'}).press('Tab');
    assert.equal(await preferences.getByRole('button', {name:'1 selected'}).getAttribute('aria-expanded'), 'false');

    await page.evaluate(() => window.form.update({locale:'zh-CN',readOnly:true}));
    await providers.getByText('未选择任何选项').waitFor();
    assert.equal(await operations.getByRole('checkbox', {name:'Reset'}).isDisabled(), true);
    assert.equal(await hosts.getByRole('button').count(), 0);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false);
    assert.deepEqual(await page.evaluate(() => window.cspViolations), []);
    assert.deepEqual(platformErrors, []);
});
