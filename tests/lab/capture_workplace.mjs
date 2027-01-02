import assert from 'node:assert/strict';
import {spawn, spawnSync} from 'node:child_process';
import {once} from 'node:events';
import {copyFile, mkdir, mkdtemp, rm} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {basename, join, resolve} from 'node:path';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';
import {installShell, shellLabels, shellStyles, workbench} from './capture_workplace_shell.mjs';

const require = createRequire(new URL('../../frontend/package.json', import.meta.url));
const {chromium} = require(process.env.SSPP_PLAYWRIGHT_MODULE || 'playwright');
const repo = fileURLToPath(new URL('../../', import.meta.url));
const ffmpeg = process.env.SSPP_FFMPEG || 'ffmpeg';
const viewport = {width: 1280, height: 900};
const agent = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36';
const globalDemo = process.argv[2] === 'global';
const demoName = globalDemo ? 'global-workplace-demo' : 'workplace-demo';
const regional = [
    {id: 'wework', asset: 'wecom', ua: 'wxwork/5.0.1', authorize: 'https://open.weixin.qq.com/connect/oauth2/authorize',
        prefix: 'employee-preview-', form: '#resetPasswordForm', operation: '/resetPassword', api: '/api/password/reset',
        identity: 'upn', label: {en: 'WeCom', 'zh-hans': '企业微信'},
        heading: {en: 'Reset a password after signing in', 'zh-hans': '登录后重置密码'}},
    {id: 'feishu', asset: 'feishu', ua: 'Feishu/7.36.6', authorize: 'https://accounts.feishu.cn/open-apis/authen/v1/authorize',
        prefix: 'feishu-preview-', form: '#unlockAccountForm', operation: '/unlockAccount', api: '/api/account/unlock',
        identity: 'feishuUpn', label: {en: 'Feishu', 'zh-hans': '飞书'},
        heading: {en: 'Unlock an account after signing in', 'zh-hans': '登录后解锁账号'}},
];

const providers = globalDemo ? [
    {...regional[0], id: 'entra', asset: 'entra', ua: '', prefix: 'entra-preview-', label: {en: 'Microsoft Entra ID'},
        authorize: 'https://login.microsoftonline.com/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/oauth2/v2.0/authorize'},
    {...regional[1], id: 'slack', asset: 'slack', ua: '', prefix: 'slack-preview-', label: {en: 'Slack'},
        authorize: 'https://slack.com/openid/connect/authorize', identity: 'slackUpn'},
] : regional;

function demoHeader({origin, title, provider}) {
    if (location.origin !== origin || window !== window.top) return;
    document.addEventListener('DOMContentLoaded', () => {
        const teams = location.pathname === '/integrations/teams/';
        const bar = document.createElement('div');
        bar.className = 'capture-bar';
        bar.style.cssText = 'display:flex;align-items:center;justify-content:space-between;padding:0 34px;' +
            'font:600 17px system-ui;height:58px;color:white;background:' + (teams ? '#464b98' : '#142944');
        const badge = document.createElement('span');
        badge.textContent = 'SIMULATED SIGN-IN';
        badge.style.cssText = 'font-size:12px;letter-spacing:1.4px;color:#d5e4ff';
        const source = document.createElement('span');
        source.textContent = teams ? 'Microsoft Teams  /  Personal tab' : 'Browser  /  ' + provider;
        const action = document.createElement('span');
        action.textContent = title;
        if (innerWidth < 600) {
            bar.style.cssText += ';padding:0 12px;font-size:13px;height:42px';
            badge.style.fontSize = '10px';
            badge.textContent = 'SIMULATION';
            bar.append(source, badge);
        } else {
            bar.append(source, action, badge);
        }
        document.documentElement.prepend(bar);
    }, {once: true});
}

async function withFixture(run) {
    const child = spawn(process.env.SSPP_TEST_PYTHON || 'python3',
        ['-Bu', '-m', 'tests.lab.employee_preview', globalDemo ? '--global-demo' : '--workplace-demo'], {cwd: repo, stdio: ['ignore', 'pipe', 'inherit']});
    const lines = createInterface({input: child.stdout});
    const closed = new Promise(resolve => child.once('close', resolve));
    try {
        const [line] = await Promise.race([
            once(lines, 'line', {signal: AbortSignal.timeout(20_000)}),
            once(child, 'error').then(([error]) => { throw error; }),
            closed.then(() => { throw new Error('Workplace fixture exited before startup'); }),
        ]);
        const fixture = JSON.parse(line);
        assert.match(fixture.origin, /^https?:\/\/127\.0\.0\.1:\d+$/);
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
    const context = await browser.newContext({viewport, deviceScaleFactor: 1, ignoreHTTPSErrors: globalDemo,
        locale: language === 'zh-hans' ? 'zh-CN' : 'en-US', userAgent: `${agent} ${provider.ua}`,
        recordVideo: {dir: folder, size: viewport}});
    const errors = [];
    let oauthCalls = 0;
    if (globalDemo) {
        await context.addInitScript(demoHeader, {origin, title: provider.heading.en, provider: provider.label.en});
    } else {
        await context.addInitScript(installShell, {origin, labels: shellLabels(provider, language), styles: shellStyles});
    }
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
            if (url.href === `${origin}/__capture/workbench`) {
                return route.fulfill({contentType: 'text/html; charset=utf-8', body: workbench(provider, language)});
            }
            if (url.origin === origin && url.pathname === '/auth' && url.searchParams.get('provider') === provider.id) {
                // Give the real sign-in page time to paint before its automatic redirect.
                const response = await route.fetch();
                const source = await response.text();
                const redirect = 'redirect(config.authorization_url);';
                assert.ok(source.includes(redirect), 'Expected the application OAuth redirect');
                const body = source.replace(redirect, `window.setTimeout(() => ${redirect.slice(0, -1)}, 2700);`);
                return route.fulfill({response, body});
            }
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
        const capture = async step => {
            await page.locator('.capture-bar').waitFor();
            await page.evaluate(() => document.fonts.ready);
            assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
            await page.screenshot({path: join(folder, `${provider.asset}-${step}.png`)});
        };
        const reset = provider.operation === '/resetPassword';
        const start = reset ? '/integrations/teams/' : '/login';
        await page.goto(origin + (globalDemo ? start : '/__capture/workbench'));
        await capture('workbench');
        await pause(3100);
        const app = globalDemo ? page.locator(reset ? '#teams-browser-link' : 'a[href*="provider=slack"]')
            : page.getByRole('link', {name: /PasswordSelfService/});
        // Keep the browser handoff in the recorded tab. Real Teams opens a separate browser.
        if (globalDemo && reset) await app.evaluate(link => link.removeAttribute('target'));
        await app.hover();
        if (reset && !globalDemo) {
            await page.screenshot({path: join(folder, demoName + '-poster.png')});
        }
        await pause(600);
        await app.click({noWaitAfter: true});
        await page.getByRole('heading', {name: language === 'zh-hans' ? '正在验证身份' : 'Verifying your identity'}).waitFor();
        const notice = page.locator('#auth-notice');
        await notice.waitFor();
        assert.equal(await notice.innerText(), language === 'zh-hans' ? '正在打开登录页面…' : 'Opening the sign-in page…');
        await capture('redirect');
        await page.waitForURL(url => url.origin === origin && url.pathname === '/serviceCenter');
        await page.locator('#my-account-heading').waitFor();
        assert.equal(await page.locator('html').getAttribute('lang'), language);
        assert.equal(await page.locator('.dashboard-account-name').innerText(), fixture[provider.identity]);
        assert.ok(oauthCalls > 0, 'Expected the simulated OAuth callback');
        if (!reset) {
            await page.locator('.lock-state').filter({hasText: language === 'zh-hans' ? /^已锁定$/ : /^Locked$/}).waitFor();
        }
        await page.getByText(language === 'zh-hans' ? `已通过${provider.label[language]}登录` : `Signed in with ${provider.label[language]}`, {exact: true}).waitFor();
        await capture('center');
        if (globalDemo) {
            if (reset) await copyFile(join(folder, 'entra-center.png'), join(folder, demoName + '-poster.png'));
            const mobile = await context.newPage();
            await mobile.setViewportSize({width: 390, height: 844});
            await mobile.goto(origin + '/serviceCenter');
            await mobile.locator('#my-account-heading').waitFor();
            await mobile.evaluate(() => document.fonts.ready);
            assert.ok(await mobile.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
            await mobile.screenshot({path: join(folder, provider.asset + '-mobile.png')});
            await mobile.close();
        }
        await pause(2400);
        const action = page.locator(`.dashboard-primary a[href="${provider.operation}"]`);
        await action.hover();
        await pause(600);
        await action.click();
        const form = page.locator(provider.form);
        await form.locator('button[type="submit"]:enabled').waitFor();
        await pause(1600);
        if (reset) {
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
        assert.equal(result.data.unlock_status, !reset ? 'unlocked' : 'not_locked');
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
const languages = globalDemo ? ['en'] : language ? [language] : ['en', 'zh-hans'];
assert.ok(languages.every(code => ['en', 'zh-hans'].includes(code)), 'Use [en|zh-hans|global] [output directory]');
const workspace = await mkdtemp(join(tmpdir(), 'sspp-workplace-capture-'));
let browser;
try {
    browser = await chromium.launch(process.env.SSPP_CHROMIUM_BIN ? {executablePath: process.env.SSPP_CHROMIUM_BIN} : {});
    for (const code of languages) {
        const folder = join(workspace, code);
        await mkdir(folder);
        console.log(`Recording simulated ${providers[0].label.en} reset and ${providers[1].label.en} unlock (${code})`);
        const [resetClip, unlockClip] = await withFixture(async fixture => {
            const reset = await record(browser, fixture, providers[0], code, folder);
            const unlock = await record(browser, fixture, providers[1], code, folder);
            return [reset, unlock];
        });
        const video = join(folder, demoName + '.mp4');
        // Use the captured workbench as the transition frame instead of padding a potentially blank video frame.
        const joinClips = '[1:v]format=yuv420p,setsar=1[workbench];[0:v][workbench][2:v]concat=n=3:v=1:a=0[out]';
        encode(['-i', resetClip, '-loop', '1', '-framerate', '25', '-t', '1.6', '-i', join(folder, providers[1].asset + '-workbench.png'),
            '-i', unlockClip, '-filter_complex', joinClips,
            '-map', '[out]', '-an', '-c:v', 'libx264', '-preset', 'medium', '-crf', '20', '-pix_fmt', 'yuv420p',
            '-movflags', '+faststart', video]);
        const poster = join(folder, demoName + '-poster.png');
        const output = resolve(destination || join(repo, code === 'zh-hans' ? 'docs/screenshot' : 'docs/en/screenshot'));
        await mkdir(output, {recursive: true});
        const steps = ['workbench', 'redirect', 'center'];
        if (globalDemo) steps.push('mobile');
        const stills = providers.flatMap(({asset}) => steps.map(step => `${asset}-${step}.png`));
        for (const file of [basename(video), basename(poster), ...stills]) await copyFile(join(folder, file), join(output, file));
        console.log(`Saved ${code} workplace video, poster and ${stills.length} screenshots to ${output}`);
    }
} finally {
    try {
        if (browser) await browser.close();
    } finally {
        await rm(workspace, {recursive: true, force: true});
    }
}
