import assert from 'node:assert/strict';
import {spawn, spawnSync} from 'node:child_process';
import {once} from 'node:events';
import {copyFile, mkdir, mkdtemp, rm} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {basename, join, resolve} from 'node:path';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';

const require = createRequire(new URL('../../frontend/package.json', import.meta.url));
const {chromium} = require(process.env.SSPP_PLAYWRIGHT_MODULE || 'playwright');
const repo = fileURLToPath(new URL('../../', import.meta.url));
const ffmpeg = process.env.SSPP_FFMPEG || 'ffmpeg';
const viewport = {width: 1120, height: 800};
const agent = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36';
const providers = [
    {id: 'wework', ua: 'wxwork/5.0.1', authorize: 'https://open.weixin.qq.com/connect/oauth2/authorize',
        prefix: 'employee-preview-', form: '#resetPasswordForm', operation: '/resetPassword', api: '/api/password/reset',
        identity: 'upn', label: {en: 'WeCom', 'zh-hans': '企业微信'},
        heading: {en: 'Reset a password after signing in', 'zh-hans': '登录后重置密码'}},
    {id: 'feishu', ua: 'Feishu/7.36.6', authorize: 'https://accounts.feishu.cn/open-apis/authen/v1/authorize',
        prefix: 'feishu-preview-', form: '#unlockAccountForm', operation: '/unlockAccount', api: '/api/account/unlock',
        identity: 'feishuUpn', label: {en: 'Feishu', 'zh-hans': '飞书'},
        heading: {en: 'Unlock an account after signing in', 'zh-hans': '登录后解锁账号'}},
];

function intro(origin, provider, language) {
    const chinese = language === 'zh-hans';
    const scenario = chinese ? '办公平台模拟演示' : 'Simulated workplace demo';
    const note = chinese ? '使用虚构账号演示员工自助服务。' : 'This demo uses a fictional employee account.';
    const start = chinese ? '开始模拟登录' : 'Start simulated sign-in';
    const url = `${origin}/auth?provider=${provider.id}&amp;next=serviceCenter`;
    return `<!doctype html>
<html lang="${language}"><meta charset="utf-8">
<style>
body { margin: 0; min-height: 100vh; display: grid; place-items: center;
       background: #eff3f8; color: #142542; font: 22px system-ui, 'Noto Sans CJK SC', sans-serif; }
main { width: 740px; box-sizing: border-box; padding: 58px 64px; border-radius: 20px; background: #fff;
       box-shadow: 0 14px 50px #14254215; border-top: 8px solid #2c5dec; }
h1 { margin: 14px 0 0; font-size: 64px; letter-spacing: -.025em; }
h2 { margin: 10px 0 16px; font-size: 32px; font-weight: 560; }
p { margin: 0 0 32px; color: #465876; }
strong { color: #294bb4; font-size: 19px; }
a { display: inline-block; padding: 12px 22px; border-radius: 8px; color: #fff; background: #2457df; text-decoration: none; }
a:hover { background: #1743bf; }
</style>
<main><strong>${scenario}</strong><h1>${provider.label[language]}</h1><h2>${provider.heading[language]}</h2>
<p>${note}</p><a href="${url}">${start}</a></main></html>`;
}

async function withFixture(run) {
    const child = spawn(process.env.SSPP_TEST_PYTHON || 'python3',
        ['-Bu', '-m', 'tests.lab.employee_preview', '--workplace-demo'], {cwd: repo, stdio: ['ignore', 'pipe', 'inherit']});
    const lines = createInterface({input: child.stdout});
    const closed = new Promise(resolve => child.once('close', resolve));
    try {
        const [line] = await Promise.race([
            once(lines, 'line', {signal: AbortSignal.timeout(20_000)}),
            once(child, 'error').then(([error]) => { throw error; }),
            closed.then(() => { throw new Error('Workplace fixture exited before startup'); }),
        ]);
        const fixture = JSON.parse(line);
        assert.match(fixture.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
        for (const provider of providers) assert.match(fixture[provider.identity], /@example\.invalid$/);
        return await run(fixture);
    } finally {
        child.kill('SIGTERM');
        await closed;
        lines.close();
    }
}

async function record(browser, fixture, provider, language, folder) {
    const {origin} = fixture;
    const context = await browser.newContext({viewport, deviceScaleFactor: 1,
        locale: language === 'zh-hans' ? 'zh-CN' : 'en-US', userAgent: `${agent} ${provider.ua}`,
        recordVideo: {dir: folder, size: viewport}});
    const errors = [];
    let oauthCalls = 0;
    const page = await context.newPage();
    const video = page.video();
    page.setDefaultTimeout(8000);
    page.on('pageerror', error => errors.push(error.message));
    page.on('response', response => {
        const {pathname} = new URL(response.url());
        if (response.status() >= 500 || (pathname.startsWith('/static/') && response.status() >= 400)) {
            errors.push(`${response.status()} ${pathname}`);
        }
    });
    try {
        await context.route('**/*', async route => {
            const url = new URL(route.request().url());
            if (url.origin === origin) return route.continue();
            if (url.origin + url.pathname !== provider.authorize) return route.abort('blockedbyclient');
            const callback = new URL(url.searchParams.get('redirect_uri'));
            assert.equal(callback.origin, origin);
            assert.equal(callback.searchParams.get('entry'), `default.${provider.id}`);
            const state = url.searchParams.get('state');
            assert.ok(state);
            callback.searchParams.set('state', state);
            callback.searchParams.set('code', `${provider.prefix}${++oauthCalls}`);
            return route.fulfill({status: 302, headers: {location: callback.href}});
        });
        const pause = time => page.waitForTimeout(time);
        await page.setContent(intro(origin, provider, language));
        await page.evaluate(() => document.fonts.ready);
        await pause(2600);
        await page.getByRole('link').hover();
        await pause(600);
        await page.getByRole('link').click();
        await page.waitForURL(url => url.origin === origin && url.pathname === '/serviceCenter');
        await page.locator('#my-account-heading').waitFor();
        assert.equal(await page.locator('html').getAttribute('lang'), language);
        assert.equal(await page.locator('.dashboard-account-name').innerText(), fixture[provider.identity]);
        assert.ok(oauthCalls > 0, 'Expected the simulated OAuth callback');
        if (provider.id === 'feishu') {
            await page.locator('.lock-state').filter({hasText: language === 'zh-hans' ? /^已锁定$/ : /^Locked$/}).waitFor();
        }
        await pause(2400);
        const action = page.locator(`.dashboard-primary a[href="${provider.operation}"]`);
        await action.hover();
        await pause(600);
        await action.click();
        const form = page.locator(provider.form);
        await form.locator('button[type="submit"]:enabled').waitFor();
        await pause(1600);
        if (provider.id === 'wework') {
            for (const field of ['#new_password', '#confirm_password']) {
                const input = form.locator(field);
                assert.equal(await input.getAttribute('type'), 'password');
                await input.click();
                await input.pressSequentially('Preview!Reset72', {delay: 65});
                await pause(480);
            }
        }
        const response = page.waitForResponse(response => response.url() === origin + provider.api &&
            response.request().method() === 'POST');
        await form.locator('button[type="submit"]').click();
        const result = await (await response).json();
        assert.equal(result.success, true);
        assert.equal(result.data.authorization_consumed, true);
        assert.equal(result.data.unlock_status, provider.id === 'feishu' ? 'unlocked' : 'not_locked');
        await form.locator('.form-result.result-success').waitFor();
        await pause(3700);
        assert.deepEqual(errors, []);
        console.log(`${provider.label[language]} (${language}) completed ${provider.operation.slice(1)}`);
    } finally {
        await context.close();
    }
    return video.path();
}

function encode(args) {
    const result = spawnSync(ffmpeg, ['-hide_banner', '-loglevel', 'error', '-nostdin', ...args], {stdio: 'inherit'});
    if (result.error) throw result.error;
    assert.equal(result.status, 0, 'FFmpeg could not encode the workplace demo');
}

// Run with the same Playwright, Chromium, Python and FFmpeg environment variables as capture_demo.mjs.
// With no arguments both languages are written to their documentation directories.
const [, , language, destination] = process.argv;
const languages = language ? [language] : ['en', 'zh-hans'];
assert.ok(languages.every(code => ['en', 'zh-hans'].includes(code)), 'Use [en|zh-hans] [output directory]');
const workspace = await mkdtemp(join(tmpdir(), 'sspp-workplace-capture-'));
let browser;
try {
    browser = await chromium.launch(process.env.SSPP_CHROMIUM_BIN ? {executablePath: process.env.SSPP_CHROMIUM_BIN} : {});
    for (const code of languages) {
        const folder = join(workspace, code);
        await mkdir(folder);
        console.log(`Recording simulated WeCom reset and Feishu unlock (${code})`);
        const [wework, feishu] = await withFixture(async fixture => {
            const reset = await record(browser, fixture, providers[0], code, folder);
            const unlock = await record(browser, fixture, providers[1], code, folder);
            return [reset, unlock];
        });
        const video = join(folder, 'workplace-demo.mp4');
        // Preserve enough time to read the title at the start of the second browser recording.
        const joinClips = '[1:v]tpad=start_mode=clone:start_duration=2[second];[0:v][second]concat=n=2:v=1:a=0[out]';
        encode(['-i', wework, '-i', feishu, '-filter_complex', joinClips,
            '-map', '[out]', '-an', '-c:v', 'libx264', '-preset', 'medium', '-crf', '20', '-pix_fmt', 'yuv420p',
            '-movflags', '+faststart', video]);
        const poster = join(folder, 'workplace-demo-poster.png');
        encode(['-ss', '1.5', '-i', video, '-frames:v', '1', poster]);
        const output = resolve(destination || join(repo, code === 'zh-hans' ? 'docs/screenshot' : 'docs/en/screenshot'));
        await mkdir(output, {recursive: true});
        for (const file of [video, poster]) await copyFile(file, join(output, basename(file)));
        console.log(`Saved ${code} workplace video and poster to ${output}`);
    }
} finally {
    try {
        if (browser) await browser.close();
    } finally {
        await rm(workspace, {recursive: true, force: true});
    }
}
