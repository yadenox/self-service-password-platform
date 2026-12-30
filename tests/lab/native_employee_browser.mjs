import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.SSPP_PLAYWRIGHT_MODULE || 'playwright');
const repository = fileURLToPath(new URL('../../', import.meta.url));
const origin = 'http://127.0.0.1';
const renderFixtures = [
    'import json',
    'import django',
    'django.setup()',
    'from apps.password_manager.navigation import employee_links, employee_navigation',
    'from django.conf import settings',
    'from django.template.loader import render_to_string',
    'from django.test import RequestFactory',
    'from django.urls import resolve',
    'from utils.config import get_config',
    'settings.CONTROL_ENABLED = True',
    'factory = RequestFactory()',
    'links = employee_links(get_config(), {"realm": "default", "provider": "wework", "username": "fixture-user"})',
    'context = {"username": "fixture-user", "code": "offline-grant", "directory_realm": "default",',
    '           "directory_label": "Default", "global_title": "Offline password fixture",',
    '           "employee_provider": "企业微信", "employee_change_username": "fixture-user",',
    '           "employee_links": links, "authenticated": True,',
    '           "employee_display": {"account": "fixture-user", "is_office": True, "show_switch_account": False,',
    '                                "show_logout": True, "show_display_name": True, "show_login_method": True},',
    '           "can_operate": {"query": True, "reset": True, "unlock": True}}',
    'reset = dict(context, employee_operation="reset", approval_required=True,',
    '             enable_sms_verification=True, needs_email_factor=True, needs_totp_factor=True)',
    'def render_fixture(path, template, context):',
    '    request = factory.get(path)',
    '    request.resolver_match = resolve(path)',
    '    navigation = employee_navigation(request, context.get("employee_links", {}))',
    '    return render_to_string(template, dict(context, employee_navigation=navigation), request=request)',
    'print(json.dumps({',
    '    "/": render_fixture("/", "home.html", context),',
    '    "/changePassword": render_fixture("/changePassword", "index.html", context),',
    '    "/resetPassword": render_fixture("/resetPassword", "reset_password.html", reset),',
    '    "/unlockAccount": render_fixture("/unlockAccount", "unlock.html", context),',
    '    "/serviceCenter": render_fixture("/serviceCenter", "service_center.html", context),',
    '    "/serviceCenter?menu=web": render_fixture("/serviceCenter", "service_center.html", dict(',
    '        context, employee_account_menu={"console_available": True, "switch_groups": [',
    '            {"label": "员工组织", "channels": [{"label": "账号密码", "url": "/login?realm=default"},',
    '                                           {"label": "企业微信", "url": "/auth?provider=wework"}]}]})),',
    '    "/security": render_fixture("/security", "security.html", dict(context, totp_enabled=True)),',
    '    "/help": render_fixture("/help", "help.html", context),',
    '    "/login": render_fixture("/login", "login.html", {"selected_realm": "default", "next": "serviceCenter", "primary":{"mode":"directory","label":"企业账号登录"},',
    '        "brand_css": "--brand-primary:#14532d;--brand-accent-ink:#14532d",',
    '        "login_assistance": [{"name": "default", "label": "Fixture", "reset": True, "unlock": True}],',
    '        "alternatives": [{"label": "企业微信", "mode": "redirect", "url": "/auth?provider=wework"}]}),',
    '    "/recover": render_fixture("/recover", "recovery.html", dict(context, groups=["Email"], realm="default", recover_url="/recover")),',
    '    "/verify": render_fixture("/verify", "recovery.html", dict(context, step="offline-step", method="email")),',
    '}))',
].join('\n');

const fixtures = JSON.parse(execFileSync(process.env.SSPP_TEST_PYTHON || 'python3', ['-B', '-c', renderFixtures], {
    cwd: repository,
    encoding: 'utf-8',
    env: {...process.env, DJANGO_SETTINGS_MODULE: 'tests.settings'},
}));

const assets = new Map(['app.js', 'service-center.js', 'ui-components.js', 'loading.js'].map(name => [
    '/static/js/' + name, readFileSync(new URL('../../static/js/' + name, import.meta.url), 'utf-8'),
]));
for (const name of ['theme.css', 'style.css', 'employee-navigation.css', 'employee-center.css', 'totp.css', 'ui-components.css']) {
    assets.set('/static/css/' + name, readFileSync(new URL('../../static/css/' + name, import.meta.url), 'utf-8'));
}
for (const name of ['employee-mark.svg', 'employee-icons.svg']) {
    assets.set('/static/img/' + name, readFileSync(new URL('../../static/img/' + name, import.meta.url), 'utf-8'));
}
const requests = [];
const errors = [];
const scenarios = {approval: '', totpEnrolled: false, expired: false, wrongTotp: true};
const nearExpiry = new Date(Date.now() + 60 * 60 * 1000 * 60).toISOString();
const healthy = {locked: false, disabled: false, account_expired: false, password_expired: false};
const qrFixture = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
const beforeWrite = () => requests.filter(item => item.path === '/api/password/reset');
const beforeUnlock = () => requests.filter(item => item.path === '/api/account/unlock');
const success = data => ({success: true, data});
const browser = await chromium.launch(process.env.SSPP_CHROMIUM_BIN ?
    {executablePath: process.env.SSPP_CHROMIUM_BIN} : {});

function expectCSRF(entry) {
    assert.ok(entry.fields.get('csrfmiddlewaretoken'));
}

function expectGrant(entry) {
    expectCSRF(entry);
    assert.equal(entry.fields.get('username'), 'fixture-user');
    assert.equal(entry.fields.get('code'), 'offline-grant');
}

async function expectText(page, selector, text) {
    await page.waitForFunction(
        ({selector, text}) => document.querySelector(selector)?.textContent.includes(text),
        {selector, text},
    );
}

try {
    const page = await browser.newPage();
    page.setDefaultTimeout(8000);
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
        const incoming = route.request();
        const url = new URL(incoming.url());
        assert.equal(url.origin, origin);
        const path = url.pathname;
        const method = incoming.method();
        const fixture = fixtures[path + url.search] || fixtures[path];
        if (method === 'GET' && fixture) {
            return route.fulfill({contentType: 'text/html; charset=utf-8', body: fixture});
        }
        if (assets.has(path)) {
            const contentType = path.endsWith('.css') ? 'text/css' :
                path.endsWith('.svg') ? 'image/svg+xml' : 'application/javascript';
            return route.fulfill({contentType, body: assets.get(path)});
        }
        if (path.startsWith('/static/') || path === '/favicon.ico') return route.fulfill({status: 204});

        const fields = method === 'GET' ? url.searchParams : new URLSearchParams(incoming.postData() || '');
        requests.push({path, method, fields});
        let data = {};
        switch (path) {
            case '/login':
            case '/verify':
            case '/console/employee/':
                assert.equal(incoming.resourceType(), 'document');
                return route.fulfill({body: 'Native submission'});
            case '/recover':
                assert.equal(incoming.resourceType(), 'document');
                return route.fulfill({contentType: 'text/html; charset=utf-8', body: fixtures['/verify']});
            case '/api/config/password-rules':
                data = {length_hint: '密码长度需在 8-128 个字符之间', requirements: ['包含数字']};
                break;
            case '/api/account/status':
                if (scenarios.accountStatus === 'proxy-403') {
                    return route.fulfill({status: 403, contentType: 'text/html', body: '<h1>Forbidden</h1>'});
                }
                if (scenarios.accountStatus === 'identity-changed' || scenarios.expired) {
                    const errorCode = scenarios.expired ? 'AUTH_EXPIRED' : 'DIRECTORY_IDENTITY_CHANGED';
                    return route.fulfill({status: 403, json: {success: false, error_code: errorCode}});
                }
                data = scenarios.accountData || {
                    ...healthy,
                    locked: true,
                    password_expiry_known: true,
                    password_expires_at: nearExpiry,
                    directory_read_only: true,
                    display_name: '合成员工 <样例>',
                    account_display: 'fixture-user@example.invalid',
                };
                break;
            case '/api/approvals':
                if (method === 'POST') scenarios.approval = 'pending';
                data.approval = scenarios.approval ?
                    {id: 'offline-approval', status: scenarios.approval, expires_at: '2099-01-01T00:00:00Z'} : null;
                break;
            case '/api/password/change':
                break;
            case '/api/password/reset':
                data = {authorization_consumed: true, unlock_status: 'recovery_required'};
                break;
            case '/api/account/unlock':
                return route.fulfill({status: 503, body: '<h1>Offline response</h1>'});
            case '/api/sms/send':
                data = {mobile: '138****8000', code_type: 'numeric', code_length: 6, wait_seconds: 3};
                break;
            case '/api/factors/email/send':
                data = {email: 'e***@example.invalid', wait_seconds: 3};
                break;
            case '/api/sms/verify':
            case '/api/factors/email/verify':
                break;
            case '/api/factors/totp/verify':
                if (scenarios.wrongTotp) {
                    scenarios.wrongTotp = false;
                    return route.fulfill({json: {success: false, error_code: 'TOTP_CODE_INVALID', message: '动态口令无效'}});
                }
                break;
            case '/api/factors/totp/status':
                if (scenarios.expired) return route.fulfill({status: 403, json: {success: false, error_code: 'AUTH_EXPIRED'}});
                data = {
                    enabled: true,
                    enrolled: scenarios.totpEnrolled,
                    enrollment_pending: scenarios.enrollmentDeadline > Date.now(),
                    enrollment_remaining_seconds: Math.max(0, Math.ceil(((scenarios.enrollmentDeadline || 0) - Date.now()) / 1000)),
                    recovery_code_available: scenarios.recoveryAvailable === true,
                };
                break;
            case '/api/factors/totp/start': {
                const seconds = scenarios.shortEnrollment ? 1 : 300;
                scenarios.enrollmentDeadline = Date.now() + seconds * 1000;
                data = {
                    secret: 'OFFLINEKEY',
                    provisioning_uri: 'otpauth://totp/Offline?secret=OFFLINEKEY',
                    expire_seconds: seconds,
                    qr_data_url: scenarios.invalidQR ? 'https://images.example.invalid/remote.png' : qrFixture,
                };
                break;
            }
            case '/api/factors/totp/confirm':
                scenarios.totpEnrolled = true;
                scenarios.enrollmentDeadline = 0;
                break;
            case '/api/factors/totp/revoke':
                scenarios.totpEnrolled = false;
                break;
            default:
                throw new Error('Unexpected fixture request: ' + path);
        }
        return route.fulfill({json: success(data)});
    });

    await page.goto(origin + '/');
    assert.equal(await page.locator('.home-hero, .hero-art').count(), 0);
    assert.equal(await page.locator('.home-actions').getAttribute('class'), 'home-actions employee-list');
    assert.equal(await page.locator('.home-actions a').first().getAttribute('href'), '/resetPassword');
    assert.equal(await page.locator('.home-actions a[href="/recover?operation=unlock"]').count(), 0);
    await page.locator('.home-actions a[href="/changePassword"]').click();
    await expectText(page, '#password-rules-tip', '并包含数字');
    const change = page.locator('#changePasswordForm');
    assert.equal(await change.locator('[name=username]').inputValue(), 'fixture-user');
    assert.equal(await page.locator('.employee-nav a[href="/unlockAccount"]').count(), 1);
    await change.locator('[name=username]').fill('fixture-user');
    await change.locator('[name=old_password]').fill(' original value ');
    const original = '  Change+value = &  ';
    await change.locator('[name=new_password]').fill(original);
    await change.locator('[name=confirm_password]').fill('different');
    await change.locator('[type=submit]').click();
    assert.equal(requests.filter(entry => entry.path === '/api/password/change').length, 0);
    await change.locator('[name=confirm_password]').fill(original);
    await change.locator('[type=submit]').click();
    await expectText(page, '#changePasswordForm .form-result', '操作成功');
    const changeRequest = requests.find(entry => entry.path === '/api/password/change');
    expectCSRF(changeRequest);
    assert.equal(changeRequest.fields.get('old_password'), ' original value ');
    assert.equal(changeRequest.fields.get('new_password'), original);

    await page.goto(origin + '/serviceCenter');
    await expectText(page, '.employee-method', '已通过企业微信登录');
    await expectText(page, '.lock-state', '已锁定');
    await expectText(page, '#my-account-heading', '合成员工 <样例>');
    assert.equal(await page.locator('#my-account-heading *').count(), 0);
    await expectText(page, '.dashboard-account-name', 'fixture-user@example.invalid');
    await expectText(page, '.expiry-caption', '即将到期 · 剩余 3 天');
    assert.match(await page.locator('.expiry-state').innerText(), /年.*月.*日/u);
    assert.equal(await page.locator('.employee-task-suggested').getAttribute('data-employee-task'), 'unlock');
    assert.equal(await page.locator('.dashboard-primary.employee-list a.employee-row').count(), 3);
    assert.equal(await page.locator('.employee-profile').evaluate(element => getComputedStyle(element).backgroundImage), 'none');
    assert.deepEqual(await page.locator('.dashboard-primary a').evaluateAll(links =>
        links.map(link => link.getAttribute('href'))), ['/changePassword', '/resetPassword', '/unlockAccount']);
    await page.setViewportSize({width: 360, height: 780});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 360);

    for (const state of [
        {
            data: {locked: false, password_expiry_known: false},
            health: '暂不可用',
            expiry: '暂不可用',
        },
        {
            data: {...healthy, password_expiry_known: true, password_expires_at: nearExpiry},
            health: '正常',
            expiry: '即将到期',
            task: 'change',
        },
        {
            data: {...healthy, password_expired: true},
            health: '密码已过期',
            expiry: '已过期',
            task: 'reset',
        },
        {
            data: {...healthy, disabled: true, account_expired: true},
            health: '已禁用 · 账号已过期',
            expiry: '暂不可用',
            needsSupport: true,
        },
    ]) {
        scenarios.accountData = state.data;
        await page.reload();
        await expectText(page, '.lock-state', state.health);
        await expectText(page, state.task === 'change' ? '.expiry-caption' : '.expiry-state', state.expiry);
        assert.equal(await page.locator('.employee-health-notice').isVisible(), state.needsSupport === true);
        assert.equal(await page.locator('.employee-task-suggested').count(), state.task ? 1 : 0);
        if (state.task) assert.equal(await page.locator('.employee-task-suggested').getAttribute('data-employee-task'), state.task);
    }
    delete scenarios.accountData;
    await page.locator('.dashboard-primary a[href="/resetPassword"]').click();
    assert.equal(new URL(page.url()).pathname, '/resetPassword');
    const reset = page.locator('#resetPasswordForm');
    await expectText(page, '.lock-state', '已锁定');
    assert.equal(await page.locator('.status-replica').isVisible(), true);
    await reset.locator('.approval-request').click();
    await expectText(page, '.approval-status', '审批中');
    scenarios.approval = 'approved';
    await reset.locator('.approval-refresh').click();
    await expectText(page, '.approval-status', '审批已通过');
    await reset.locator('[name=new_password]').fill(original);
    await reset.locator('[name=confirm_password]').fill(original);
    await reset.locator('[name=sms_code]').fill('123456');
    await reset.locator('[name=email_code]').fill('654321');
    await reset.locator('[name=totp_code]').fill('234567');
    await reset.locator('[type=submit]').click();
    await expectText(page, '#resetPasswordForm .form-result', '请先获取');
    await reset.locator('[data-factor=sms] .factor-send').click();
    await expectText(page, '[data-factor=sms] .factor-status', '138****8000');
    await reset.locator('[data-factor=email] .factor-send').click();
    await expectText(page, '[data-factor=email] .factor-status', 'e***@example.invalid');
    await reset.locator('[name=sms_code]').fill('123456');
    await reset.locator('[name=email_code]').fill('654321');
    await reset.locator('[name=totp_code]').fill('234567');
    await reset.locator('[type=submit]').click();
    await expectText(page, '#resetPasswordForm .form-result', '动态口令无效');
    assert.equal(beforeWrite().length, 0);
    await reset.locator('[name=totp_code]').fill('345678');
    await reset.locator('[type=submit]').click();
    await expectText(page, '#resetPasswordForm .form-result', '单独验证身份后解锁');
    assert.equal(await reset.locator('[name=code]').inputValue(), '');
    assert.equal(await reset.locator('[name=username]').inputValue(), '');
    assert.equal(await reset.locator('[name=new_password]').inputValue(), '');
    assert.equal(await reset.locator('[type=submit]').isVisible(), false);
    assert.equal(await page.locator('[data-employee-account-menu]').isHidden(), true);
    assert.equal(await page.locator('.employee-nav a[href="/auth?next=unlockAccount&realm=default&provider=wework"]').count(), 1);

    function byPath(path) {
        return requests.filter(entry => entry.path === path);
    }
    assert.equal(beforeWrite().length, 1);
    const write = beforeWrite()[0];
    expectGrant(write);
    assert.equal(write.fields.get('approval_id'), 'offline-approval');
    assert.equal(write.fields.get('new_password'), original);
    assert.equal(byPath('/api/sms/verify').length, 1);
    assert.equal(byPath('/api/factors/email/verify').length, 1);
    assert.equal(byPath('/api/factors/totp/verify').length, 2);
    for (const field of ['sms_code', 'email_code', 'totp_code']) assert.equal(write.fields.has(field), false);
    for (const path of ['/api/sms/send', '/api/sms/verify', '/api/factors/email/send',
                        '/api/factors/email/verify', '/api/factors/totp/verify']) {
        for (const record of byPath(path)) expectGrant(record);
    }
    for (const record of byPath('/api/approvals')) {
        if (record.method === 'GET') assert.deepEqual(Array.from(record.fields.keys()), ['operation']);
        else {
            expectGrant(record);
            assert.deepEqual(Array.from(record.fields.keys()).sort(), ['code', 'csrfmiddlewaretoken', 'operation', 'username']);
        }
    }

    await page.goto(origin + '/unlockAccount');
    const unlock = page.locator('#unlockAccountForm');
    await unlock.locator('[type=submit]').click();
    await expectText(page, '#unlockAccountForm .form-result', '暂时无法确认操作结果');
    assert.equal(await unlock.locator('[name=code]').inputValue(), '');
    assert.equal(await unlock.locator('[type=submit]').isVisible(), false);
    await unlock.evaluate(form => form.requestSubmit());
    assert.equal(beforeUnlock().length, 1);

    await page.goto(origin + '/security');
    const start = page.locator('[data-totp-action=start]');
    const confirm = page.locator('[data-totp-action=confirm]');
    const revoke = page.locator('[data-totp-action=revoke]');
    const lost = page.locator('[data-totp-action=recover]');
    const qr = page.locator('.totp-qr img');
    await start.locator('[name=password]').fill(' current password ');
    await start.locator('[type=submit]').click();
    await expectText(page, '.totp-state', '等待绑定确认');
    assert.equal(await start.locator('[name=password]').inputValue(), '');
    assert.equal(await page.locator('#totp-secret').inputValue(), 'OFFLINEKEY');
    assert.equal(await page.locator('.totp-uri').getAttribute('href'), 'otpauth://totp/Offline?secret=OFFLINEKEY');
    assert.equal(await qr.getAttribute('src'), qrFixture);
    await page.waitForFunction(() => document.querySelector('.totp-qr img').naturalWidth > 0);
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pagehide')));
    assert.equal(await page.locator('#totp-secret').inputValue(), '');
    assert.equal(await qr.getAttribute('src'), null);
    assert.equal(await page.locator('.totp-uri').getAttribute('href'), null);
    await page.reload();
    await expectText(page, '.totp-state', '等待绑定确认');
    assert.equal(await page.locator('.totp-pending').isVisible(), true);
    assert.equal(await page.locator('#totp-secret').inputValue(), '');
    assert.equal(await qr.getAttribute('src'), null);
    assert.equal(await page.locator('.totp-uri').getAttribute('href'), null);

    await page.setViewportSize({width: 360, height: 780});
    await confirm.locator('[name=totp_code]').fill('345678');
    await confirm.locator('[type=submit]').click();
    await expectText(page, '.totp-state', '已绑定');
    assert.equal(await page.locator('#totp-secret').inputValue(), '');
    assert.equal(await page.locator('.totp-uri').getAttribute('href'), null);
    await page.getByText('无法使用验证器？', {exact: true}).click();
    assert.equal(await lost.isVisible(), false);
    assert.equal(await page.locator('.totp-admin-help').isVisible(), true);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 360);

    await page.locator('.totp-bound-action').getByText('解绑验证器', {exact: true}).click();
    await revoke.locator('[name=password]').fill(' current password ');
    await revoke.locator('[name=totp_code]').fill('456789');
    await revoke.locator('[type=submit]').click();
    await expectText(page, '.totp-state', '尚未绑定');
    for (const operation of ['start', 'confirm', 'revoke']) {
        const record = byPath('/api/factors/totp/' + operation)[0];
        expectGrant(record);
    }
    assert.equal(byPath('/api/factors/totp/revoke')[0].fields.get('totp_code'), '456789');
    assert.equal(byPath('/api/factors/totp/revoke')[0].fields.has('recovery_code'), false);

    scenarios.totpEnrolled = true;
    scenarios.recoveryAvailable = true;
    await page.reload();
    await expectText(page, '.totp-state', '已绑定');
    await page.getByText('无法使用验证器？', {exact: true}).click();
    await lost.locator('[name=password]').fill(' current password ');
    await lost.locator('[name=recovery_code]').fill('OFFLINE-RECOVERY-CODE');
    await lost.locator('[type=submit]').click();
    await expectText(page, '.totp-state', '尚未绑定');
    const recoveryRevoke = byPath('/api/factors/totp/revoke').at(-1);
    expectGrant(recoveryRevoke);
    assert.equal(recoveryRevoke.fields.get('password'), ' current password ');
    assert.equal(recoveryRevoke.fields.get('recovery_code'), 'OFFLINE-RECOVERY-CODE');
    assert.equal(recoveryRevoke.fields.has('totp_code'), false);
    assert.equal(await lost.locator('[name=recovery_code]').inputValue(), '');

    scenarios.shortEnrollment = true;
    await start.locator('[name=password]').fill(' current password ');
    await start.locator('[type=submit]').click();
    await expectText(page, '.totp-state', '等待绑定确认');
    await expectText(page, '.totp-state', '尚未绑定');
    assert.equal(await page.locator('#totp-secret').inputValue(), '');
    assert.equal(await qr.getAttribute('src'), null);
    assert.equal(await page.locator('.totp-uri').getAttribute('href'), null);

    scenarios.shortEnrollment = false;
    scenarios.invalidQR = true;
    await page.getByText('使用管理员发放的恢复码', {exact: true}).click();
    await start.locator('[name=recovery_code]').fill('OFFLINE-ADMIN-CODE');
    await start.locator('[type=submit]').click();
    await expectText(page, '.totp-state', '等待绑定确认');
    assert.equal(await qr.getAttribute('src'), null);
    assert.equal(await page.locator('#totp-secret').inputValue(), 'OFFLINEKEY');
    const adminStart = byPath('/api/factors/totp/start').at(-1);
    expectGrant(adminStart);
    assert.equal(adminStart.fields.has('password'), false);
    assert.equal(adminStart.fields.get('recovery_code'), 'OFFLINE-ADMIN-CODE');
    await confirm.locator('[name=totp_code]').fill('123456');
    await confirm.locator('[type=submit]').click();
    await expectText(page, '.totp-state', '已绑定');
    assert.equal(await page.locator('#totp-secret').inputValue(), '');
    assert.equal(await page.locator('.totp-uri').getAttribute('href'), null);

    await page.goto(origin + '/help');
    await expectText(page, 'main', '联系 IT');
    assert.equal(await page.locator('main a[href="/help"]').count(), 0);

    await page.goto(origin + '/serviceCenter?menu=web');
    const accountMenu = page.locator('[data-employee-account-menu]');
    const accountTrigger = accountMenu.locator('summary');
    const rootMenu = accountMenu.locator('[data-ui-dropdown-view=root]');
    const switchMenu = accountMenu.locator('[data-ui-dropdown-view=switch]');
    const changeAccount = rootMenu.getByRole('button', {name: '切换账号'});
    await accountTrigger.click();
    assert.equal(await rootMenu.getByRole('link', {name: '个人安全中心'}).isVisible(), true);
    assert.equal(await rootMenu.getByRole('link', {name: '操作记录'}).isVisible(), true);
    await changeAccount.click();
    assert.equal(await switchMenu.getByRole('link', {name: '账号密码'}).getAttribute('href'), '/login?realm=default');
    assert.equal(await switchMenu.getByRole('link', {name: '企业微信'}).isVisible(), true);
    assert.equal(await rootMenu.isHidden(), true);
    await page.keyboard.press('Escape');
    assert.equal(await changeAccount.evaluate(element => element === document.activeElement), true);
    await page.keyboard.press('Escape');
    assert.equal(await accountTrigger.evaluate(element => element === document.activeElement), true);
    assert.equal(await accountMenu.getAttribute('open'), null);
    await accountTrigger.click();
    await page.locator('.service-header').click({position: {x: 1, y: 1}});
    assert.equal(await accountMenu.getAttribute('open'), null);
    await accountTrigger.click();
    await rootMenu.getByRole('button', {name: '管理控制台'}).click();
    await expectText(page, 'body', 'Native submission');
    const consoleEntry = byPath('/console/employee/')[0];
    assert.equal(consoleEntry.method, 'POST');
    expectCSRF(consoleEntry);
    assert.deepEqual(Array.from(consoleEntry.fields.keys()), ['csrfmiddlewaretoken']);

    const beforeProxyDenied = requests.length;
    scenarios.accountStatus = 'proxy-403';
    await page.goto(origin + '/serviceCenter');
    await expectText(page, '.lock-state', '暂不可用');
    assert.deepEqual(requests.slice(beforeProxyDenied).map(({path, method}) => [path, method]), [
        ['/api/account/status', 'GET'],
    ]);
    assert.equal(await page.locator('.center-expired').isHidden(), true);
    assert.equal(await page.locator('#my-account-heading').isVisible(), true);
    assert.equal(await page.locator('.dashboard-account-name').isHidden(), true);
    assert.equal(await page.locator('[data-employee-account-menu] > summary').isVisible(), true);
    assert.equal(await page.locator('.employee-navigation li:visible').count(), 6);
    assert.equal(await page.locator('.dashboard-primary a:visible').count(), 3);
    assert.equal(await page.locator('[data-ui-dropdown-go=switch]').count(), 0);

    for (const authError of ['identity-changed', 'auth-expired']) {
        scenarios.accountStatus = authError;
        scenarios.expired = authError === 'auth-expired';
        await page.goto(origin + '/serviceCenter');
        await page.locator('.center-expired').waitFor({state: 'visible'});
        assert.equal(await page.locator('.center-credentials [name=code]').inputValue(), '');
        assert.equal(await page.locator('.center-credentials [name=username]').inputValue(), '');
        assert.equal(await page.locator('.dashboard-account-name').isHidden(), true);
        assert.equal(await page.locator('[data-employee-account-menu]').isHidden(), true);
        assert.equal(await page.locator('[data-employee-sign-in]').isVisible(), true);
        assert.equal(await page.locator('.employee-navigation li:visible').count(), 2);
        assert.equal(await page.locator('.dashboard-primary a:visible').count(), 1);
        assert.equal(await page.locator('.dashboard-primary a:visible').getAttribute('href'), '/changePassword');
        assert.equal(await page.locator('.center-expired a').getAttribute('href'), '/auth?next=serviceCenter&realm=default&provider=wework');
        assert.equal(await page.locator('[data-employee-account-menu]').getAttribute('open'), null);
    }

    await page.goto(origin + '/security');
    await page.locator('.center-expired').waitFor({state: 'visible'});
    assert.equal(await page.locator('.center-credentials [name=code]').inputValue(), '');

    await page.goto(origin + '/login');
    assert.equal(await page.locator('.login-alternatives a').isVisible(), true);
    assert.equal(await page.locator('.login-alternatives').locator('details').count(), 0);
    const assistance = page.locator('.login-assistance a:visible');
    assert.deepEqual(await assistance.evaluateAll(links => links.map(link => [
        link.textContent.trim(), link.getAttribute('href'),
    ])), [['忘记密码', '/forgotPassword'], ['解锁账号', '/recover?operation=unlock']]);
    assert.equal(await page.locator('body').evaluate(element => getComputedStyle(element).backgroundColor), 'rgb(248, 249, 250)');
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 360);
    await page.setViewportSize({width: 1440, height: 900});
    assert.equal(Math.round((await page.locator('.login-page .service-card').boundingBox()).width), 416);
    const loginButton = page.locator('.login-page button[type=submit]');
    assert.equal(await loginButton.evaluate(element => getComputedStyle(element).backgroundColor), 'rgb(20, 83, 45)');
    assert.equal(await loginButton.evaluate(element => element.offsetWidth === element.form.offsetWidth), true);

    await page.locator('#directory-username').fill('fixture-user');
    const loginPassword = page.locator('#directory-password');
    assert.equal(await loginPassword.getAttribute('autocomplete'), 'current-password');
    await loginPassword.fill(original);
    await page.getByRole('button', {name: '显示密码'}).click();
    assert.equal(await loginPassword.getAttribute('type'), 'text');
    assert.equal(await loginPassword.inputValue(), original);
    await page.getByRole('button', {name: '隐藏密码'}).click();
    assert.equal(await loginPassword.getAttribute('type'), 'password');
    await loginButton.click();
    await expectText(page, 'body', 'Native submission');
    expectCSRF(byPath('/login')[0]);
    assert.equal(byPath('/login')[0].fields.get('password'), original);

    await page.goto(origin + '/recover');
    await page.locator('#recovery-username').fill('fixture-user');
    await page.locator('form.employee-form button[type=submit]').click();
    await page.locator('#recovery-response').fill('123456');
    await page.locator('form.employee-form button[type=submit]').click();
    await expectText(page, 'body', 'Native submission');
    expectCSRF(byPath('/recover')[0]);
    expectCSRF(byPath('/verify')[0]);
    assert.equal(byPath('/verify')[0].fields.get('response'), '123456');
    assert.deepEqual(errors, []);
    console.log('Native employee forms, approvals, factors, expiry and ordinary HTML POST passed.');
} finally {
    await browser.close();
}
