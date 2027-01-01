// Run on Linux with Node, Playwright Chromium and the application's Python test dependencies.
import assert from 'node:assert/strict';
import {execFileSync, spawn} from 'node:child_process';
import {once} from 'node:events';
import {mkdir, mkdtemp, readFile, readdir, rm, writeFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {dirname, join, relative} from 'node:path';
import {createInterface} from 'node:readline';
import {setTimeout as pause} from 'node:timers/promises';
import {fileURLToPath} from 'node:url';

const require = createRequire(new URL('../../frontend/package.json', import.meta.url));
const {chromium} = require(process.env.SSPP_PLAYWRIGHT_MODULE || 'playwright');
const repository = fileURLToPath(new URL('../../', import.meta.url));
const python = process.env.SSPP_TEST_PYTHON || 'python3';
const screenshotFolder = process.env.SSPP_SCHEMA_SCREENSHOTS;
const form = '/console/settings/?mode=form';
const oldTitle = '云桥自助 · Account Services';
const newTitle = '云桥自助 · Account Assistance';
const externalComment = '# Added on disk while the preview was open.\r\n';
const placeholder = '${SSPP_SCHEMA_BROWSER_SECRET}';
const currentSecret = 'schema-browser-synthetic-directory-password';
const researchHost = 'realms.research.ldap.host';
const researchProviders = 'realms.research.providers';
const oauthReferences = {
    feishu: [['app_secret', '${FEISHU_APP_SECRET}', 'password']],
    wework: [
        ['corp_id', '${WEWORK_CORP_ID}', 'identifier'],
        ['agent_id', '${WEWORK_AGENT_ID}', 'identifier'],
        ['agent_secret', '${WEWORK_AGENT_SECRET}', 'password'],
    ],
};
const oidcClientId = 'realms.research.oauth_providers.oidc.client_id';
const oidcClientSecret = 'realms.research.oauth_providers.oidc.client_secret';
const nextClientId = 'research-next';
const nextClientSecret = 'next-browser-client-secret-last';

async function withFixture(run) {
    const directory = await mkdtemp(join(tmpdir(), 'sspp-schema-browser-'));
    const child = spawn(python, ['-Bu', '-m', 'tests.lab.schema_form_server', directory], {
        cwd: repository, stdio: ['ignore', 'pipe', 'inherit'],
    });
    const lines = createInterface({input: child.stdout});
    const closed = once(child, 'close');
    try {
        const [line] = await Promise.race([
            once(lines, 'line', {signal: AbortSignal.timeout(20_000)}),
            closed.then(() => { throw new Error('The YAML fixture exited before startup'); }),
        ]);
        const fixture = JSON.parse(line);
        assert.equal(fixture.event, 'ready');
        assert.match(fixture.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
        for (const path of [fixture.config, fixture.mfaClock]) {
            assert.match(relative(directory, path), /^fixture-[^/]+\/[a-z.-]+$/);
        }
        await run(fixture);
    } finally {
        child.kill('SIGTERM');
        await closed.catch(() => {});
        lines.close();
        await rm(directory, {recursive: true, force: true});
    }
}

async function openPage(browser, origin, options, errors) {
    const context = await browser.newContext({locale: 'zh-CN', ...options});
    await context.route('**/*', route => {
        const url = new URL(route.request().url());
        if (url.origin === origin) return route.continue();
        errors.push(`Unexpected browser request to ${url.origin}`);
        return route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(8_000);
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => {
        if (message.type() === 'error' && /security policy|unsafe-eval/i.test(message.text())) {
            errors.push(message.text());
        }
    });
    page.on('response', response => {
        const {pathname} = new URL(response.url());
        if (response.status() >= 500 || (pathname.startsWith('/static/') && response.status() >= 400)) {
            errors.push(`${response.status()} ${pathname}`);
        }
    });
    return page;
}

async function signIn(page, {origin, admin}) {
    await page.goto(origin + '/console/login/');
    await page.locator('input[name="username"]').fill(admin.username);
    await page.locator('input[name="password"]').fill(admin.password);
    await page.locator('.console-local-login button[type="submit"]').click();
    await page.waitForURL(origin + '/console/mfa/challenge/');
    const denied = await page.request.get(origin + form + '&document=1', {maxRedirects: 0});
    assert.equal(denied.status(), 302, 'Password alone must not open the editor');
    assert.match(denied.headers().location, /^\/console\/login\//);
    const totp = execFileSync(python, ['-B', '-c', 'import sys, pyotp; print(pyotp.TOTP(sys.stdin.read()).now())'], {
        input: admin.otpSecret, encoding: 'utf8', timeout: 5_000,
    }).trim();
    await page.locator('#console-verification-code').fill(totp);
    await page.locator('button[form="console-challenge-form"][type="submit"]').click();
    await page.waitForURL(origin + '/console/');
}

async function checkTopNavigation(page, origin) {
    const navigation = page.locator('#console-navigation.main-nav[data-menu]');
    await navigation.getByRole('link', {name: '概览', exact: true}).waitFor();
    const operations = navigation.getByText('运维', {exact: true});
    const approvals = navigation.getByRole('link', {name: '审批', exact: true});
    assert.equal(await approvals.isVisible(), false);

    const realmMenu = page.locator('details.console-realm');
    await realmMenu.locator('summary').click();
    const choices = realmMenu.locator('form.realm-form [name="realm"]');
    assert.deepEqual(await choices.evaluateAll(items => items.map(item => item.value)), ['research']);
    assert.equal(await realmMenu.locator('[aria-current="true"]').textContent(), 'Headquarters · 总部');
    const token = await realmMenu.locator('input[name="csrfmiddlewaretoken"]').inputValue();
    const forbidden = await page.request.post(origin + '/console/realm/', {
        form: {realm: 'archive', csrfmiddlewaretoken: token}, maxRedirects: 0,
    });
    assert.equal(forbidden.status(), 403, 'Known realms outside the administrator assignments must be rejected');
    await realmMenu.locator('form.realm-form [name="realm"][value="research"]').click();
    await page.waitForURL(origin + '/console/');
    await realmMenu.locator('summary').getByText('Research · 研发中心').waitFor();

    await operations.click();
    await approvals.click();
    const row = page.getByRole('row').filter({hasText: 'taylor.park'});
    await row.locator('[data-status="pending"]').waitFor();
    await row.getByRole('button', {name: '批准', exact: true}).click();
    await row.locator('[data-status="approved"]').waitFor();
    const platform = navigation.locator('summary[aria-controls="console-nav-platform"]');
    await platform.click();
    await navigation.locator('#console-nav-platform').getByRole('link', {name: '配置中心', exact: true}).click();
    await page.waitForURL(url => url.pathname === '/console/settings/' && url.searchParams.get('mode') === 'form');
}

async function assertLayout(page) {
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    assert.equal(overflow, false, `Page overflows horizontally at ${page.viewportSize().width}px`);
}

async function selectField(page, path) {
    const search = page.locator('[data-form-search]');
    await page.locator('[data-form-editor] [data-field-path]').first().waitFor();
    if (!await search.isVisible()) await page.locator('[data-form-menu-toggle]').click();
    const scope = page.locator('[data-form-scope]');
    if (await scope.isVisible()) {
        await scope.selectOption({index: 0});
    }
    await search.fill(path);
    await page.locator('[data-form-list] .config-form-module-button').first().click();
    const field = page.locator(`[data-field-path="${path}"]`);
    await field.waitFor();
    return field;
}

async function selectTitle(page) {
    return (await selectField(page, 'app.title')).getByRole('textbox');
}

async function checkEnvironmentReferences(page, origin, original) {
    const response = await page.request.get(origin + form + '&document=1');
    assert.equal(response.status(), 200);
    const {data, sources} = await response.json();
    const projection = JSON.stringify({data, sources});
    for (const marker of ['-synthetic-browser-', 'fsB1****9qZ8', 'ww01****a1z9', 'wkB2****8xR7']) {
        assert.ok(!projection.includes(marker), `Unexpected resolved value or fragment: ${marker}`);
    }
    assert.ok(original.includes('${FEISHU_APP_SECRET:fallback-synthetic-browser-key}'));
    const viewport = page.viewportSize();
    if (screenshotFolder) await page.setViewportSize({...viewport, height: 1200});
    for (const [provider, fields] of Object.entries(oauthReferences)) {
        const section = `realms.research.oauth_providers.${provider}`;
        await selectField(page, `${section}.${fields[0][0]}`);
        for (const [name, reference, type] of fields) {
            const path = `${section}.${name}`;
            assert.equal(sources[path].source, 'environment', path);
            assert.equal(sources[path].reference, reference, path);
            assert.equal(sources[path].configured, true, path);
            assert.ok(!Object.hasOwn(data, path), path);
            const selector = type === 'password' ? 'input[type="password"]' : 'input:not([type="password"])';
            const input = page.locator(`[data-field-path="${path}"] ${selector}`);
            await input.waitFor();
            assert.equal(await input.inputValue(), '', path);
            assert.equal(await input.getAttribute('placeholder'), reference, path);
        }
        if (provider === 'feishu') {
            const appId = page.locator(`[data-field-path="${section}.app_id"] input`);
            assert.match(await appId.inputValue(), /^\*+$/);
            const path = `${section}.tenant_key`;
            const input = page.locator(`[data-field-path="${path}"] input`);
            assert.equal(sources[path].configured, false);
            assert.equal(sources[path].present, false);
            assert.equal(await input.inputValue(), '');
            assert.equal(await input.getAttribute('placeholder') ?? '', '');
        }
        await capture(page, `console-${provider}-environment-references-zh.png`);
    }
    if (screenshotFolder) await page.setViewportSize(viewport);
    const directoryPassword = 'realms.headquarters.ldap.login_password';
    const input = (await selectField(page, directoryPassword)).locator('input[type="password"]');
    assert.equal(await input.inputValue(), '');
    assert.equal(await input.getAttribute('placeholder'), placeholder);
    assert.equal(await page.locator('[data-form-preview]').isDisabled(), true);
}

async function capture(page, filename, mobile = false) {
    if (!screenshotFolder) return;
    await mkdir(screenshotFolder, {recursive: true});
    if (mobile) {
        await page.evaluate(() => {
            window.scrollTo(0, 0);
            document.querySelector('[data-form-scroll]').scrollTop = 0;
        });
    }
    await page.evaluate(async () => {
        await document.fonts.ready;
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    });
    await page.screenshot({path: join(screenshotFolder, filename), animations: 'disabled'});
}

async function captureLanguageMenu(page) {
    if (!screenshotFolder) return;
    const language = page.locator('.language-selector');
    await language.locator('summary').click();
    await language.locator('button[aria-current="true"][value="en"]').waitFor();
    await capture(page, 'console-language-dropdown.png');
    await page.keyboard.press('Escape');
}

async function chooseLanguage(page, language) {
    const control = page.locator('.language-selector');
    await control.locator('summary').click();
    assert.equal(await control.locator('button[aria-current="true"]').count(), 1);
    await control.locator(`button[name="language"][value="${language}"]`).click();
    await page.waitForFunction(expected => document.documentElement.lang === expected, language);
}

async function showGroupThroughLanguageSwitch(page, origin) {
    const response = await page.request.get(origin + form + '&document=1');
    assert.equal(response.status(), 200);
    const {uiSchema} = await response.json();
    const group = uiSchema.groups.find(entry => entry.fields.includes(researchHost));
    assert.ok(group);
    const scope = page.locator('[data-form-scope]');
    await scope.selectOption('research');
    await page.locator('[data-form-search]').fill('realms.headquarters.ldap.host');
    await page.locator('[data-form-list] .config-form-module-button').first().waitFor({state: 'hidden'});
    await page.locator('[data-form-search]').fill(researchHost);
    await page.locator('[data-form-list] .config-form-module-button').first().click();
    await page.locator(`[data-field-path="${researchHost}"]`).waitFor();
    await chooseLanguage(page, 'en');
    assert.equal(new URL(page.url()).searchParams.get('mode'), 'form');
    assert.equal(new URL(page.url()).searchParams.get('group'), group.id);
    await page.locator(`[data-field-path="${researchHost}"]`).waitFor();
    await page.locator('details.console-realm > summary').getByText('Research · 研发中心').waitFor();
}

async function discardEdits(page, selector) {
    page.once('dialog', dialog => dialog.accept());
    await page.locator(selector).click();
}

async function checkDrafts(page) {
    const scratchTitle = '尚未发布 · Draft title';
    const title = await selectTitle(page);
    await title.fill(scratchTitle);
    await page.locator('[data-form-draft-count]').waitFor();
    await page.locator('[data-form-search]').clear();
    const changedOnly = page.locator('[data-form-changed-only]');
    await changedOnly.check();
    const dirtyModules = page.locator('[data-form-list] .config-form-module-button');
    assert.equal(await dirtyModules.count(), 1);
    assert.equal(await dirtyModules.locator('.config-form-module-changes').textContent(), '1');
    await changedOnly.uncheck();
    const port = (await selectField(page, 'notifications.email.port')).getByRole('spinbutton');
    await port.fill('2525');
    await discardEdits(page, '[data-form-discard-module]');
    assert.equal(await port.inputValue(), '25');
    assert.equal(await (await selectTitle(page)).inputValue(), scratchTitle);
    await discardEdits(page, '[data-form-discard]');
    assert.equal(await title.inputValue(), oldTitle);
    assert.equal(await page.locator('[data-form-preview]').isDisabled(), true);
}

async function checkExternalProviders(page, origin, language = 'en') {
    const projected = await page.request.get(origin + form + '&document=1');
    const {uiSchema} = await projected.json();
    const labels = new Map(uiSchema.fields[researchProviders].choices);
    const providerField = await selectField(page, researchProviders);
    const trigger = providerField.locator('.schema-multi-trigger');
    await trigger.press('Enter');
    const search = providerField.locator('.schema-multi-search');
    await search.fill(labels.get('oidc'));
    const oidc = providerField.getByRole('checkbox', {name: labels.get('oidc'), exact: true});
    await oidc.press('Space');
    assert.equal(await oidc.isChecked(), true);
    assert.equal(await oidc.getAttribute('value'), 'oidc');
    await search.clear();
    const wecom = providerField.getByRole('checkbox', {name: labels.get('wework'), exact: true});
    await wecom.check();
    assert.equal(await wecom.getAttribute('value'), 'wework');
    assert.equal(await providerField.locator('.schema-option-tag').count(), 2);
    await capture(page, `console-provider-multiselect-${language}.png`);
    await search.press('Escape');

    await checkOptionsPreview(page, researchProviders, ['oidc', 'wework']);
    assert.equal(await providerField.locator('.schema-option-tag').count(), 0);
}

async function checkOptionsPreview(page, path, selected) {
    const response = await submit(page, page.locator('[data-form-preview]'), 'preview', 200);
    const request = response.request().postDataJSON();
    assert.deepEqual([...request.changes[path]].sort(), selected);
    assert.deepEqual(Object.keys(request.changes), [path]);
    assert.deepEqual(request.remove, []);
    await page.locator('[data-form-review]').getByRole('button', {name: /Back to editing|返回编辑/}).click();
    await discardEdits(page, '[data-form-discard-module]');
}

async function checkApprovalOperations(page) {
    const path = 'approvals.operations';
    const field = await selectField(page, path);
    const reset = field.locator('.schema-choice-list input[value="reset"]');
    const unlock = field.locator('.schema-choice-list input[value="unlock"]');
    assert.equal(await reset.isChecked(), false);
    assert.equal(await unlock.isChecked(), true);
    await reset.press('Space');
    assert.equal(await reset.isChecked(), true);
    await checkOptionsPreview(page, path, ['reset', 'unlock']);
    assert.equal(await reset.isChecked(), false);
    assert.equal(await unlock.isChecked(), true);
}

async function checkSidebar(page) {
    const search = page.locator('[data-form-search]');
    const sidebar = page.locator('[data-form-layout] > [data-form-module]');
    const toggle = page.locator('[data-form-menu-toggle]');
    const close = page.locator('[data-form-menu-close]');
    const drawer = page.locator('[data-form-drawer]');
    await sidebar.waitFor();
    assert.equal(await close.isVisible(), false);
    assert.equal(await toggle.isVisible(), false);
    await search.clear();
    const index = page.locator('[data-form-list]');
    const section = index.getByText('Site', {exact: true});
    const siteModule = index.getByRole('button', {name: 'Site and branding', exact: true});
    await siteModule.waitFor();
    await section.click();
    await siteModule.waitFor({state: 'hidden'});
    await section.click();
    await siteModule.waitFor();
    const closedSections = index.locator('details:not([open]) > summary');
    while (await closedSections.count()) await closedSections.first().click();

    const editor = page.locator('[data-form-scroll]');
    const scrollPositions = () => page.evaluate(() => ({
        root: window.scrollY, left: document.querySelector('[data-form-list]').scrollTop,
        right: document.querySelector('[data-form-scroll]').scrollTop,
    }));
    await index.evaluate(node => { node.scrollTop = 0; });
    await index.hover();
    const beforeLeft = await scrollPositions();
    await page.mouse.wheel(0, 325);
    await page.waitForFunction(before => document.querySelector('[data-form-list]').scrollTop > before, beforeLeft.left);
    const afterLeft = await scrollPositions();
    assert.equal(afterLeft.right, beforeLeft.right, 'Scrolling the index leaves the form in place');
    assert.equal(afterLeft.root, beforeLeft.root);
    await editor.hover();
    await page.mouse.wheel(0, 325);
    await page.waitForFunction(before => document.querySelector('[data-form-scroll]').scrollTop > before, afterLeft.right);
    const afterRight = await scrollPositions();
    assert.equal(afterRight.left, afterLeft.left, 'Scrolling fields leaves the index in place');
    assert.equal(afterRight.root, afterLeft.root);

    const desktop = page.viewportSize();
    await page.setViewportSize({width: 390, height: 844});
    await sidebar.waitFor({state: 'hidden'});
    await toggle.press('Enter');
    await drawer.locator('[data-form-search]:focus').waitFor();
    await page.setViewportSize(desktop);
    await drawer.waitFor({state: 'hidden'});
    await sidebar.locator('[data-form-search]:focus').waitFor();
    assert.equal(await close.isVisible(), false);
    assert.equal(await toggle.isVisible(), false);
    assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
}

async function checkMobileNavigation(page) {
    await page.locator('[data-form-editor] [data-field-path]').first().waitFor({timeout: 15_000});
    const globalMenu = page.locator('[data-console-menu-toggle]');
    const globalNav = page.locator('#console-navigation.main-nav');
    await globalMenu.click();
    await globalNav.getByText('Operations', {exact: true}).click();
    await globalNav.getByRole('link', {name: 'Approvals', exact: true}).waitFor();
    await globalMenu.click();
    await globalNav.waitFor({state: 'hidden'});

    const toggle = page.locator('[data-form-menu-toggle]');
    const drawer = page.locator('[data-form-drawer]');
    const close = drawer.locator('[data-form-menu-close]');
    await toggle.press('Enter');
    await drawer.waitFor();
    assert.equal(await toggle.getAttribute('aria-expanded'), 'true');
    await drawer.locator('[data-form-search]:focus').waitFor();
    await drawer.locator('summary[data-menu-category]').first().waitFor();
    await capture(page, 'console-mobile-drawer-en-390.png');
    await page.keyboard.press('Escape');
    await drawer.waitFor({state: 'hidden'});
    assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
    await page.locator('[data-form-menu-toggle]:focus').waitFor();
    await toggle.press('Space');
    await close.click();
    await drawer.waitFor({state: 'hidden'});
    assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
    await page.locator('[data-form-menu-toggle]:focus').waitFor();
}

async function openMobile(browser, desktop, origin, errors) {
    const mobile = await openPage(browser, origin, {
        viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true,
        storageState: await desktop.context().storageState(),
    }, errors);
    await mobile.goto(origin + form);
    return mobile;
}

async function checkDesktopBrand(page) {
    const brand = page.locator('.brand-wordmark strong');
    assert.equal(await brand.textContent(), oldTitle);
    const state = await brand.evaluate(element => ({
        overflow: getComputedStyle(element).textOverflow,
        labelRight: element.getBoundingClientRect().right,
        navigationLeft: document.querySelector('#console-navigation').getBoundingClientRect().left,
    }));
    assert.equal(state.overflow, 'ellipsis');
    assert.ok(state.labelRight <= state.navigationLeft, 'The brand label must not overlap the top navigation');
}

async function changeSmsProvider(page) {
    const accountKey = 'sms.twilio.account_sid';
    let account = (await selectField(page, accountKey)).getByRole('textbox');
    const accountSid = await account.inputValue();
    assert.match(accountSid, /^AC[\da-f]{2}\*{4}[\da-f]{4}$/i);
    const provider = async () => (await selectField(page, 'sms.provider')).getByRole('combobox');
    const current = await provider();
    assert.equal(await current.locator('option:checked').textContent(), 'Twilio');
    await current.selectOption({label: 'Vonage'});
    await selectField(page, 'sms.vonage.region');
    await page.locator('[data-form-search]').fill(accountKey);
    await page.locator('[data-form-list] .config-form-module-button').first().waitFor({state: 'hidden'});
    await (await provider()).selectOption({label: 'Twilio'});
    account = (await selectField(page, accountKey)).getByRole('textbox');
    assert.equal(await account.inputValue(), accountSid, 'Provider fields survive being hidden');
    await (await provider()).selectOption({label: 'Vonage'});
}

async function changeMailTransport(page) {
    const port = (await selectField(page, 'notifications.email.port')).getByRole('spinbutton');
    const startTls = page.locator('[data-field-path="notifications.email.use_tls"]').getByRole('checkbox');
    assert.equal(await port.inputValue(), '25');
    assert.equal(await startTls.isChecked(), false);
    await port.fill('587');
    await startTls.check();
    assert.equal(await port.inputValue(), '587');
    assert.equal(await startTls.isChecked(), true);
}

async function changeOidcCredentials(page) {
    const field = await selectField(page, oidcClientId);
    const id = field.getByRole('textbox');
    const secret = page.locator(`[data-field-path="${oidcClientSecret}"] input[type="password"]`);
    assert.equal(await id.inputValue(), 'rese****demo');
    assert.equal(await secret.inputValue(), '');
    assert.equal(await secret.getAttribute('placeholder'), 'init****tail');
    await field.getByRole('button', {name: /^Edit ID/}).click();
    assert.equal(await id.inputValue(), 'research-demo');
    await id.fill(nextClientId);
    await secret.fill(nextClientSecret);
    assert.equal(await id.inputValue(), 'rese****next');
}

async function checkSmsProviders(page) {
    const search = page.locator('[data-form-search]');
    const modules = page.locator('[data-form-list]');
    const selectedField = page.locator('[data-field-path="sms.provider"] select');
    const birdSender = page.locator('[data-field-path="sms.bird.sender"] input');
    await page.locator('[data-form-editor] [data-field-path]').first().waitFor();

    async function findModule(path) {
        await search.fill(path);
        const item = modules.getByRole('button');
        await item.waitFor();
        await item.click();
    }

    await findModule('sms.provider');
    await selectedField.waitFor();
    const providerChoices = (await selectedField.locator('option').allTextContents()).map(label => label.trim());
    for (const provider of [/^Bird$/, /^Vonage$/, /Azure/i, /AWS/i, /HTTP/i]) {
        assert.ok(providerChoices.some(choice => provider.test(choice)), `Missing SMS provider ${provider}: ${providerChoices.join(', ')}`);
    }
    await selectedField.selectOption({label: 'Vonage'});
    await search.fill('sms.bird.sender');
    await modules.getByText('No modules match your search.').waitFor();
    await findModule('sms.provider');
    await selectedField.selectOption({label: 'Bird'});
    await findModule('sms.bird.sender');
    await birdSender.fill('TestBrand');

    await findModule('sms.provider');
    await selectedField.selectOption({label: 'Vonage'});
    await search.fill('sms.bird.sender');
    await modules.getByText('No modules match your search.').waitFor();
    await findModule('sms.vonage.sender');
    await page.locator('[data-field-path="sms.vonage.sender"] input').waitFor();

    await findModule('sms.provider');
    await selectedField.selectOption({label: 'Bird'});
    await findModule('sms.bird.sender');
    assert.equal(await birdSender.inputValue(), 'TestBrand', 'Provider changes preserve hidden draft fields');
}

async function checkYaml(page, expected) {
    await page.getByRole('link', {name: 'YAML', exact: true}).click();
    const editor = page.locator('#config-yaml-draft');
    await editor.waitFor();
    assert.ok(await editor.inputValue() === expected.replaceAll('\r\n', '\n'), 'YAML view must show the literal file');
    const [projected] = await Promise.all([
        page.waitForResponse(response => {
            const url = new URL(response.url());
            return url.pathname === '/console/settings/' && url.searchParams.get('mode') === 'form'
                && url.searchParams.get('document') === '1' && response.request().method() === 'GET';
        }, {timeout: 20_000}),
        page.getByRole('link', {name: 'Form', exact: true}).click(),
    ]);
    assert.equal(projected.status(), 200, 'Returning from YAML reloads the configuration form');
    await page.locator('[data-form-editor] [data-field-path]').first().waitFor({timeout: 15_000});
}

async function submit(page, button, action, expected) {
    const [response] = await Promise.all([
        page.waitForResponse(reply => {
            const url = new URL(reply.url());
            return url.pathname === '/console/settings/' && url.searchParams.get('mode') === 'form'
                && reply.request().method() === 'POST' && reply.request().postDataJSON()?.action === action;
        }),
        button.click(),
    ]);
    assert.equal(response.status(), expected, `The form ${action} request`);
    return response;
}

async function waitForApply(page, origin, job) {
    for (let attempt = 0; attempt < 40; attempt++) {
        const response = await page.request.get(origin + form + '&status=1');
        assert.equal(response.status(), 200);
        const status = await response.json();
        if (status.id === job && status.state === 'succeeded') return;
        await pause(250);
    }
    assert.fail('The local YAML write did not reach succeeded');
}

async function checkPluginLayout(page, origin, device) {
    const viewport = page.viewportSize();
    if (screenshotFolder && device === 'desktop') await page.setViewportSize({...viewport, height: 1200});
    await page.goto(origin + '/console/integrations/plugins/');
    await page.getByRole('heading', {name: 'Plugin management', exact: true}).waitFor();
    await assertLayout(page);
    await capture(page, `console-plugins-${device}-en.png`);
    await chooseLanguage(page, 'zh-hans');
    await page.getByRole('heading', {name: '插件管理', exact: true}).waitFor();
    await assertLayout(page);
    await capture(page, `console-plugins-${device}-zh.png`);
    if (screenshotFolder && device === 'desktop') await page.setViewportSize(viewport);
}

async function checkPluginLinks(page, origin) {
    const url = origin + '/console/integrations/plugins/';
    const toolbar = page.locator('.data-table-toolbar');
    const search = toolbar.getByRole('searchbox');
    const clear = toolbar.locator('.data-table-clear');
    const current = page.locator('.pagination-links [aria-current="page"]');
    const pluginIds = () => page.locator('[data-plugin-id]').evaluateAll(rows => rows.map(row => row.dataset.pluginId));

    async function filterBy(parameters) {
        await toolbar.getByRole('button', {name: 'Filter', exact: true}).click();
        await page.waitForURL(({searchParams}) => Object.entries(parameters)
            .every(([key, value]) => searchParams.get(key) === value));
    }

    await checkPluginLayout(page, origin, 'desktop');
    await chooseLanguage(page, 'en');
    const firstPage = await pluginIds();
    assert.ok(firstPage.length && !firstPage.includes('twilio'));
    assert.deepEqual(await current.allTextContents(), ['1', '1']);
    await page.locator('.pagination-top a[rel="next"]').click();
    await page.waitForURL(({searchParams}) => searchParams.get('page') === '2');
    assert.deepEqual(await current.allTextContents(), ['2', '2']);
    assert.notDeepEqual(await pluginIds(), firstPage);
    await page.locator('.pagination-bottom a[rel="prev"]').click();
    await page.waitForURL(({searchParams}) => searchParams.get('page') === '1');
    assert.deepEqual(await pluginIds(), firstPage);

    await search.fill('TwIlIo verification');
    await filterBy({q: 'TwIlIo verification'});
    assert.deepEqual(await pluginIds(), ['twilio']);
    assert.equal(new URL(page.url()).searchParams.has('page'), false);
    await clear.click();
    await page.waitForURL(url);
    await toolbar.locator('select[name="kind"]').selectOption('sms');
    await toolbar.locator('select[name="status"]').selectOption('loaded');
    await toolbar.locator('select[name="usage"]').selectOption('selected');
    await filterBy({kind: 'sms', status: 'loaded', usage: 'selected'});
    assert.deepEqual(await pluginIds(), ['twilio']);

    const twilio = page.locator('[data-plugin-id="twilio"]');
    await twilio.getByRole('cell', {name: 'Selected', exact: true}).waitFor();
    await twilio.getByRole('cell', {name: 'twilio', exact: true}).waitFor();
    const trigger = twilio.locator('summary[aria-haspopup="dialog"]');
    assert.equal(await trigger.textContent(), 'Twilio');
    await trigger.press('Enter');
    const info = page.getByRole('dialog', {name: 'Twilio', exact: true});
    await info.getByRole('heading', {name: 'Basic information', exact: true}).waitFor();
    await info.getByText('verification', {exact: true}).waitFor();
    assert.equal(await info.getByRole('button', {name: 'Close'}).evaluate(button => button === document.activeElement), true);
    assert.ok(!(await info.textContent()).includes(currentSecret));
    const reopened = await trigger.evaluate(async summary => {
        const dialog = summary.parentElement.nextElementSibling;
        const closed = new Promise(resolve => dialog.addEventListener('close', resolve, {once: true}));
        const close = dialog.querySelector('[data-ui-dialog-close]');
        close.click();
        summary.click();
        await closed;
        return dialog.open && dialog.contains(close) && !close.hidden && document.activeElement === close;
    });
    assert.ok(reopened, 'Reopening before the close event must preserve the dialog contents and focus');
    await page.keyboard.press('Escape');
    await info.waitFor({state: 'hidden'});
    await twilio.locator('summary:focus').waitFor();
    await trigger.press('Space');
    await info.getByRole('button', {name: 'Close'}).click();
    await twilio.locator('summary:focus').waitFor();

    const settings = await twilio.getByRole('link', {name: 'Plugin fields'}).getAttribute('href');
    const selection = await twilio.getByRole('link', {name: 'Selection settings'}).getAttribute('href');
    assert.notEqual(settings, selection);
    await search.fill('browser-check-no-matching-plugin');
    await filterBy({q: 'browser-check-no-matching-plugin', kind: 'sms', status: 'loaded', usage: 'selected'});
    assert.deepEqual(await pluginIds(), []);
    await page.getByRole('region', {name: 'Plugin list'}).getByText(/no matching plugins|no plugins match/i).waitFor();
    await clear.click();
    await page.waitForURL(url);
    assert.equal(await search.inputValue(), '');
    assert.deepEqual(await pluginIds(), firstPage);
    await search.fill('vonage');
    await filterBy({q: 'vonage'});
    const vonage = page.locator('[data-plugin-id="vonage"]');
    assert.equal(await vonage.getByRole('link', {name: 'Plugin fields'}).count(), 0,
        'A provider without visible fields should only link to selection');
    assert.equal(await vonage.getByRole('link', {name: 'Selection settings'}).getAttribute('href'), selection);
    await page.goto(origin + settings);
    await page.locator('[data-field-path="sms.twilio.account_sid"]').waitFor();
    await page.goto(origin + selection);
    await page.locator('[data-field-path="sms.provider"]').waitFor();
}

await withFixture(async fixture => {
    const {origin, config, mfaClock, admin} = fixture;
    const original = await readFile(config, 'utf8');
    assert.ok(original.includes(placeholder));
    assert.ok(original.includes(oldTitle));
    const browser = await chromium.launch(process.env.SSPP_CHROMIUM_BIN
        ? {executablePath: process.env.SSPP_CHROMIUM_BIN} : {});
    const errors = [];
    try {
        const desktop = await openPage(browser, origin, {viewport: {width: 1440, height: 900}}, errors);
        await signIn(desktop, fixture);
        await checkTopNavigation(desktop, origin);
        const initial = await desktop.goto(origin + form);
        assert.equal(initial.status(), 200);
        const csp = initial.headers()['content-security-policy'];
        assert.match(csp, /(?:^|;\s*)script-src 'self'(?:;|$)/);
        assert.equal(await desktop.locator('html').getAttribute('lang'), 'zh-hans');
        const chineseTitle = await selectTitle(desktop);
        assert.equal(await chineseTitle.inputValue(), oldTitle);
        await desktop.locator('[data-form-search]').clear();
        await desktop.locator('.schema-form-context').click({position: {x: 500, y: 8}});
        await capture(desktop, 'console-desktop-zh.png');
        await checkEnvironmentReferences(desktop, origin, original);
        assert.equal(await readFile(config, 'utf8'), original, 'Viewing the form leaves the YAML references intact');
        await showGroupThroughLanguageSwitch(desktop, origin);
        const projected = await desktop.request.get(origin + form + '&document=1');
        assert.equal(projected.status(), 200);
        assert.match(projected.headers()['cache-control'], /no-store/);
        const document = await projected.json();
        assert.equal(document.data['app.title'], oldTitle);
        assert.ok(!Object.hasOwn(document.data, 'realms.headquarters.ldap.login_password'));
        assert.ok(!JSON.stringify(document).includes(currentSecret));
        assert.equal(document.sources['realms.headquarters.ldap.login_password'].source, 'environment');
        const noCsrf = await desktop.request.post(origin + form, {
            data: {action: 'preview', revision: document.revision, changes: {'app.title': newTitle}, remove: []},
        });
        assert.equal(noCsrf.status(), 403, 'A session without a request CSRF token must not submit a preview');
        await checkYaml(desktop, original);

        let title = await selectTitle(desktop);
        assert.equal(await title.inputValue(), oldTitle);
        await assertLayout(desktop);
        await desktop.locator('[data-form-search]').clear();
        await desktop.locator('.schema-form-context').click({position: {x: 500, y: 8}});
        await checkDesktopBrand(desktop);
        await capture(desktop, 'console-desktop-en.png');
        await captureLanguageMenu(desktop);
        await checkSidebar(desktop);

        const mobileBefore = await openMobile(browser, desktop, origin, errors);
        await checkMobileNavigation(mobileBefore);
        assert.equal(await (await selectTitle(mobileBefore)).inputValue(), oldTitle);
        assert.equal(await mobileBefore.locator('[data-form-state]').textContent(), 'Ready');
        await assertLayout(mobileBefore);
        await capture(mobileBefore, 'console-mobile-en-390.png', true);
        await checkPluginLayout(mobileBefore, origin, 'mobile-390');
        await mobileBefore.setViewportSize({width: 320, height: 700});
        await assertLayout(mobileBefore);
        const pluginTable = mobileBefore.getByRole('region', {name: '插件列表'});
        assert.ok(await pluginTable.evaluate(element => element.scrollWidth > element.clientWidth
            && ['auto', 'scroll'].includes(getComputedStyle(element).overflowX)), 'The mobile plugin table scrolls inside its region');
        await mobileBefore.context().close();

        const providerPage = await openPage(browser, origin, {
            viewport: {width: 1440, height: 900}, storageState: await desktop.context().storageState(),
        }, errors);
        await checkPluginLinks(providerPage, origin);
        await providerPage.goto(origin + form);
        await checkSmsProviders(providerPage);
        await providerPage.goto(origin + form);
        await checkDrafts(providerPage);
        await checkExternalProviders(providerPage, origin);
        await checkApprovalOperations(providerPage);
        if (screenshotFolder) {
            await chooseLanguage(providerPage, 'zh-hans');
            await checkExternalProviders(providerPage, origin, 'zh');
        }
        await providerPage.context().close();
        assert.ok(await readFile(config, 'utf8') === original, 'Switching providers in the form writes nothing');
        await title.fill(newTitle);
        const preview = desktop.locator('[data-form-preview]');
        const confirm = desktop.locator('[data-form-review]').getByRole('button', {name: /apply/i});
        await writeFile(mfaClock, 'expired');
        await submit(desktop, preview, 'preview', 403);
        const reauth = desktop.locator('[data-form-reauth]');
        await reauth.waitFor();
        assert.equal(await title.inputValue(), newTitle);
        assert.ok(await readFile(config, 'utf8') === original, 'Expired MFA leaves the file intact');

        const [reauthPage] = await Promise.all([desktop.waitForEvent('popup'), reauth.click()]);
        await reauthPage.locator('#console-verification-code').fill(admin.recoveryCode);
        await reauthPage.locator('form[action="/console/mfa/reauth/"] button[type="submit"]').click();
        await reauthPage.getByRole('status').filter({hasText: /verification/i}).waitFor();
        await reauthPage.close();
        const firstPreview = await submit(desktop, preview, 'preview', 200);
        assert.ok((await firstPreview.json()).proof);
        const review = desktop.locator('[data-form-review]');
        await review.getByText(newTitle, {exact: false}).first().waitFor();
        assert.ok(await readFile(config, 'utf8') === original, 'Preview writes nothing');

        const external = original + externalComment;
        await writeFile(config, external);
        await submit(desktop, confirm, 'apply', 409);
        assert.ok(await readFile(config, 'utf8') === external, 'A stale preview must not overwrite the file');
        assert.equal(await title.inputValue(), newTitle);
        await confirm.waitFor({state: 'hidden'});

        await desktop.goto(origin + form);
        title = await selectTitle(desktop);
        assert.equal(await title.inputValue(), oldTitle);
        await title.fill(newTitle);
        await changeSmsProvider(desktop);
        await changeMailTransport(desktop);
        await changeOidcCredentials(desktop);
        const finalPreview = await submit(desktop, preview, 'preview', 200);
        const diff = (await finalPreview.json()).diff;
        const changes = finalPreview.request().postDataJSON().changes;
        assert.equal(changes[oidcClientId], nextClientId);
        assert.equal(changes[oidcClientSecret], nextClientSecret);
        assert.deepEqual(new Map(diff.map(change => [change.path, change.after])), new Map([
            ['app.title', newTitle], ['sms.provider', 'vonage'],
            ['notifications.email.port', 587], ['notifications.email.use_tls', true],
            [oidcClientId, nextClientId], [oidcClientSecret, true],
        ]));
        assert.ok(!JSON.stringify(diff).includes(nextClientSecret));
        const idRow = review.getByRole('row').filter({hasText: oidcClientId});
        const secretRow = review.getByRole('row').filter({hasText: oidcClientSecret});
        assert.deepEqual(await idRow.getByRole('cell').allTextContents(), ['rese****demo', 'rese****next']);
        assert.deepEqual(await secretRow.getByRole('cell').allTextContents(), ['init****tail', 'next****last']);

        const changeTable = review.locator('.data-table-panel');
        const changeSearch = changeTable.getByRole('searchbox', {name: 'Search', exact: true});
        const changeField = changeTable.getByRole('combobox', {name: 'Field', exact: true});
        const changeTotal = review.getByText(`Field changes to review: ${diff.length}`, {exact: true});
        await changeSearch.fill('app.title');
        await review.getByRole('row').filter({hasText: 'app.title'}).waitFor();
        await secretRow.waitFor({state: 'hidden'});
        assert.equal(await changeTable.locator('.pagination-top .pagination-count').innerText(), 'Fields shown: 1');
        await changeTotal.waitFor();
        await changeSearch.fill('next****last');
        await changeTable.getByText('No fields match your filters.', {exact: true}).waitFor();
        await changeTotal.waitFor();
        await changeTable.getByRole('button', {name: 'Clear filters', exact: true}).click();
        await idRow.waitFor();
        await changeField.selectOption(oidcClientSecret);
        await secretRow.waitFor();
        await idRow.waitFor({state: 'hidden'});
        await changeTotal.waitFor();
        assert.ok(!(await review.textContent()).includes(nextClientSecret));

        const inFlight = Promise.withResolvers();
        const resume = Promise.withResolvers();
        const interceptApply = async route => {
            if (route.request().method() === 'POST' && route.request().postDataJSON()?.action === 'apply') {
                inFlight.resolve();
                await resume.promise;
            }
            await route.continue();
        };
        const actionUrl = origin + form;
        await desktop.route(actionUrl, interceptApply);
        const application = submit(desktop, confirm, 'apply', 200);
        try {
            await Promise.race([inFlight.promise, application]);
            const idField = desktop.locator(`[data-field-path="${oidcClientId}"]`);
            await idField.locator('input[readonly]').waitFor();
            assert.equal(await idField.locator('input[readonly]').inputValue(), 'rese****next');
            assert.equal(await idField.getByText('Edit ID', {exact: true}).count(), 0);
            assert.equal(await desktop.locator(`[data-field-path="${oidcClientSecret}"] input[type="password"]`).inputValue(), '');
        } finally {
            resume.resolve();
        }
        const applied = await application;
        await desktop.unroute(actionUrl, interceptApply);
        assert.deepEqual(applied.request().postDataJSON().changes, changes);
        const job = (await applied.json()).job;
        assert.ok(job);
        await waitForApply(desktop, origin, job);
        const content = await readFile(config, 'utf8');
        const expected = external.replace(oldTitle, newTitle)
            .replace('  provider: twilio\r\n', '  provider: vonage\r\n')
            .replace('    port: 25\r\n', '    port: 587\r\n')
            .replace('    use_tls: false\r\n', '    use_tls: true\r\n')
            .replace('client_id: research-demo\r\n', `client_id: ${nextClientId}\r\n`)
            .replace('client_secret: init-browser-client-secret-tail\r\n', `client_secret: ${nextClientSecret}\r\n`);
        assert.ok(content === expected, 'Apply must preserve the original YAML outside the edited fields');
        const backupFolder = join(dirname(config), 'backups');
        const backups = (await readdir(backupFolder)).filter(name => name.endsWith('.yaml'));
        assert.equal(backups.length, 1);
        assert.ok(await readFile(join(backupFolder, backups[0]), 'utf8') === external, 'Backup must contain the pre-apply file');

        const mobile = await openMobile(browser, desktop, origin, errors);
        assert.equal(await (await selectTitle(mobile)).inputValue(), newTitle);
        await assertLayout(mobile);
        await checkYaml(mobile, content);
        await assertLayout(mobile);
        assert.deepEqual(errors, []);
        console.log('Console: navigation, realms, locale, drawers, drafts, plugin filters and pagination, provider IDs, environment references, and YAML apply passed');
    } finally {
        if (errors.length) console.error(errors.join('\n'));
        await browser.close();
    }
});
