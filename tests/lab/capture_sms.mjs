import assert from 'node:assert/strict';
import {spawn, spawnSync} from 'node:child_process';
import {once} from 'node:events';
import {copyFile, mkdir, mkdtemp, rm} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {join, resolve} from 'node:path';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';

const require = createRequire(new URL('../../frontend/package.json', import.meta.url));
const {chromium} = require(process.env.SSPP_PLAYWRIGHT_MODULE || 'playwright');
const repository = fileURLToPath(new URL('../../', import.meta.url));
const ffmpeg = process.env.SSPP_FFMPEG || 'ffmpeg';
const viewport = {width: 1120, height: 800};
const files = ['sms-request.png', 'sms-code.png', 'sms-success.png', 'sms-recovery-demo.mp4'];
const languages = process.argv[2] ? [process.argv[2]] : ['zh-hans', 'en'];
const newPassword = 'Demo!SMSReset41';
assert.ok(languages.every(language => ['en', 'zh-hans'].includes(language)),
    'Use capture_sms.mjs [en|zh-hans] [output directory]');

async function withDemo(run) {
    const fixture = spawn(process.env.SSPP_TEST_PYTHON || 'python3',
        ['-Bu', '-m', 'tests.lab.demo', '--port', '0', '--test-sms'],
        {cwd: repository, stdio: ['ignore', 'pipe', 'inherit']});
    const closed = once(fixture, 'close');
    const lines = createInterface({input: fixture.stdout});
    const messages = lines[Symbol.asyncIterator]();

    async function receive(event) {
        let timer;
        const deadline = new Promise((_, reject) => {
            timer = setTimeout(() => reject(new Error(`Demo did not send ${event}`)), 20_000);
        });
        try {
            while (true) {
                const {done, value} = await Promise.race([messages.next(), deadline, closed.then(() => ({done: true}))]);
                if (done) throw new Error(`Demo exited before sending ${event}`);
                const message = JSON.parse(value);
                if (message.event === event) return message;
            }
        } finally {
            clearTimeout(timer);
        }
    }

    try {
        const demo = await receive('ready');
        assert.match(demo.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
        return await run(demo, receive);
    } finally {
        fixture.kill('SIGTERM');
        await closed.catch(() => {});
        lines.close();
    }
}

async function showSimulatedDelivery(page, language, code) {
    const labels = language === 'en'
        ? {title: 'Simulated text message', local: 'Local demo', caption: 'Verification code'}
        : {title: '模拟手机短信', local: '本机演示', caption: '验证码'};
    await page.evaluate(({title, local, caption, code}) => {
        const notice = document.createElement('aside');
        notice.setAttribute('role', 'status');
        Object.assign(notice.style, {
            position: 'fixed', insetBlockStart: '86px', insetInlineEnd: '28px', zIndex: '10',
            inlineSize: '260px', padding: '14px 16px', display: 'grid', gap: '12px',
            border: '1px solid #c4d7f2', borderRadius: '14px', background: '#fff', color: '#172b4d',
            boxShadow: '0 8px 30px #172b4d29', pointerEvents: 'none',
        });
        const header = document.createElement('div');
        Object.assign(header.style, {display: 'flex', alignItems: 'center', gap: '10px'});
        const icon = document.createElement('span');
        icon.setAttribute('aria-hidden', 'true');
        Object.assign(icon.style, {
            boxSizing: 'border-box', inlineSize: '16px', blockSize: '23px', flex: 'none',
            display: 'grid', placeItems: 'end center', paddingBlockEnd: '2px',
            border: '2px solid #2563eb', borderRadius: '4px', background: '#eff6ff',
        });
        const home = document.createElement('span');
        Object.assign(home.style, {inlineSize: '4px', blockSize: '2px', borderRadius: '2px', background: '#2563eb'});
        icon.append(home);
        const labels = document.createElement('div');
        const source = document.createElement('strong');
        source.textContent = title;
        const marker = document.createElement('small');
        Object.assign(marker.style, {display: 'block', color: '#4c6382'});
        marker.textContent = local;
        labels.append(source, marker);
        header.append(icon, labels);
        const detail = document.createElement('span');
        Object.assign(detail.style, {padding: '7px 10px', borderRadius: '8px', background: '#eff6ff'});
        detail.append(`${caption} `);
        const digits = document.createElement('code');
        digits.textContent = code;
        digits.style.fontSize = '1.15em';
        digits.style.fontWeight = '700';
        digits.style.letterSpacing = '.09em';
        detail.append(digits);
        notice.append(header, detail);
        document.body.append(notice);
    }, {...labels, code});
}

async function capture(browser, {origin, employee}, receive, folder, language) {
    const context = await browser.newContext({
        viewport, locale: language === 'en' ? 'en-US' : 'zh-CN', deviceScaleFactor: 1,
        serviceWorkers: 'block', recordVideo: {dir: folder, size: viewport},
    });
    let recording;
    try {
        await context.route('**/*', route => new URL(route.request().url()).origin === origin
            ? route.continue() : route.abort('blockedbyclient'));
        const page = await context.newPage();
        page.setDefaultTimeout(8_000);
        recording = page.video();
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        page.on('response', response => {
            const {pathname} = new URL(response.url());
            if (response.status() >= 500 || (pathname.startsWith('/static/') && response.status() >= 400)) {
                errors.push(`${response.status()} ${pathname}`);
            }
        });

        const pause = milliseconds => page.waitForTimeout(milliseconds);
        async function type(input, value) {
            await input.click();
            await input.pressSequentially(value, {delay: 65});
            await pause(350);
        }
        async function checkLayout() {
            await page.evaluate(() => document.fonts.ready);
            assert.equal(await page.locator('html').getAttribute('lang'), language);
            assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
        }
        async function still(filename) {
            await checkLayout();
            await page.screenshot({path: join(folder, filename), animations: 'disabled'});
        }

        const login = `${origin}/login?${new URLSearchParams({realm: employee.realm})}`;
        assert.equal((await page.goto(login)).status(), 200);
        await checkLayout();
        await pause(2200);
        await page.locator('.login-assistance a[href^="/forgotPassword"]:visible').click();
        const username = page.locator('#recovery-username');
        await type(username, employee.username);
        const sms = page.getByRole('radio', {name: /SMS|短信/});
        await sms.check();
        assert.equal(await sms.isChecked(), true);
        await still('sms-request.png');
        await pause(3200);

        const [delivery] = await Promise.all([
            receive('sms_recovery_code'),
            page.locator('form:has(#recovery-username) button[type="submit"]').click(),
        ]);
        const input = page.locator('#recovery-response');
        await input.waitFor();
        const {code, recipient} = delivery;
        assert.equal(recipient, '+12025550124');
        assert.match(code, /^\d{6}$/);
        await showSimulatedDelivery(page, language, code);
        await pause(2600);
        await type(input, code);
        await still('sms-code.png');
        await pause(2500);
        await page.locator('form:has(#recovery-response) button[type="submit"]').click();
        await page.waitForURL(`${origin}/resetPassword`);
        const form = page.locator('#resetPasswordForm');
        await form.locator('.form-readiness').waitFor({state: 'hidden'});
        await pause(1800);
        await type(form.locator('#new_password[type="password"]'), newPassword);
        await type(form.locator('#confirm_password[type="password"]'), newPassword);
        await pause(1100);
        const [response] = await Promise.all([
            page.waitForResponse(`${origin}/api/password/reset`),
            form.locator('button[type="submit"]').click(),
        ]);
        const result = await response.json();
        assert.equal(result.success, true);
        assert.equal(result.data.authorization_consumed, true);
        await form.locator('.form-result').waitFor({state: 'visible'});
        await still('sms-success.png');
        await pause(3900);

        await page.locator('.header-nav .header-action:visible').click();
        if (new URL(page.url()).pathname === '/serviceCenter') {
            await page.locator('.login-methods a[href^="/login"]:visible').first().click();
        }
        await type(page.locator('#directory-username'), employee.username);
        await type(page.locator('#directory-password[type="password"]'), newPassword);
        await page.locator('.login-page form button[type="submit"]').click();
        await page.waitForURL(`${origin}/serviceCenter`);
        await page.getByRole('heading', {name: employee.displayName, exact: true}).waitFor();
        await checkLayout();
        await pause(4200);
        assert.deepEqual(errors, []);
    } finally {
        await context.close();
    }
    return recording.path();
}

function encode(source, destination) {
    const encoded = spawnSync(ffmpeg, [
        '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', source, '-an',
        '-c:v', 'libx264', '-preset', 'medium', '-crf', '20', '-pix_fmt', 'yuv420p',
        '-movflags', '+faststart', destination,
    ], {stdio: 'inherit'});
    if (encoded.error) throw encoded.error;
    assert.equal(encoded.status, 0, 'FFmpeg could not encode the SMS demo');

    const decoded = spawnSync(ffmpeg, ['-hide_banner', '-nostdin', '-i', destination, '-f', 'null', '-'], {encoding: 'utf8'});
    if (decoded.error) throw decoded.error;
    assert.equal(decoded.status, 0, decoded.stderr);
    assert.match(decoded.stderr, /Video: h264[^\n]*yuv420p[^\n]*1120x800/);
    assert.doesNotMatch(decoded.stderr, /Audio:/);
    const duration = decoded.stderr.match(/Duration: (\d+):(\d+):(\d+\.\d+)/);
    assert.ok(duration, 'FFmpeg did not report the video duration');
    const [hours, minutes, seconds] = duration.slice(1).map(Number);
    const total = hours * 3600 + minutes * 60 + seconds;
    assert.ok(total > 0 && total < 60, `Unexpected recording duration: ${total} seconds`);
    return total;
}

const workspace = await mkdtemp(join(tmpdir(), 'sspp-sms-capture-'));
try {
    for (const language of languages) {
        const folder = join(workspace, language);
        await mkdir(folder);
        const recording = await withDemo(async (demo, receive) => {
            const browser = await chromium.launch(process.env.SSPP_CHROMIUM_BIN
                ? {executablePath: process.env.SSPP_CHROMIUM_BIN} : {});
            try {
                return await capture(browser, demo, receive, folder, language);
            } finally {
                await browser.close();
            }
        });
        const duration = encode(recording, join(folder, files[3]));
        const output = resolve(process.argv[3] || join(repository, language === 'en' ? 'docs/en/screenshot' : 'docs/screenshot'));
        await mkdir(output, {recursive: true});
        for (const filename of files) await copyFile(join(folder, filename), join(output, filename));
        console.log(`${language} SMS demo (${duration.toFixed(1)} s) and three stills: ${output}`);
    }
} finally {
    await rm(workspace, {recursive: true, force: true});
}
