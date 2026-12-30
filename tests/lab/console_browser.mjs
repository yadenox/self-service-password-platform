import assert from 'node:assert/strict';
import {execFileSync, spawn} from 'node:child_process';
import {once} from 'node:events';
import {mkdir, mkdtemp, readFile, rm} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';

const require = createRequire(import.meta.url);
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
    await loadLogin(pc);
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

    await loadLogin(phone);
    await passwordLogin(phone);
    await phone.waitForURL(origin + '/console/mfa/challenge/');
    await fit(phone, ['.console-sign-in']);
    await capture(phone, 'console-mfa-320.png');
    await phone.getByLabel('动态口令或恢复码').fill(totp(secret, true));
    await phone.getByRole('button', {name: '验证并登录'}).click();
    await phone.waitForURL(origin + '/console/');
    assert.equal(await phone.locator('h1').innerText(), '管理概览');

    await pc.locator('nav[aria-label="控制台导航"]').getByRole('link', {name: '配置中心'}).click();
    const search = pc.locator('#config-group-search');
    await search.fill('extensions.ui_preview.caption');
    await pc.locator('#config-module-list a:visible').click();
    assert.equal(new URL(pc.url()).searchParams.get('mode'), 'yaml');
    assert.match(await pc.locator('#config-yaml-draft').inputValue(), /ui_preview/);
    assert.match(await pc.locator('#config-yaml-draft').inputValue(), /caption:/);
    await capture(pc, 'console-extension-yaml.png', pc.locator('#config-yaml-draft'));
    await search.fill('ldap.managed_targets');
    await pc.locator('#config-module-list a:visible').click();
    await pc.getByText('可用目录连接组合').click();
    assert.match(await pc.locator('.config-locked').innerText(), /alternate.invalid:1636/);
    assert.equal(await pc.locator('[name="config-ldap.login_password"]').inputValue(), '');
    await capture(pc, 'console-directory-picker.png', pc.locator('.config-locked'));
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

    const publication = pc.locator('summary').getByText('确认发布', {exact: true});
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
    await phone.locator('#console-navigation').getByRole('link', {name: '配置中心'}).waitFor({state: 'visible'});
    await capture(phone, 'console-menu-mobile.png');
    await phone.keyboard.press('Escape');
    assert.equal(await menu.getAttribute('aria-expanded'), 'false');
    await fit(phone, ['.topbar-inner', '#main-content', '.config-sidebar']);
    await capture(phone, 'console-config-mobile.png');
    await phone.setViewportSize(narrow);
    await fit(phone, ['.topbar-inner', '#main-content', '.config-sidebar']);
    await capture(phone, 'console-config-320.png');

    assert.deepEqual(errors, []);
    console.log('Console local login, activation, TOTP, configuration drafts and mobile layout passed.');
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
