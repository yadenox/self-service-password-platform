import assert from 'node:assert/strict';
import {spawn, spawnSync} from 'node:child_process';
import {copyFile, mkdir, mkdtemp, readdir, rm} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {join, resolve} from 'node:path';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.SSPP_PLAYWRIGHT_MODULE || 'playwright');
const repository = fileURLToPath(new URL('../../', import.meta.url));
const videoOnly = process.argv[2] === '--video-only';
const videoLanguage = videoOnly ? process.argv[3] : 'en';
assert.ok(['en', 'zh-hans'].includes(videoLanguage), 'Use --video-only en or --video-only zh-hans');
const defaultOutput = join(repository, videoLanguage === 'zh-hans' ? 'docs/screenshot' : 'docs/en/screenshot');
const output = resolve((videoOnly ? process.argv[4] : process.argv[2]) || defaultOutput);
const ffmpeg = process.env.SSPP_FFMPEG || 'ffmpeg';
const desktop = {width: 1440, height: 900};
const directoryViewport = {width: 1440, height: 760};
const mobile = {width: 390, height: 844};
const phone = {viewport: mobile, isMobile: true, hasTouch: true};
const bilingualStills = ['realms.png', 'unlock.png'];
const separateStills = new Set([
    'feishu-center.png', 'feishu-mobile.png', 'feishu-redirect.png', 'feishu-workbench.png',
    'recovery-code.png', 'recovery-passkey.png', 'recovery-totp.png',
    'sms-code.png', 'sms-request.png', 'sms-success.png',
    'wecom-center.png', 'wecom-redirect.png', 'wecom-workbench.png',
    'workplace-demo-poster.png', 'workplace-mobile.png',
]);
const newPassword = 'Demo!Updated29';
const untranslatedPages = new Map();

async function withDemo(run) {
    const fixture = spawn(process.env.SSPP_TEST_PYTHON || 'python3', ['-Bu', '-m', 'tests.lab.demo', '--port', '0'], {
        cwd: repository, stdio: ['ignore', 'pipe', 'inherit'],
    });
    const closed = new Promise(resolve => fixture.once('close', resolve));
    const lines = createInterface({input: fixture.stdout});
    const messages = lines[Symbol.asyncIterator]();
    let failed;
    fixture.once('error', error => {
        failed = error;
        lines.close();
    });

    async function receive(event, matches = () => true) {
        let timeout;
        const deadline = new Promise((_, reject) => {
            timeout = setTimeout(() => reject(new Error(`Demo did not send ${event}`)), 20_000);
        });
        try {
            while (true) {
                const {done, value} = await Promise.race([messages.next(), deadline]);
                if (done) throw failed || new Error(`Demo exited before sending ${event}`);
                const message = JSON.parse(value);
                if (message.event === event && matches(message)) return message;
            }
        } finally {
            clearTimeout(timeout);
        }
    }

    try {
        const demo = await receive('ready');
        assert.match(demo.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
        await run(demo, receive);
    } finally {
        fixture.kill('SIGTERM');
        await closed;
        lines.close();
    }
}

async function withPage(browser, origin, options, run) {
    const context = await browser.newContext({locale: 'en-US', deviceScaleFactor: 1, ...options});
    const errors = [];
    try {
        await context.route('**/*', route => new URL(route.request().url()).origin === origin
            ? route.continue()
            : route.abort('blockedbyclient'));
        const page = await context.newPage();
        page.setDefaultTimeout(8_000);
        page.setDefaultNavigationTimeout(25_000);
        page.on('pageerror', error => errors.push(error.message));
        page.on('response', response => {
            const {pathname} = new URL(response.url());
            if (response.status() >= 500 || (pathname.startsWith('/static/') && response.status() >= 400)) {
                errors.push(`${response.status()} ${pathname}`);
            }
        });
        try {
            await run(page);
        } catch (error) {
            for (const detail of errors) console.error(detail);
            throw error;
        }
        assert.deepEqual(errors, []);
    } finally {
        await context.close();
    }
}

async function visit(page, origin, path) {
    const response = await page.goto(new URL(path, origin).href, {waitUntil: 'domcontentloaded'});
    assert.equal(response.status(), 200, path);
}

async function checkEnglish(page) {
    await page.evaluate(() => document.fonts.ready);
    assert.match(await page.locator('html').getAttribute('lang'), /^en\b/);
    const lines = (await page.locator('body').innerText()).split('\n');
    const untranslated = lines.filter(line => /\p{Script=Han}/u.test(line) && line.trim() !== '简体中文');
    if (untranslated.length) {
        const {pathname} = new URL(page.url());
        const previous = untranslatedPages.get(pathname) || [];
        const findings = [...new Set([...previous, ...untranslated])];
        if (findings.length > previous.length) console.error(`Untranslated text at ${pathname}: ${findings.join(' | ')}`);
        untranslatedPages.set(pathname, findings);
    }
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
    assert.equal(overflow, false, `Horizontal overflow at ${new URL(page.url()).pathname}`);
}

async function still(page, folder, name, {language = 'en', fullPage = true} = {}) {
    await page.waitForLoadState('networkidle');
    if (language === 'en') {
        await checkEnglish(page);
    } else {
        await page.evaluate(() => document.fonts.ready);
        assert.equal(await page.locator('html').getAttribute('lang'), language);
    }
    await page.screenshot({path: join(folder, name), fullPage, animations: 'disabled'});
    console.log(`${language} ${name}`);
}

function loginPath(employee) {
    return `/login?${new URLSearchParams({realm: employee.realm})}`;
}

async function signIn(page, demo, password = demo.employee.password) {
    await page.locator('#directory-username').fill(demo.employee.username);
    await page.locator('#directory-password').fill(password);
    await page.locator('.login-page form button[type="submit"]').click();
    await page.waitForURL(`${demo.origin}/serviceCenter`);
    await page.locator('#my-account-heading').waitFor({state: 'visible'});
}

async function signInConsole(page, {origin, admin}) {
    await visit(page, origin, '/console/login/');
    await page.locator('input[name="username"]').fill(admin.username);
    await page.locator('input[name="password"]').fill(admin.password);
    await page.locator('.console-local-login button[type="submit"]').click();
    await page.locator('#console-verification-code').fill(admin.recoveryCode);
    await page.locator('button[type="submit"][form="console-challenge-form"]').click();
    await page.waitForURL(`${origin}/console/`);
}

async function switchRealm(page, realm) {
    const selector = page.locator('details.console-realm');
    await selector.locator(':scope > summary').click();
    const option = selector.locator(`button[name="realm"][value="${realm}"]`);
    await option.click();
    await option.waitFor({state: 'detached'});
    await page.waitForLoadState('domcontentloaded');
}

async function showDirectoryConfiguration(page, {origin, employee, approvalRealm}) {
    await visit(page, origin, `/console/settings/?${new URLSearchParams({group: `${approvalRealm}.ldap`})}`);
    await page.locator('#config-group-search').fill('ldap.host');
    const modules = page.locator('#config-module-list');
    await modules.locator(`a[href*="group=${employee.realm}.ldap"]`).waitFor({state: 'visible'});
    await modules.locator(`[data-realm="${approvalRealm}"] a[aria-current="page"]`).waitFor({state: 'visible'});
    const heading = page.locator('#config-editor-heading');
    assert.match(await heading.innerText(), /research/i);
    await heading.click();
    const credentials = await page.locator('input[type="password"]').evaluateAll(inputs => inputs.map(input => input.value));
    assert.ok(credentials.every(value => value === ''), 'Directory credential fields must be empty');
}

async function showUnlock(page, {origin, lockedEmployee}) {
    const query = new URLSearchParams({operation: 'unlock', realm: lockedEmployee.realm});
    await visit(page, origin, `/recover?${query}`);
    await page.locator('#recovery-username').fill(lockedEmployee.username);
    await page.locator('h1').click();
    assert.equal(await page.locator('#recovery-response').count(), 0);
}

async function beginRecovery(page, employee, type) {
    const selection = page.locator('#recovery-username');
    await type(selection, employee.username);
    const email = page.getByRole('radio', {name: /e-?mail|邮件|邮箱/i});
    if (await email.count()) await email.check();
    await page.locator('form:has(#recovery-username) button[type="submit"]').click();
    await page.locator('#recovery-response').waitFor({state: 'visible'});
}

async function verifyRecovery(page, staff, receive, type) {
    const {code} = await receive('recovery_code', message => message.recipient === staff.email);
    const input = page.locator('#recovery-response');
    await type(input, code);
    await page.locator('form:has(#recovery-response) button[type="submit"]').click();
    await page.locator('#resetPasswordForm button[type="submit"]').waitFor({state: 'visible'});
    await page.locator('#resetPasswordForm .form-readiness').waitFor({state: 'hidden'});
}

async function captureStills(browser, demo, receive, folder) {
    const {origin, employee, approvalRealm} = demo;
    const capture = (page, name, options) => still(page, folder, name, options);

    await withPage(browser, origin, {viewport: desktop}, async page => {
        await visit(page, origin, '/');
        await capture(page, 'home-desktop.png');
        await visit(page, origin, loginPath(employee));
        await capture(page, 'login.png');
        await signIn(page, demo);
        await capture(page, 'employee-desktop.png');
        const menu = page.locator('[data-employee-account-menu]');
        await menu.locator('summary').click();
        await menu.locator('form[action="/console/employee/"] button').waitFor({state: 'visible'});
        await capture(page, 'account-menu.png');
        await page.keyboard.press('Escape');
        await page.locator('.dashboard-primary a[href^="/changePassword"]').click();
        await page.locator('#changePasswordForm .form-readiness').waitFor({state: 'hidden'});
        await capture(page, 'change-password.png');
    });

    await withPage(browser, origin, phone, async page => {
        await visit(page, origin, loginPath(employee));
        await capture(page, 'login-mobile.png');
        await signIn(page, demo);
        await capture(page, 'employee-mobile.png');
        await page.locator('.employee-navigation a[href^="/security"]').click();
        await page.locator('#recovery-settings-heading').waitFor({state: 'visible'});
        await capture(page, 'security.png');
    });

    await withPage(browser, origin, phone, async page => {
        await visit(page, origin, `/forgotPassword?${new URLSearchParams({realm: employee.realm})}`);
        assert.ok(await page.getByRole('radio').count() >= 2);
        await capture(page, 'recovery.png');
        const fill = (input, value) => input.fill(value);
        await beginRecovery(page, employee, fill);
        await verifyRecovery(page, employee, receive, fill);
        await capture(page, 'reset-password.png');
    });

    await withPage(browser, origin, phone, async page => {
        await showUnlock(page, demo);
        await capture(page, 'unlock.png');
    });

    await withPage(browser, origin, {viewport: desktop}, async page => {
        await signInConsole(page, demo);
        await capture(page, 'management.png');
        await switchRealm(page, approvalRealm);
        await page.locator('.main-nav summary[aria-controls="console-nav-operations"]').click();
        await page.locator('.main-nav a[href="/console/approvals/"]').click();
        await page.locator('tbody [data-status="pending"]').first().waitFor({state: 'visible'});
        await capture(page, 'approval.png');
        await page.setViewportSize(directoryViewport);
        await showDirectoryConfiguration(page, demo);
        await capture(page, 'realms.png', {fullPage: false});
    });
}

async function captureChineseStills(browser, demo, folder) {
    const {origin, approvalRealm} = demo;
    const language = 'zh-hans';
    const locale = 'zh-CN';
    await withPage(browser, origin, {viewport: directoryViewport, locale}, async page => {
        await signInConsole(page, demo);
        await switchRealm(page, approvalRealm);
        await showDirectoryConfiguration(page, demo);
        await still(page, folder, 'realms.png', {language, fullPage: false});
    });
    await withPage(browser, origin, {...phone, locale}, async page => {
        await showUnlock(page, demo);
        await still(page, folder, 'unlock.png', {language});
    });
}

async function recordRecovery(browser, demo, receive, folder, language = 'en') {
    const {origin, employee} = demo;
    const viewport = {width: 1120, height: 800};
    const locale = language === 'zh-hans' ? 'zh-CN' : 'en-US';
    const checkPage = async page => {
        if (language === 'en') return checkEnglish(page);
        await page.evaluate(() => document.fonts.ready);
        assert.equal(await page.locator('html').getAttribute('lang'), language);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    };
    let recording;
    await withPage(browser, origin, {viewport, locale, recordVideo: {dir: folder, size: viewport}}, async page => {
        const pause = milliseconds => page.waitForTimeout(milliseconds);
        const type = async (input, value) => {
            await input.click();
            await pause(250);
            await input.pressSequentially(value, {delay: 70});
            await pause(400);
        };
        recording = page.video();
        await visit(page, origin, loginPath(employee));
        await checkPage(page);
        const forgot = page.locator('.login-assistance a[href^="/forgotPassword"]:visible');
        await pause(2400);
        await forgot.hover();
        await pause(900);
        await forgot.click();
        await checkPage(page);
        await pause(2300);
        await beginRecovery(page, employee, type);
        await checkPage(page);
        await pause(2900);
        await verifyRecovery(page, employee, receive, async (input, value) => {
            if (language === 'zh-hans') await input.evaluate(element => { element.style.webkitTextSecurity = 'disc'; });
            await type(input, value);
        });
        await checkPage(page);
        await pause(2800);
        const reset = page.locator('#resetPasswordForm');
        await type(reset.locator('#new_password'), newPassword);
        await type(reset.locator('#confirm_password'), newPassword);
        await pause(900);
        const write = page.waitForResponse(`${origin}/api/password/reset`);
        await reset.locator('button[type="submit"]').click();
        const result = await (await write).json();
        assert.equal(result.success, true);
        assert.equal(result.data.authorization_consumed, true);
        await reset.locator('.form-result').waitFor({state: 'visible'});
        await checkPage(page);
        await pause(3900);

        await page.locator('.header-nav .header-action:visible').click();
        if (new URL(page.url()).pathname === '/serviceCenter') {
            await page.locator('.login-methods a[href^="/login"]:visible').first().click();
        }
        await pause(1000);
        await type(page.locator('#directory-username'), employee.username);
        await type(page.locator('#directory-password'), newPassword);
        await page.locator('.login-page form button[type="submit"]').click();
        await page.waitForURL(`${origin}/serviceCenter`);
        await page.locator('#my-account-heading').waitFor({state: 'visible'});
        await checkPage(page);
        await pause(4100);
    });
    const source = await recording.path();
    const info = spawnSync(ffmpeg, ['-hide_banner', '-i', source], {encoding: 'utf8'});
    if (info.error) throw info.error;
    const duration = info.stderr.match(/Duration: (\d+):(\d+):(\d+\.\d+)/);
    assert.ok(duration, 'FFmpeg did not report a recording duration');
    const [hours, minutes, seconds] = duration.slice(1).map(Number);
    const durationSeconds = hours * 3600 + minutes * 60 + seconds;
    assert.ok(durationSeconds > 0 && durationSeconds < 60, `Unexpected recording duration: ${durationSeconds} seconds`);
    const encoded = spawnSync(ffmpeg, [
        '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', source,
        '-an', '-c:v', 'libx264', '-preset', 'medium', '-crf', '20', '-pix_fmt', 'yuv420p',
        '-movflags', '+faststart', join(folder, 'recovery-demo.mp4'),
    ], {stdio: 'inherit'});
    if (encoded.error) throw encoded.error;
    assert.equal(encoded.status, 0, 'FFmpeg could not encode the recovery demo');
}

// Set SSPP_TEST_PYTHON to a Python with the project dependencies and install Playwright Chromium.
// Set SSPP_FFMPEG if the H.264-capable FFmpeg executable is outside PATH.
// Use --video-only <en|zh-hans> [output directory] to record one language without taking screenshots.
const workspace = await mkdtemp(join(tmpdir(), 'sspp-capture-'));
let browser;
try {
    browser = await chromium.launch(process.env.SSPP_CHROMIUM_BIN ?
        {executablePath: process.env.SSPP_CHROMIUM_BIN} : {});
    let images = [];
    if (!videoOnly) {
        const chineseOutput = resolve(process.argv[3] || join(repository, 'docs/screenshot'));
        const chinese = join(workspace, 'zh-hans');
        await mkdir(chinese);
        await withDemo(demo => captureChineseStills(browser, demo, chinese));
        await mkdir(chineseOutput, {recursive: true});
        for (const name of bilingualStills) await copyFile(join(chinese, name), join(chineseOutput, name));
        await withDemo((demo, receive) => captureStills(browser, demo, receive, workspace));
        assert.equal(untranslatedPages.size, 0, 'Captured pages must be fully translated');
        images = (await readdir(workspace)).filter(name => name.endsWith('.png')).sort();
        const originals = (await readdir(join(repository, 'docs/screenshot')))
            .filter(name => name.endsWith('.png') && !separateStills.has(name));
        assert.deepEqual(images, [...new Set([...originals, ...bilingualStills])].sort());
    }
    console.log(`Recording account recovery (${videoLanguage})`);
    await withDemo((demo, receive) => recordRecovery(browser, demo, receive, workspace, videoLanguage));
    assert.equal(untranslatedPages.size, 0, 'Captured pages must be fully translated');
    await mkdir(output, {recursive: true});
    for (const name of [...images, 'recovery-demo.mp4']) await copyFile(join(workspace, name), join(output, name));
} finally {
    try {
        if (browser) await browser.close();
    } finally {
        await rm(workspace, {recursive: true, force: true});
    }
}
