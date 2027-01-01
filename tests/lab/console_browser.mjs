import assert from 'node:assert/strict';
import {execFileSync, spawn} from 'node:child_process';
import {once} from 'node:events';
import {mkdir, mkdtemp, readFile, rm} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';

const require = createRequire(new URL('../../frontend/package.json', import.meta.url));
const {chromium} = require(process.env.SSPP_PLAYWRIGHT_MODULE || 'playwright');
const repository = fileURLToPath(new URL('../../', import.meta.url));
const python = process.env.SSPP_TEST_PYTHON || 'python3';
const output = process.argv[2];
const desktop = {width: 1440, height: 900};
const mobile = {width: 390, height: 844};
const narrow = {width: 320, height: 700};
const login = '/console/login/';
const state = await mkdtemp(join(tmpdir(), 'sspp-console-browser-'));
const env = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
    /^(PATH|HOME|USERPROFILE|SYSTEMROOT|SYSTEMDRIVE|TEMP|TMP|TMPDIR|LANG|LC_.+)$/i.test(key)));
const fixture = spawn(python, ['-B', '-m', 'tests.lab.console_preview', state], {
    cwd: repository, env, stdio: ['ignore', 'pipe', 'inherit'],
});
const lines = createInterface({input: fixture.stdout});
const closed = new Promise(resolve => fixture.once('close', resolve));
const errors = [];
const saved = [];
let browser;

try {
    const [origin] = await Promise.race([
        once(lines, 'line'),
        once(fixture, 'exit').then(([code]) => { throw new Error('Console fixture exited before startup (' + code + ')'); }),
        once(fixture, 'error').then(([error]) => { throw error; }),
    ]);
    assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
    const credentials = JSON.parse(await readFile(join(state, 'credentials.json'), 'utf8'));
    if (output) await mkdir(output, {recursive: true});
    browser = await chromium.launch(process.env.SSPP_CHROMIUM_BIN ?
        {executablePath: process.env.SSPP_CHROMIUM_BIN} : {});

    async function open(viewport, options = {}) {
        const context = await browser.newContext({viewport, locale: 'zh-CN', deviceScaleFactor: 1, ...options});
        await context.route('**/*', route => new URL(route.request().url()).origin === origin
            ? route.continue() : route.abort('blockedbyclient'));
        const page = await context.newPage();
        page.setDefaultTimeout(8000);
        page.on('pageerror', () => errors.push('Browser script error'));
        page.on('response', response => {
            const url = new URL(response.url());
            if (url.origin === origin && (response.status() >= 500 ||
                    (url.pathname.startsWith('/static/') && response.status() >= 400))) {
                errors.push(response.status() + ' ' + url.pathname);
            }
        });
        return page;
    }

    async function visit(page, path) {
        assert.equal((await page.goto(origin + path)).status(), 200, path);
    }

    async function checkAuditPagination(page) {
        await visit(page, '/console/audit/');
        const filters = page.getByRole('region', {name: '筛选审计事件'});
        const kind = filters.locator('select[name="kind"]');
        const status = filters.locator('select[name="status"]');
        const search = filters.getByRole('searchbox');
        await kind.selectOption('password_reset');
        await status.selectOption('success');
        await search.fill('重置密码');
        await filters.getByRole('button', {name: '筛选', exact: true}).click();
        await page.waitForURL(url => url.searchParams.get('status') === 'success');
        const rows = page.getByRole('region', {name: '审计事件列表'}).locator('tbody tr');
        const current = page.locator('.pagination-links [aria-current="page"]');
        const top = page.locator('.pagination-top');
        const bottom = page.locator('.pagination-bottom');
        assert.equal(await rows.count(), 10);
        assert.match(await top.locator('.pagination-count').innerText(), /共 26 条/);
        assert.deepEqual(await current.allTextContents(), ['1', '1']);
        const first = await rows.first().innerText();

        await top.getByRole('link', {name: '下一页'}).click();
        await page.waitForURL(url => url.searchParams.get('page') === '2');
        assert.deepEqual(await current.allTextContents(), ['2', '2']);
        assert.notEqual(await rows.first().innerText(), first);
        assert.equal(await kind.inputValue(), 'password_reset');
        assert.equal(await status.inputValue(), 'success');
        assert.equal(await search.inputValue(), '重置密码');
        const eventId = await rows.first().locator('td').nth(5).innerText();
        assert.match(eventId, /^[a-f0-9]{32}$/);

        await bottom.getByRole('link', {name: '上一页'}).click();
        await page.waitForURL(url => url.searchParams.get('page') === '1');
        assert.equal(await rows.first().innerText(), first);

        const size = bottom.locator('.pagination-sizes');
        await size.getByLabel('每页条数').selectOption('25');
        await size.getByRole('button', {name: '应用'}).click();
        await page.waitForURL(url => url.searchParams.get('per_page') === '25');
        assert.equal(new URL(page.url()).searchParams.has('page'), false);
        assert.equal(await rows.count(), 25);
        assert.match(await bottom.locator('.pagination-count').innerText(), /共 26 条/);
        assert.equal(await top.getByLabel('每页条数').inputValue(), '25');
        assert.equal(await rows.first().innerText(), first);
        assert.equal(await status.inputValue(), 'success');

        await search.fill(eventId);
        await filters.getByRole('button', {name: '筛选', exact: true}).click();
        await page.waitForURL(url => url.searchParams.get('q') === eventId);
        assert.equal(await rows.count(), 1);
        assert.equal(await rows.first().locator('td').nth(5).innerText(), eventId);
        await filters.getByRole('link', {name: '清除筛选', exact: true}).click();
        await page.waitForURL(origin + '/console/audit/');
        assert.equal(await search.inputValue(), '');
        assert.equal(await status.inputValue(), '');
    }

    async function fit(page, selectors) {
        const sizes = await page.evaluate(selectors => ({
            viewport: document.documentElement.clientWidth,
            content: document.documentElement.scrollWidth,
            outside: selectors.flatMap(selector => Array.from(document.querySelectorAll(selector)).flatMap(element => {
                const {width, left, right} = element.getBoundingClientRect();
                return width > 0 && (left < -1 || right > document.documentElement.clientWidth + 1) ? [selector] : [];
            })),
        }), selectors);
        assert.ok(sizes.content <= sizes.viewport, 'Page overflows at ' + sizes.viewport + 'px');
        assert.deepEqual(sizes.outside, []);
    }

    async function capture(page, name, locator = page) {
        if (!output) return;
        await page.evaluate(() => document.fonts.ready);
        await locator.screenshot({path: join(output, name), animations: 'disabled'});
        saved.push(name);
    }

    async function checkErrorPage(page, response, {status, language, heading, message, destination, actionLabel, screenshot}) {
        assert.equal(response.status(), status);
        assert.match(response.headers()['content-type'], /^text\/html\b/);
        await page.locator('.error-page').waitFor();
        assert.equal(await page.locator('html').getAttribute('lang'), language);
        const html = await response.text();
        assert.doesNotMatch(html, /CSRF verification failed|CSRF (?:cookie not set|token missing)|DEBUG\s*=|Traceback|Django tried/i);
        assert.doesNotMatch(html, /error-browser-synthetic-field|browser-check-missing/);
        const main = page.getByRole('main');
        assert.equal(await main.getByRole('heading', {level: 1}).innerText(), heading);
        assert.equal(await main.locator('p').innerText(), message);
        await fit(page, ['main', 'main h1', 'main p', 'main a']);
        const action = main.getByRole('link');
        assert.equal(await action.innerText(), actionLabel);
        assert.equal(await action.getAttribute('href'), destination);
        await capture(page, screenshot);
        await page.keyboard.press('Tab');
        assert.equal(await action.evaluate(link => link === document.activeElement), true);
        const [returned] = await Promise.all([
            page.waitForResponse(result => result.url() === origin + destination
                && result.request().method() === 'GET' && result.request().isNavigationRequest()),
            page.keyboard.press('Enter'),
        ]);
        assert.equal(returned.status(), 200);
        if (destination === login) {
            await page.locator(`form[action="${login}"] input[name="csrfmiddlewaretoken"]`).waitFor({state: 'attached'});
        }
    }

    async function rejectLoginWithoutToken(page, expected) {
        await visit(page, login);
        const form = page.locator(`form[action="${login}"]`);
        await form.locator('input[name="username"]').fill('error-browser-synthetic-field-user');
        await form.locator('input[name="password"]').fill('error-browser-synthetic-field-password');
        await form.locator('input[name="csrfmiddlewaretoken"]').evaluate(token => token.remove());
        const [response] = await Promise.all([
            page.waitForResponse(result => result.url() === origin + login && result.request().method() === 'POST'),
            form.getByRole('button', {name: /登录管理台|Sign in to the management console/i}).click(),
        ]);
        const submitted = new URLSearchParams(response.request().postData());
        assert.equal(submitted.get('username'), 'error-browser-synthetic-field-user');
        assert.equal(submitted.has('csrfmiddlewaretoken'), false);
        await checkErrorPage(page, response, {status: 403, destination: login, ...expected});
    }

    async function loadLogin(page) {
        await visit(page, login);
        const form = page.getByRole('form', {name: '本地管理员登录'});
        const directory = page.getByRole('region', {name: '目录管理员'});
        const submit = form.getByRole('button', {name: '登录管理台'});
        const primary = await submit.boundingBox();
        const alternate = await directory.boundingBox();
        const card = await form.boundingBox();
        assert.ok(primary && alternate && card, 'Both login routes are visible');
        assert.ok(primary.height >= 44 && Math.abs(primary.width - card.width) <= 1);
        assert.ok(alternate.y - (primary.y + primary.height) >= 12, 'The second login route follows the local form');
        assert.equal(await form.getAttribute('action'), login);
        assert.equal(await directory.getByRole('link', {name: '前往员工登录'}).getAttribute('href'), '/login');
        assert.equal(await form.getByLabel('本地管理员账号').getAttribute('autocomplete'), 'username');
        assert.equal(await form.getByLabel('管理台密码').getAttribute('autocomplete'), 'current-password');
        await fit(page, ['.console-sign-in', '.console-local-login', '.console-login-directory']);
    }

    async function passwordLogin(page) {
        await page.getByLabel('本地管理员账号').fill(credentials.username);
        await page.getByLabel('管理台密码').fill(credentials.password);
        await page.getByRole('button', {name: '登录管理台'}).click();
    }

    function totp(secret, next = false) {
        return execFileSync(python, ['-B', '-c',
            'import pyotp,sys,time; print(pyotp.TOTP(sys.stdin.read().strip()).at(time.time()+int(sys.argv[1])))',
            next ? '30' : '0',
        ], {input: secret, encoding: 'utf8'}).trim();
    }

    const pc = await open(desktop);
    await rejectLoginWithoutToken(pc, {
        language: 'zh-hans', heading: '请求验证未通过', message: '请重新打开页面后再试。', actionLabel: '返回控制台登录',
        screenshot: 'console-csrf-403-desktop-zh.png',
    });
    await checkErrorPage(pc, await pc.goto(origin + '/console/browser-check-missing/'), {
        status: 404, language: 'zh-hans', heading: '页面不存在', message: '请检查页面地址，或返回入口。',
        actionLabel: '返回控制台登录',
        destination: login, screenshot: 'console-404-desktop-zh.png',
    });
    const englishPhone = await open(mobile, {locale: 'en-US', isMobile: true, hasTouch: true});
    await rejectLoginWithoutToken(englishPhone, {
        language: 'en', heading: 'Could not complete the request', message: 'Reopen the page and try again.',
        actionLabel: 'Back to console sign-in',
        screenshot: 'console-csrf-403-mobile-en.png',
    });
    await englishPhone.setViewportSize(narrow);
    await checkErrorPage(englishPhone, await englishPhone.goto(origin + '/browser-check-missing/'), {
        status: 404, language: 'en', heading: 'Page not found', message: 'Check the address or use the link below.',
        actionLabel: 'Back to home',
        destination: '/', screenshot: 'employee-404-mobile-en.png',
    });
    await englishPhone.context().close();
    await loadLogin(pc);
    await pc.locator('.language-selector > summary').click();
    await pc.locator('.language-selector button[name="language"][value="en"]').click();
    const englishLogin = pc.getByRole('form', {name: 'Local administrator sign-in'});
    await englishLogin.getByRole('button', {name: 'Sign in to the management console'}).waitFor();
    assert.equal(new URL(pc.url()).pathname, login);
    assert.equal(await pc.locator('html').getAttribute('lang'), 'en');
    await pc.locator('.language-selector > summary').click();
    await pc.locator('.language-selector button[name="language"][value="zh-hans"]').click();
    await pc.getByRole('form', {name: '本地管理员登录'}).waitFor();
    assert.equal(new URL(pc.url()).pathname, login);
    assert.equal(await pc.locator('html').getAttribute('lang'), 'zh-hans');
    await capture(pc, 'console-login-desktop.png');
    await pc.getByLabel('本地管理员账号').focus();
    await pc.keyboard.press('Tab');
    assert.equal(await pc.getByLabel('管理台密码').evaluate(input => input === document.activeElement), true);
    await pc.keyboard.press('Tab');
    assert.equal(await pc.getByRole('button', {name: '登录管理台'}).evaluate(button => button === document.activeElement), true);

    const phone = await open(mobile, {isMobile: true, hasTouch: true});
    await loadLogin(phone);
    await capture(phone, 'console-login-mobile.png');
    await phone.setViewportSize(narrow);
    await loadLogin(phone);
    await capture(phone, 'console-login-320.png');
    await phone.getByRole('link', {name: '前往员工登录'}).tap();
    await phone.waitForURL(origin + '/login');
    for (const path of ['/login', '/']) {
        await visit(phone, path);
        assert.equal(await phone.locator('a[href^="/console"], form[action^="/console"]').count(), 0);
    }

    await visit(pc, '/login');
    await pc.locator('#directory-password').fill('dummy-directory-password');
    await pc.getByRole('link', {name: '本地管理员登录'}).click();
    await pc.waitForURL(origin + '/login?method=local');
    assert.equal(await pc.locator('#local-password').inputValue(), '');
    assert.equal(await pc.locator('form.employee-form').getAttribute('action'), login);
    assert.equal(await pc.locator('.login-assistance, #directory-password').count(), 0);
    await capture(pc, 'shared-local-login.png');
    await pc.getByRole('link', {name: '企业账号登录'}).click();
    assert.equal(await pc.locator('#directory-password').inputValue(), '');
    await pc.getByRole('link', {name: '本地管理员登录'}).click();
    await passwordLogin(pc);
    await pc.waitForURL(origin + '/console/mfa/activate/');
    await pc.getByLabel('激活码').fill(credentials.activation);
    await pc.getByRole('button', {name: '验证激活码'}).click();
    const secret = await pc.locator('#console-mfa-secret').innerText();
    await pc.getByLabel('认证器显示的六位口令').fill(totp(secret));
    await pc.getByRole('button', {name: '确认绑定'}).click();
    await pc.getByRole('link', {name: '已保存，进入管理台'}).click();
    assert.equal(await pc.locator('h1').innerText(), '管理概览');
    await checkAuditPagination(pc);

    await loadLogin(phone);
    await passwordLogin(phone);
    await phone.waitForURL(origin + '/console/mfa/challenge/');
    await fit(phone, ['.console-sign-in']);
    await capture(phone, 'console-mfa-320.png');
    await phone.getByLabel('动态口令或恢复码').fill(totp(secret, true));
    await phone.getByRole('button', {name: '验证并登录'}).click();
    await phone.waitForURL(origin + '/console/');
    assert.equal(await phone.locator('h1').innerText(), '管理概览');

    await pc.locator('#console-navigation [aria-controls="console-nav-platform"]').click();
    await pc.locator('#console-navigation').getByRole('link', {name: '配置中心'}).click();
    await pc.getByRole('searchbox', {name: '搜索配置目录'}).waitFor();
    await visit(pc, '/console/settings/?mode=yaml');
    const search = pc.locator('#config-group-search');
    await search.fill('extensions.ui_preview.caption');
    await pc.locator('#config-module-list a:visible').click();
    assert.equal(new URL(pc.url()).searchParams.get('mode'), 'yaml');
    assert.match(await pc.locator('#config-yaml-draft').inputValue(), /ui_preview/);
    assert.match(await pc.locator('#config-yaml-draft').inputValue(), /caption:/);
    await capture(pc, 'console-extension-yaml.png', pc.locator('#config-yaml-draft'));
    await search.fill('ldap.managed_targets');
    await pc.locator('#config-module-list a:visible').click();
    const directoryTargets = pc.locator('details').filter({hasText: '可用目录连接组合'});
    await directoryTargets.locator('summary').click();
    const directoryChoices = directoryTargets.locator('pre');
    assert.match(await directoryChoices.innerText(), /alternate\.invalid:1636/);
    assert.equal(await pc.locator('[name="config-ldap.login_password"]').inputValue(), '');
    await capture(pc, 'console-directory-picker.png', directoryChoices);
    await search.fill('branding.name');
    const results = pc.locator('#config-module-list a[data-config-module-link]:visible');
    assert.equal(await results.count(), 1);
    const group = new URL(await results.first().getAttribute('href'), origin).searchParams.get('group');
    assert.match(group, /^[a-z0-9._-]{1,100}$/);
    await results.first().click();
    const yaml = pc.locator('#config-yaml-draft');
    assert.match(await yaml.inputValue(), /验收演示站点/);
    await capture(pc, 'console-config-desktop.png');
    await yaml.fill('branding: {name: "验收演示草稿"}');
    await pc.getByRole('button', {name: '预览差异'}).click();
    await pc.getByText('预览已生成。', {exact: false}).waitFor();
    assert.match(await pc.locator('#config-diff').innerText(), /验收演示草稿/);
    assert.match(await pc.locator('.config-version-strip').innerText(), /我的草稿\s*暂无/);
    await pc.getByRole('button', {name: '保存草稿'}).click();
    assert.match(await pc.locator('.config-version-strip').innerText(), /我的草稿\s*已保存/);

    const originalYaml = await yaml.inputValue();
    const yamlHeight = (await yaml.boundingBox()).height;
    await pc.getByRole('button', {name: '展开编辑区'}).click();
    assert.ok((await yaml.boundingBox()).height > yamlHeight);
    await yaml.press('Escape');
    await yaml.fill('branding:');
    await yaml.press('End');
    await yaml.press('Enter');
    assert.equal(await yaml.inputValue(), 'branding:\n  ');
    await yaml.fill(originalYaml);
    assert.ok((await yaml.inputValue()).includes('验收演示草稿'), 'YAML editor should include the saved draft');
    await yaml.fill('branding:\n  name: "验收发布站点"\n');
    await pc.getByRole('button', {name: '预览差异'}).click();
    await pc.getByText('预览已生成。', {exact: false}).waitFor();
    assert.match(await pc.locator('#config-diff').innerText(), /验收发布站点/);
    await pc.getByRole('button', {name: '保存草稿'}).click();
    assert.match(await pc.locator('#config-diff').innerText(), /验收发布站点/);
    await capture(pc, 'console-yaml-draft.png', pc.locator('#config-diff'));

    const publication = pc.locator('summary[aria-haspopup="dialog"]').getByText('确认发布', {exact: true});
    await publication.click();
    const dialog = pc.getByRole('dialog', {name: '确认发布'});
    await dialog.waitFor();
    await capture(pc, 'console-publish-dialog.png', dialog);
    await pc.keyboard.press('Escape');
    await dialog.waitFor({state: 'hidden'});
    assert.equal(await publication.evaluate(trigger => trigger === document.activeElement), true);
    await publication.click();
    await dialog.getByLabel('当前管理密码').fill(credentials.password);
    await dialog.getByRole('button', {name: '发布草稿'}).click();
    await pc.getByText('待重启', {exact: true}).waitFor();
    const version = pc.locator('.config-version-strip');
    assert.match(await version.innerText(), /Web 运行版本\s*启动 YAML[\s\S]*已发布版本\s*1/);
    await capture(pc, 'console-published.png', version);

    await pc.getByRole('button', {name: '预演移除 合成界面模块'}).click();
    const retirement = pc.locator('#config-module-retirement');
    assert.match(await retirement.innerText(), /extensions\.ui_preview/);
    assert.match(await retirement.innerText(), /仍引用此扩展/);
    await capture(pc, 'console-retirement-preview.png', retirement);

    await pc.getByText('高级工具', {exact: true}).click();
    await pc.getByRole('link', {name: '部署变更工具'}).click();
    await pc.getByRole('button', {name: '载入当前部署'}).click();
    await pc.getByText('已载入部署变更文件。', {exact: true}).waitFor();
    const deployment = pc.locator('[data-yaml-content]');
    const raw = await deployment.inputValue();
    assert.ok(raw.includes('验收演示站点'), 'Expected the public entry of the deployment file');
    for (const value of ['offline-service-password', 'offline-agent-secret', 'offline-tests-secret-key-for-django']) {
        assert.ok(!raw.includes(value), 'Deployment projection must mask credentials');
    }
    await deployment.fill(raw.replace('验收演示站点', '候选部署名称'));
    const checked = pc.waitForResponse(response => response.request().method() === 'POST' &&
        response.url().includes('document=patch'));
    await pc.getByRole('button', {name: '提交结构校验'}).click();
    const result = await (await checked).json();
    assert.equal(result.ok, true);
    assert.deepEqual(result.covered_changes, [{path: 'branding.name', source: '已发布托管覆盖'}]);
    const coverage = pc.getByRole('list', {name: '受托管覆盖的变更'});
    await coverage.waitFor();
    await capture(pc, 'console-deployment-coverage.png', coverage);

    await visit(pc, '/console/integrations/');
    const oidc = pc.locator('#integration-oidc');
    await oidc.locator(':scope > summary').click();
    await oidc.getByText('预览启用后的回调', {exact: true}).click();
    const callbacks = oidc.locator('details').filter({hasText: '预览启用后的回调'});
    assert.match(await callbacks.innerText(), /entry=default\.oidc/);
    assert.match(await callbacks.innerText(), /entry=default\.wework/);
    await capture(pc, 'console-callback-preview.png', callbacks);

    await phone.setViewportSize(mobile);
    await visit(phone, '/console/settings/');
    const menu = phone.locator('[data-console-menu-toggle]');
    await menu.waitFor();
    assert.equal(await menu.getAttribute('aria-expanded'), 'false');
    await menu.tap();
    assert.equal(await menu.getAttribute('aria-expanded'), 'true');
    const platformMenu = phone.locator('#console-navigation [aria-controls="console-nav-platform"]');
    await platformMenu.tap();
    await phone.locator('#console-navigation').getByRole('link', {name: '配置中心'}).waitFor({state: 'visible'});
    await capture(phone, 'console-menu-mobile.png');
    await platformMenu.focus();
    await phone.keyboard.press('Escape');
    assert.equal(await menu.getAttribute('aria-expanded'), 'true');
    await phone.keyboard.press('Escape');
    assert.equal(await menu.getAttribute('aria-expanded'), 'false');
    await fit(phone, ['.topbar-inner', '#main-content', '.config-sidebar']);
    await capture(phone, 'console-config-mobile.png');
    await phone.setViewportSize(narrow);
    await fit(phone, ['.topbar-inner', '#main-content', '.config-sidebar']);
    await capture(phone, 'console-config-320.png');

    assert.deepEqual(errors, []);
    console.log('Console error pages, language switching, local login, activation, TOTP, audit filters and pagination, configuration drafts and mobile layout passed.');
    if (saved.length) console.log('Screenshots: ' + saved.join(', '));
} finally {
    try {
        if (browser) await browser.close();
    } finally {
        fixture.kill();
        await closed;
        lines.close();
        await rm(state, {recursive: true, force: true});
    }
}
