import assert from 'node:assert/strict';
import {spawn, spawnSync} from 'node:child_process';
import {copyFile, mkdir, mkdtemp, rm, writeFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.SSPP_PLAYWRIGHT_MODULE || 'playwright');
const repository = fileURLToPath(new URL('../../', import.meta.url));
const python = process.env.SSPP_TEST_PYTHON || 'python3';
const ffmpeg = process.env.SSPP_FFMPEG || 'ffmpeg';
const record = !process.argv.includes('--stills-only');
const viewport = {width: 1120, height: 800};
const authenticatorOptions = {
    protocol: 'ctap2', transport: 'internal', hasResidentKey: true, hasUserVerification: true,
    isUserVerified: true, automaticPresenceSimulation: true,
};
const methods = [
    {id: 'totp', label: /验证器动态码|authenticator code/i, password: 'Demo!TotpUpdated65'},
    {id: 'code', label: /备用恢复码|recovery code/i, password: 'Demo!CodeUpdated65'},
    {id: 'passkey', label: /通行密钥|passkey/i, password: 'Demo!PasskeyUpdated65'},
];

async function withFixture(run) {
    const fixture = spawn(python, ['-Bu', '-m', 'tests.lab.factor_preview'], {
        cwd: repository, stdio: ['ignore', 'pipe', 'inherit'],
    });
    const closed = new Promise(resolve => fixture.once('close', resolve));
    const lines = createInterface({input: fixture.stdout});
    let timer;
    try {
        const ready = await Promise.race([
            new Promise((resolve, reject) => {
                lines.once('line', resolve);
                fixture.once('error', reject);
            }),
            closed.then(() => { throw new Error('Recovery fixture stopped before startup'); }),
            new Promise((_, reject) => {
                timer = setTimeout(() => reject(new Error('Recovery fixture did not start')), 20_000);
            }),
        ]);
        const configuration = JSON.parse(ready);
        assert.match(configuration.origin, /^http:\/\/localhost:\d+$/);
        await run(configuration);
    } finally {
        clearTimeout(timer);
        fixture.kill('SIGTERM');
        await closed;
        lines.close();
    }
}

async function withPage(browser, origin, language, footage, run) {
    const context = await browser.newContext({
        viewport, deviceScaleFactor: 1, serviceWorkers: 'block',
        locale: language === 'en' ? 'en-US' : 'zh-CN',
        recordVideo: footage ? {dir: footage, size: viewport} : undefined,
    });
    const errors = [];
    try {
        await context.route('**/*', route => new URL(route.request().url()).origin === origin
            ? route.continue()
            : route.abort('blockedbyclient'));
        const page = await context.newPage();
        page.setDefaultTimeout(10_000);
        page.on('pageerror', error => errors.push(error.message));
        page.on('response', response => {
            const {pathname} = new URL(response.url());
            if (response.status() >= 500 || (pathname.startsWith('/static/') && response.status() >= 400)) {
                errors.push(String(response.status()) + ' ' + pathname);
            }
        });
        const result = await run(page);
        assert.deepEqual(errors, []);
        return result;
    } finally {
        await context.close();
    }
}

async function visit(page, origin, path) {
    const response = await page.goto(new URL(path, origin).href);
    assert.equal(response.status(), 200, path);
}

async function virtualAuthenticator(page) {
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('WebAuthn.enable');
    const {authenticatorId} = await cdp.send('WebAuthn.addVirtualAuthenticator', {options: authenticatorOptions});
    return {cdp, authenticatorId};
}

async function enrollPasskey(browser, {origin, username, password}, language) {
    return withPage(browser, origin, language, null, async page => {
        const {cdp, authenticatorId} = await virtualAuthenticator(page);
        await visit(page, origin, '/login');
        await page.locator('#directory-username').fill(username);
        await page.locator('#directory-password').fill(password);
        await page.locator('.login-page form button[type="submit"]').click();
        await page.waitForURL(origin + '/serviceCenter');
        await visit(page, origin, '/security/passkeys/');
        const registration = page.locator('#passkey-register');
        await registration.locator('#passkey-password').fill(password);
        const registered = page.waitForResponse(origin + '/api/passkeys/register/finish');
        await registration.locator('button[type="submit"]').click();
        assert.equal((await registered).status(), 200, 'Virtual passkey enrollment failed');
        await page.locator('#passkey-remove').waitFor({state: 'visible'});
        const {credentials} = await cdp.send('WebAuthn.getCredentials', {authenticatorId});
        assert.equal(credentials.length, 1);
        return credentials[0];
    });
}

async function markSimulation(page, language, passkey) {
    const text = language === 'en'
        ? (passkey ? 'Local demo · Virtual authenticator' : 'Local demo · Synthetic account')
        : (passkey ? '本地演示 · 虚拟认证器' : '本地演示 · 模拟账号');
    await page.evaluate(text => {
        const caption = document.createElement('p');
        caption.textContent = text;
        Object.assign(caption.style, {
            position: 'fixed', bottom: '14px', right: '16px', zIndex: '10', margin: '0',
            background: '#f1f5f9', color: '#334155', borderRadius: '5px', padding: '4px 8px',
            fontSize: '13px', pointerEvents: 'none',
        });
        document.body.appendChild(caption);
    }, text);
}

async function screenshot(page, language, path) {
    await page.evaluate(() => document.fonts.ready);
    assert.equal(await page.locator('html').getAttribute('lang'), language);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await page.screenshot({path, animations: 'disabled'});
}

async function totpCode(secret) {
    const remaining = 30_000 - Date.now() % 30_000;
    if (remaining < 2500) await new Promise(resolve => setTimeout(resolve, remaining + 50));
    const code = spawnSync(python, ['-Bc',
        'import os, pyotp; print(pyotp.TOTP(os.environ["DEMO_TOTP_SECRET"]).now())',
    ], {encoding: 'utf8', env: {...process.env, DEMO_TOTP_SECRET: secret}});
    if (code.error) throw code.error;
    assert.equal(code.status, 0, 'Could not generate the synthetic TOTP code');
    return code.stdout.trim();
}

async function captureMethod(browser, fixture, language, method, credential, folder) {
    const {origin, username} = fixture;
    const video = await withPage(browser, origin, language, record ? folder : null, async page => {
        const pause = ms => record ? page.waitForTimeout(ms) : Promise.resolve();
        const passkey = method.id === 'passkey';
        if (passkey) {
            const {cdp, authenticatorId} = await virtualAuthenticator(page);
            await cdp.send('WebAuthn.addCredential', {authenticatorId, credential});
        }
        await visit(page, origin, '/forgotPassword');
        await markSimulation(page, language, passkey);
        await page.locator('#recovery-username').fill(username);
        await page.getByRole('radio', {name: method.label}).check();
        await pause(1900);
        await page.locator('form:has(#recovery-username) button[type="submit"]').click();
        const verify = page.locator('form[action="/verify"]');
        await verify.waitFor({state: 'visible'});
        await markSimulation(page, language, passkey);
        assert.match(await page.locator('#verify-heading').innerText(), method.label);
        const response = verify.locator('#recovery-response');
        if (!passkey) {
            assert.equal(await response.inputValue(), '');
            await response.evaluate(element => { element.style.webkitTextSecurity = 'disc'; });
        }
        await screenshot(page, language, join(folder, 'recovery-' + method.id + '.png'));
        await pause(2500);
        if (passkey) {
            await verify.locator('[data-recovery-passkey-start]').click();
        } else {
            await response.fill(method.id === 'totp' ? await totpCode(fixture.totpSecret) : fixture.recoveryCode);
            await verify.locator('button[type="submit"]').click();
        }

        await page.waitForURL(origin + '/resetPassword');
        const reset = page.locator('#resetPasswordForm');
        await reset.locator('.form-readiness').waitFor({state: 'hidden'});
        await markSimulation(page, language, passkey);
        assert.equal(await reset.locator('[name="username"]').inputValue(), username);
        await pause(2200);
        await reset.locator('#new_password').fill(method.password);
        await reset.locator('#confirm_password').fill(method.password);
        await pause(850);
        const completed = page.waitForResponse(origin + '/api/password/reset');
        await reset.locator('button[type="submit"]').click();
        const result = await (await completed).json();
        assert.equal(result.success, true, 'The reset did not succeed for ' + method.id);
        assert.equal(result.data.authorization_consumed, true);
        await reset.locator('.form-result').waitFor({state: 'visible'});
        await pause(3300);
        return page.video();
    });
    console.log(language + ' ' + method.id + ': verification and password reset succeeded');
    return video ? video.path() : null;
}

async function mergeRecording(folder, recordings) {
    const list = join(folder, 'recordings.txt');
    const paths = recordings.map(path => "file '" + path.replaceAll("'", "'\\''") + "'\n");
    await writeFile(list, paths.join(''));
    const video = spawnSync(ffmpeg, [
        '-hide_banner', '-loglevel', 'error', '-nostdin', '-f', 'concat', '-safe', '0', '-i', list,
        '-an', '-c:v', 'libx264', '-preset', 'medium', '-crf', '20', '-pix_fmt', 'yuv420p', '-movflags',
        '+faststart', join(folder, 'recovery-factors-demo.mp4'),
    ], {stdio: 'inherit'});
    if (video.error) throw video.error;
    assert.equal(video.status, 0, 'Could not encode the recovery video');
}

// Set SSPP_TEST_PYTHON, SSPP_PLAYWRIGHT_MODULE, SSPP_CHROMIUM_BIN and SSPP_FFMPEG for the local tools.
// Use --stills-only to produce just the screenshots.
const workspace = await mkdtemp(join(tmpdir(), 'sspp-recovery-factors-'));
let browser;
try {
    browser = await chromium.launch({
        executablePath: process.env.SSPP_CHROMIUM_BIN || undefined,
        env: {...process.env, DBUS_SESSION_BUS_ADDRESS: 'disabled:', DBUS_SYSTEM_BUS_ADDRESS: 'disabled:'},
        args: ['--disable-background-networking', '--disable-component-update', '--disable-sync',
            '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost'],
    });
    for (const language of ['zh-hans', 'en']) {
        const folder = join(workspace, language);
        await mkdir(folder);
        await withFixture(async fixture => {
            const credential = await enrollPasskey(browser, fixture, language);
            const recordings = [];
            for (const method of methods) {
                recordings.push(await captureMethod(browser, fixture, language, method, credential, folder));
            }
            if (record) await mergeRecording(folder, recordings);
        });
    }
    for (const [language, relative] of [['zh-hans', 'docs/screenshot'], ['en', 'docs/en/screenshot']]) {
        const output = join(repository, relative);
        await mkdir(output, {recursive: true});
        const files = methods.map(method => 'recovery-' + method.id + '.png');
        if (record) files.push('recovery-factors-demo.mp4');
        for (const name of files) await copyFile(join(workspace, language, name), join(output, name));
    }
} finally {
    try {
        await browser?.close();
    } finally {
        await rm(workspace, {recursive: true, force: true});
    }
}
