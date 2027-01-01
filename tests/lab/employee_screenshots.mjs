import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {mkdir} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {join} from 'node:path';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.SSPP_PLAYWRIGHT_MODULE || 'playwright');
const repository = fileURLToPath(new URL('../../', import.meta.url));
const output = process.argv[2];
const fixture = spawn(process.env.SSPP_TEST_PYTHON || 'python3', ['-B', '-m', 'tests.lab.employee_preview'], {
    cwd: repository, stdio: ['ignore', 'pipe', 'inherit'],
});
const lines = createInterface({input: fixture.stdout});
const desktop = {width: 1440, height: 900};
const mobile = {width: 390, height: 844};
const password = 'Preview!Employee48';
const updatedPassword = 'Updated!Preview65';
const otherPassword = 'Alternate!Employee51';
const saved = [];
const errors = [];
let oauthRequests = 0;
let browser;

try {
    const [ready] = await Promise.race([
        once(lines, 'line'),
        once(fixture, 'exit').then(([code]) => { throw new Error(`Django fixture exited before startup (${code})`); }),
    ]);
    const {origin, username, displayName, upn, otherUsername, otherDisplayName, otherUpn} = JSON.parse(ready);
    assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
    if (output) await mkdir(output, {recursive: true});
    browser = await chromium.launch(process.env.SSPP_CHROMIUM_BIN ?
        {executablePath: process.env.SSPP_CHROMIUM_BIN} : {});

    async function open(viewport, options = {}) {
        const context = await browser.newContext({viewport, locale: 'zh-CN', deviceScaleFactor: 1, ...options});
        await context.route('**/*', async route => {
            const url = new URL(route.request().url());
            if (url.origin === origin) return route.continue();
            if (url.origin === 'https://open.weixin.qq.com' && url.pathname === '/connect/oauth2/authorize') {
                assert.equal(url.searchParams.get('scope'), 'snsapi_base');
                const callback = new URL(url.searchParams.get('redirect_uri'));
                assert.equal(callback.origin, origin);
                assert.ok(url.searchParams.get('state'));
                callback.searchParams.set('state', url.searchParams.get('state'));
                callback.searchParams.set('code', `employee-preview-${++oauthRequests}`);
                return route.fulfill({status: 302, headers: {location: callback.href}});
            }
            return route.abort('blockedbyclient');
        });
        const page = await context.newPage();
        page.setDefaultTimeout(8000);
        page.on('pageerror', error => errors.push(error.message));
        page.on('response', response => {
            const url = new URL(response.url());
            if (url.origin === origin && (response.status() >= 500 ||
                    (url.pathname.startsWith('/static/') && response.status() >= 400))) {
                errors.push(`${response.status()} ${url.pathname}`);
            }
        });
        return page;
    }

    async function visit(page, path) {
        const response = await page.goto(origin + path);
        assert.equal(response.status(), 200, path);
    }

    async function fit(page, selectors = []) {
        const label = new URL(page.url()).pathname;
        const sizes = await page.evaluate(selectors => ({
            viewport: document.documentElement.clientWidth,
            content: document.documentElement.scrollWidth,
            boxes: Array.from(document.querySelectorAll(selectors.join(',') || 'main'), element => {
                const {left, right, width} = element.getBoundingClientRect();
                return {label: element.className, left, right, width};
            }),
        }), selectors);
        assert.ok(sizes.content <= sizes.viewport, `${label} overflows ${sizes.viewport}px`);
        for (const box of sizes.boxes.filter(box => box.width > 0)) {
            assert.ok(box.left >= -1 && box.right <= sizes.viewport + 1, `${label}: ${box.label} outside viewport`);
        }
    }

    async function capture(page, name) {
        await page.evaluate(() => document.fonts.ready);
        if (output) await page.screenshot({path: join(output, name), fullPage: true, animations: 'disabled'});
        saved.push(name);
    }

    async function mobileNavigation(page, expectedRowSizes) {
        const brand = await page.locator('.brand-link > span').evaluate(element => {
            const organization = document.createRange();
            organization.setStart(element.firstChild, 0);
            organization.setEnd(element.firstChild, 'SSPPLAB'.length);
            return {
                rows: Math.round(element.getBoundingClientRect().height / parseFloat(getComputedStyle(element).lineHeight)),
                organizationRows: organization.getClientRects().length,
            };
        });
        assert.ok(brand.rows <= 2, `Account trigger squeezes the brand into ${brand.rows} lines`);
        assert.equal(brand.organizationRows, 1, 'The organization name wraps within a word');
        const links = await page.locator('.employee-navigation a').evaluateAll(items => items.map(item => {
            const {top, right, bottom, left} = item.getBoundingClientRect();
            return {top: Math.round(top), right, bottom, left, width: item.clientWidth, text: item.scrollWidth};
        }));
        assert.equal(links.length, 6);
        const rowTops = [...new Set(links.map(link => link.top))];
        const rows = rowTops.map(top => links.filter(link => link.top === top));
        assert.deepEqual(rows.map(row => row.length), expectedRowSizes);
        assert.ok(rows.every(row => row.slice(1).every((link, index) => link.left > row[index].right)),
            'Employee navigation links must have horizontal space between them');
        assert.ok(rows.slice(1).every((row, index) => row[0].top > Math.max(...rows[index].map(link => link.bottom))),
            'Employee navigation rows must have vertical space between them');
        assert.ok(links.every(link => link.width > 0 && link.text <= link.width));
        await fit(page, ['.brand-link', '.header-nav', '.employee-navigation a', '.employee-profile', '.employee-list .employee-row']);
    }

    async function loadLogin(page) {
        await visit(page, '/login');
        assert.equal(await page.title(), '账号自助服务');
        assert.equal(await page.locator('h1').innerText(), '企业账号登录');
        assert.equal(await page.locator('.login-alternatives a').innerText(), '本地管理员登录');
        assert.equal(await page.locator('a[href^="/auth"], a[href^="/console/"]').count(), 0);
        assert.equal(await page.locator('#directory-realm').count(), 0);
        await page.locator('[data-password-toggle]').waitFor({state: 'visible'});
        await fit(page, ['.login-page .employee-form', '.login-alternatives', '.login-assistance a']);
        const card = await page.locator('.login-page .service-card').boundingBox();
        assert.ok(card.width <= 416 && card.x >= 16);
    }

    async function submitLogin(page, account, secret) {
        await page.locator('#directory-username').fill(account);
        await page.locator('#directory-password').fill(secret);
        await page.locator('.login-page form button[type="submit"]').click();
        await page.waitForURL(origin + '/serviceCenter');
    }

    async function accountMenu(page, {switching, touch = false, screenshot} = {}) {
        const menu = page.locator('details[data-employee-account-menu]');
        const trigger = menu.locator(':scope > summary');
        const panel = menu.locator('[data-ui-dropdown-view="root"]');
        const switchButton = panel.locator('[data-ui-dropdown-go="switch"]');
        const layout = () => page.locator('.header-inner, .employee-navigation, main').evaluateAll(elements =>
            elements.map(element => {
                const {x, y, width, height} = element.getBoundingClientRect();
                return {x, y, width, height};
            }));
        const activate = (element, options) => touch ? element.tap(options) : element.click(options);

        await trigger.waitFor({state: 'visible'});
        assert.equal(await menu.evaluate(element => element.open), false);
        await page.evaluate(() => document.fonts.ready);
        const closedLayout = await layout();
        await activate(trigger);
        await panel.waitFor({state: 'visible'});
        assert.equal(await menu.evaluate(element => element.open), true);
        assert.equal(await panel.locator('form[action="/logout"] button').isVisible(), true);
        assert.equal(await menu.locator('[href^="/console/"], [action^="/console/"]').count(), 0);
        assert.equal(await switchButton.count(), switching ? 1 : 0);
        assert.deepEqual(await layout(), closedLayout);
        await fit(page, ['.header-inner', '.ui-dropdown-panel', 'main']);
        if (screenshot) await capture(page, screenshot);

        if (switching) {
            await activate(switchButton);
            const choices = menu.locator('[data-ui-dropdown-view="switch"]');
            await choices.waitFor({state: 'visible'});
            assert.equal(await panel.isVisible(), false);
            assert.equal(await choices.locator('a[href^="/login"]').count(), 1);
            assert.equal(await choices.locator('a[href^="/auth"]').count(), 0);
            assert.deepEqual(await layout(), closedLayout);
            await fit(page, ['.ui-dropdown-panel']);
            const back = choices.locator('[data-ui-dropdown-go="root"]');
            assert.equal(await back.evaluate(element => element === document.activeElement), true);
            await page.keyboard.press('Escape');
            await panel.waitFor({state: 'visible'});
            assert.equal(await switchButton.evaluate(element => element === document.activeElement), true);
            await activate(switchButton);
            await activate(back);
            await panel.waitFor({state: 'visible'});
        }

        await panel.locator('form[action="/logout"] button').focus();
        await page.keyboard.press('Escape');
        await panel.waitFor({state: 'hidden'});
        assert.equal(await menu.evaluate(element => element.open), false);
        assert.equal(await trigger.evaluate(element => element === document.activeElement), true);

        await activate(trigger);
        await panel.waitFor({state: 'visible'});
        await activate(page.locator('#my-account-heading'), {position: {x: 1, y: 1}});
        await panel.waitFor({state: 'hidden'});
        assert.equal(await menu.evaluate(element => element.open), false);
    }

    async function officeLogin(page) {
        const navigation = [];
        page.on('response', response => {
            const url = new URL(response.url());
            if (response.request().isNavigationRequest()) {
                navigation.push(`${response.status()} ${url.pathname}${url.pathname === '/messages' ? ` ${url.searchParams.get('result')}` : ''}`);
            }
        });
        await page.goto(origin + '/auth/wework?next=serviceCenter');
        await page.waitForURL(url => url.origin === origin && url.pathname === '/serviceCenter').catch(error => {
            throw new Error(`Simulated OAuth navigation did not reach the service center (${navigation.join(', ')})`, {cause: error});
        });
        await page.waitForFunction(name => document.querySelector('#my-account-heading')?.textContent === name, displayName);
        assert.equal(await page.title(), 'SSPPLAB · 账号自助服务');
        assert.equal(await page.locator('.dashboard-account-name').innerText(), upn);
        assert.equal(await page.locator('[data-employee-menu-account]').textContent(), upn);
        assert.equal(await page.locator('.lock-state').innerText(), '正常');
        assert.equal(await page.locator('.center-entry').count(), 0);
        assert.deepEqual(await page.locator('.dashboard-primary a.employee-row').evaluateAll(links =>
            links.map(link => link.getAttribute('href'))), ['/changePassword', '/resetPassword', '/unlockAccount']);
    }

    const pc = await open(desktop);
    await visit(pc, '/');
    assert.equal(await pc.locator('#home-title').innerText(), '账号自助服务');
    assert.equal(await pc.locator('.home-heading svg').count(), 0);
    assert.equal(await pc.locator('.home-login-options').count(), 0);
    await fit(pc, ['.home-actions .employee-row', '.employee-navigation a']);
    await capture(pc, 'home-desktop.png');
    await visit(pc, '/serviceCenter');
    assert.equal(await pc.locator('.login-methods a[href^="/auth"]').count(), 0);
    await pc.locator('.login-methods a[href^="/login"]').waitFor({state: 'visible'});
    await loadLogin(pc);
    await capture(pc, 'login.png');
    await pc.locator('#directory-username').fill(username);
    const passwordInput = pc.locator('#directory-password');
    await passwordInput.fill(password);
    const toggle = pc.locator('[data-password-toggle]');
    await toggle.click();
    assert.equal(await passwordInput.getAttribute('type'), 'text');
    assert.equal(await toggle.getAttribute('aria-label'), '隐藏密码');
    await toggle.press('Space');
    assert.equal(await passwordInput.getAttribute('type'), 'password');
    assert.equal(await passwordInput.inputValue(), password);
    await pc.locator('.login-page form button[type="submit"]').click();
    await pc.waitForURL(origin + '/serviceCenter');
    await pc.waitForFunction(name => document.querySelector('#my-account-heading')?.textContent === name, displayName);
    assert.equal(await pc.locator('.center-entry').count(), 0);
    await accountMenu(pc, {switching: true, screenshot: 'account-menu.png'});

    const languageSelector = pc.locator('.language-selector');
    const languageTrigger = languageSelector.locator(':scope > summary');
    await languageTrigger.press('Enter');
    assert.equal(await languageSelector.locator('button[aria-current="true"]').getAttribute('value'), 'zh-hans');
    await pc.keyboard.press('Escape');
    assert.equal(await languageSelector.getAttribute('open'), null);
    assert.equal(await languageTrigger.evaluate(element => element === document.activeElement), true);

    for (const [language, heading] of [['en', 'Account actions'], ['zh-hans', '账号操作']]) {
        await languageTrigger.click();
        await languageSelector.locator(`button[value="${language}"]`).click();
        await pc.getByRole('heading', {name: heading, exact: true}).waitFor();
        assert.equal(pc.url(), origin + '/serviceCenter');
        assert.equal(await pc.locator('html').getAttribute('lang'), language);
        await pc.waitForFunction(name => document.querySelector('#my-account-heading')?.textContent === name, displayName);
    }

    await pc.locator('.dashboard-primary a[href="/changePassword"]').click();
    const change = pc.locator('#changePasswordForm');
    await change.waitFor();
    await change.locator('.form-readiness').waitFor({state: 'hidden'});
    await pc.waitForFunction(() => document.querySelector('#password-rules-tip')?.textContent.includes('密码长度'));
    assert.equal(await change.locator('[name="username"]').inputValue(), username);
    await fit(pc, ['#changePasswordForm', '.employee-nav a']);
    await capture(pc, 'change-password.png');
    await change.locator('[name="old_password"]').fill(password);
    await change.locator('[name="new_password"]').fill(updatedPassword);
    await change.locator('[name="confirm_password"]').fill(updatedPassword);
    const changed = pc.waitForResponse(response => response.url() === origin + '/api/password/change');
    await change.locator('button[type="submit"]').click();
    assert.equal((await (await changed).json()).success, true);

    await visit(pc, '/serviceCenter');
    const pcMenu = pc.locator('details[data-employee-account-menu]');
    assert.equal(await pcMenu.count(), 0);
    await pc.locator('.login-methods a[href^="/login"]').click();
    await submitLogin(pc, username, updatedPassword);
    await pc.waitForFunction(name => document.querySelector('#my-account-heading')?.textContent === name, displayName);
    await pcMenu.locator('summary').click();
    await pcMenu.locator('[data-ui-dropdown-go="switch"]').click();
    await pcMenu.locator('[data-ui-dropdown-view="switch"] a[href^="/login"]').click();
    await pc.waitForURL(url => url.origin === origin && url.pathname === '/login');
    assert.equal(await pc.locator('#directory-username').inputValue(), '');
    await submitLogin(pc, otherUsername, otherPassword);
    await pc.waitForFunction(name => document.querySelector('#my-account-heading')?.textContent === name, otherDisplayName);
    assert.equal(await pc.locator('.dashboard-account-name').innerText(), otherUpn);
    assert.equal(await pcMenu.locator('[data-employee-menu-account]').textContent(), otherUpn);

    const phone = await open(mobile, {isMobile: true, hasTouch: true});
    await loadLogin(phone);
    await capture(phone, 'login-mobile.png');
    await phone.locator('[data-password-toggle]').tap();
    assert.equal(await phone.locator('#directory-password').getAttribute('type'), 'text');
    await phone.locator('[data-password-toggle]').tap();
    assert.equal(await phone.locator('#directory-password').getAttribute('type'), 'password');
    await phone.setViewportSize({width: 320, height: 700});
    await fit(phone, ['.login-page input:not([type="hidden"])', '.login-alternatives a']);
    await phone.setViewportSize(mobile);
    await visit(phone, '/recover');
    assert.ok(await phone.getByRole('radio').count() >= 2);
    await fit(phone);
    await capture(phone, 'recovery.png');
    await loadLogin(phone);
    await submitLogin(phone, otherUsername, otherPassword);
    await phone.waitForFunction(name => document.querySelector('#my-account-heading')?.textContent === name, otherDisplayName);
    await accountMenu(phone, {switching: true, touch: true});
    const phoneMenu = phone.locator('details[data-employee-account-menu]');
    await phoneMenu.locator('summary').tap();
    const logout = phone.waitForResponse(response => response.url() === origin + '/logout');
    await phoneMenu.locator('form[action="/logout"] button').tap();
    const logoutResponse = await logout;
    assert.equal(logoutResponse.status(), 302);
    assert.equal(logoutResponse.request().method(), 'POST');
    assert.ok(new URLSearchParams(logoutResponse.request().postData()).get('csrfmiddlewaretoken'));
    await phoneMenu.waitFor({state: 'detached'});
    const signedOutStatus = await phone.request.get(`${origin}/api/account/status`);
    assert.equal(signedOutStatus.status(), 403);
    assert.equal((await signedOutStatus.json()).error_code, 'AUTH_EXPIRED');

    const officeDesktop = await open(desktop, {
        userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36 wxwork/5.0.1',
    });
    await visit(officeDesktop, '/login');
    const officeEntry = officeDesktop.locator('[data-login-mode="redirect"]');
    assert.equal(await officeEntry.count(), 1);
    assert.equal((await officeEntry.innerText()).trim(), '企业微信');
    await officeLogin(officeDesktop);
    await fit(officeDesktop, ['.employee-profile', '.employee-list .employee-row', '.employee-navigation a']);
    await capture(officeDesktop, 'employee-desktop.png');
    await accountMenu(officeDesktop, {switching: false});

    const officePhone = await open(mobile, {
        isMobile: true, hasTouch: true,
        userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1 wxwork/5.0.1',
    });
    await officeLogin(officePhone);
    await mobileNavigation(officePhone, [3, 3]);
    await capture(officePhone, 'employee-mobile.png');
    await officePhone.setViewportSize({width: 320, height: 700});
    await mobileNavigation(officePhone, [2, 2, 2]);
    await accountMenu(officePhone, {switching: false, touch: true});
    await officePhone.setViewportSize(mobile);

    await officePhone.locator('.employee-navigation a[href="/security"]').click();
    await officePhone.waitForURL(origin + '/security');
    assert.equal(await officePhone.locator('.employee-navigation a[aria-current="page"]').getAttribute('href'), '/security');
    await officePhone.locator('.totp-state').waitFor({state: 'visible'});
    await officePhone.waitForFunction(() => document.querySelector('.totp-state').textContent === '尚未绑定');
    await fit(officePhone);
    await capture(officePhone, 'security.png');

    await officePhone.locator('.employee-navigation a[href="/resetPassword"]').click();
    await officePhone.waitForURL(origin + '/resetPassword');
    const reset = officePhone.locator('#resetPasswordForm');
    await reset.locator('.form-readiness').waitFor({state: 'hidden'});
    await officePhone.waitForFunction(() => document.querySelector('#password-rules-tip')?.textContent.includes('密码长度'));
    assert.equal(await reset.locator('[name="username"]').inputValue(), username);
    await fit(officePhone, ['#resetPasswordForm', '.employee-nav a']);
    await capture(officePhone, 'reset-password.png');
    await reset.locator('[name="new_password"]').fill('Reset!Preview66');
    await reset.locator('[name="confirm_password"]').fill('Reset!Preview66');
    const resetDone = officePhone.waitForResponse(response => response.url() === origin + '/api/password/reset');
    await reset.locator('button[type="submit"]').click();
    const outcome = await (await resetDone).json();
    assert.equal(outcome.success, true);
    assert.equal(outcome.data.authorization_consumed, true);
    assert.equal(oauthRequests, 2);

    const sso = spawn(process.env.SSPP_TEST_PYTHON || 'python3', ['-B', '-m', 'tests.lab.employee_preview', '--oidc'], {
        cwd: repository, stdio: ['ignore', 'pipe', 'inherit'],
    });
    const outputLines = createInterface({input: sso.stdout});
    try {
        const [info] = await Promise.race([
            once(outputLines, 'line'),
            once(sso, 'exit').then(() => { throw new Error('SSO fixture exited before startup'); }),
        ]);
        const ssoOrigin = JSON.parse(info).origin;
        assert.match(ssoOrigin, /^http:\/\/127\.0\.0\.1:\d+$/);
        const page = await browser.newPage({viewport: {width: 320, height: 740}, locale: 'zh-CN'});
        await page.route('**/*', route => {
            const url = new URL(route.request().url());
            if (url.origin === ssoOrigin) return route.continue();
            if (url.origin === 'https://identity.example.invalid' && url.pathname === '/authorize') {
                return route.fulfill({status: 200, body: 'Synthetic identity provider'});
            }
            return route.abort();
        });
        await page.goto(ssoOrigin + '/serviceCenter');
        const center = page.locator('.login-methods');
        assert.equal(await center.locator('.primary').innerText(), '公司统一登录');
        assert.match(await center.locator('.primary').getAttribute('href'), /provider=oidc/);
        await fit(page, ['.login-methods a']);
        for (const button of await center.locator('a.login-method').all()) {
            const icon = await button.locator('svg').boundingBox();
            const label = await button.locator('span').boundingBox();
            assert.ok(label.x - (icon.x + icon.width) >= 6);
        }
        await capture(page, 'oidc-service-center-320.png');
        await page.goto(ssoOrigin + '/login?next=security');
        const primary = page.getByRole('link', {name: '公司统一登录'});
        assert.match(await primary.getAttribute('class'), /primary/);
        assert.equal(await page.locator('input[type=password]').count(), 0);
        await fit(page, ['.login-method']);
        await capture(page, 'oidc-login-320.png');
        await page.getByRole('link', {name: '企业账号登录'}).click();
        await page.locator('#directory-password').waitFor();
        await primary.click();
        await page.waitForURL('https://identity.example.invalid/authorize?*', {timeout: 8000});
        const params = new URL(page.url()).searchParams;
        assert.equal(params.get('client_id'), 'preview-browser');
        assert.equal(params.get('redirect_uri'), ssoOrigin + '/resetPassword?entry=default.oidc');
        assert.ok(params.get('state') && params.get('nonce') && params.get('code_challenge'));
        await page.close();
    } finally {
        sso.kill();
        outputLines.close();
    }
    assert.deepEqual(errors, []);
    console.log(`${desktop.width}px desktop, ${mobile.width}px mobile, 320px narrow; screenshots: ${saved.join(', ')}`);
} finally {
    if (browser) await browser.close();
    fixture.kill();
    lines.close();
}
