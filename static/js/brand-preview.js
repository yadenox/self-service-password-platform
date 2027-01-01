(() => {
    const t = globalThis.SSPPI18n?.t ?? (chinese => chinese);

    const preview = document.querySelector('[data-brand-preview]');
    const form = document.getElementById('brand-editor-form');
    if (!preview || !form) return;

    const data = JSON.parse(document.getElementById('brand-preview-data').textContent);
    const controls = preview.querySelector('.brand-preview-controls');
    const clientControl = preview.querySelector('[data-preview-client]');
    const sample = preview.querySelector('.brand-sample');
    const assets = preview.querySelector('[data-preview-assets]');
    const slots = Object.fromEntries(
        Array.from(preview.querySelectorAll('[data-brand-slot]'), node => [node.dataset.brandSlot, node])
    );
    const defaultTitle = t('账号自助服务', 'Account Self-Service');
    const legacyTitles = ['密码自助服务', 'Self-Service'];
    const employee = {
        name: t('林晨', 'Chen Lin'), username: 'lin.chen', domain: 'EXAMPLE', upn: 'example.test', organization: t('示例组织', 'Example Organization'),
    };
    const ad = data.directoryType === 'ad';

    const text = value => typeof value === 'string' ? value.trim().slice(0, 120) : '';
    const color = value => /^#[0-9a-f]{3}(?:[0-9a-f]{3})?$/i.test(value) ? value : '';
    const enabled = (value, fallback) => {
        if (value === true || value === 'True') return true;
        if (value === false || value === 'False') return false;
        return fallback;
    };
    const asset = value => {
        const path = text(value);
        return /^(?:\/static\/)?(?:[a-z0-9][a-z0-9_.-]*\/)*[a-z0-9][a-z0-9_.-]*\.(?:avif|gif|ico|jpe?g|png|webp)$/i.test(path)
            ? path : '';
    };

    function inputValue(key) {
        const path = key === 'app.title' ? key : `${data.prefix}.${key}`;
        const field = form.elements.namedItem(`config-${path}`);
        const restore = form.elements.namedItem(`restore-${path}`);
        if (restore?.checked) return data.restored[key];
        return field ? field.value : data.current[key];
    }

    function value(key, signedIn) {
        if (data.hasRealm && (!signedIn || key === 'app.title')) return data.site[key];
        const current = inputValue(key);
        if (data.hasRealm && (current === '' || current == null)) return data.site[key];
        return current;
    }

    function title(signedIn) {
        const mode = value('title_mode', signedIn);
        const name = text(value('name', signedIn));
        const previous = text(value('app.title', signedIn));
        if (!mode) return name || (previous && !legacyTitles.includes(previous) ? previous : defaultTitle);
        const service = name || defaultTitle;
        const organization = ['auto', 'organization'].includes(mode) ? text(value('organization', signedIn)) : '';
        const domain = signedIn && ad && ['auto', 'domain'].includes(mode) ? employee.domain : '';
        const prefix = organization || domain;
        return prefix && prefix !== service ? `${prefix} · ${service}` : service;
    }

    function whiteContrast(hex) {
        let digits = hex.slice(1);
        if (digits.length === 3) digits = Array.from(digits, c => c + c).join('');
        const components = digits.match(/../g).map(pair => parseInt(pair, 16) / 255);
        const linear = components.map(component => (
            component <= 0.04045 ? component / 12.92 : ((component + 0.055) / 1.055) ** 2.4
        ));
        const weights = [0.2126, 0.7152, 0.0722];
        return 1.05 / (linear.reduce((sum, component, index) => sum + component * weights[index], 0) + 0.05);
    }

    function applyTheme(signedIn) {
        const primary = color(value('theme.primary_color', signedIn)) || '#1559cc';
        const background = color(value('theme.background_color', signedIn)) || '#f3f7fc';
        const radius = value('theme.border_radius', signedIn);
        const safeRadius = /^\d{1,2}$/.test(radius) && Number(radius) <= 48 ? Number(radius) : 14;
        const backgroundContrast = whiteContrast(background);
        sample.style.setProperty('--sample-primary', primary);
        sample.style.setProperty('--sample-background', background);
        sample.style.setProperty('--sample-radius', `${safeRadius}px`);
        sample.style.setProperty('--sample-on-primary', whiteContrast(primary) >= 4.5 ? '#fff' : '#000');
        sample.style.setProperty('--sample-on-background', backgroundContrast >= 4.5 ? '#fff'
            : (backgroundContrast > 3 ? '#000' : '#142b49'));
    }

    function accountOrganization() {
        if (!data.multipleRealms) return text(value('organization', true));
        if (!data.hasRealm) return '';
        const restore = form.elements.namedItem(`restore-${data.prefix}.organization`);
        const organization = text(inputValue('organization'));
        if (restore?.checked) return data.restoresOrganization ? organization : '';
        return data.ownsOrganization || organization !== text(data.current.organization) ? organization : '';
    }

    function account(inOffice) {
        const showName = enabled(value('account.display_name', true), true);
        const showMethod = enabled(value('account.show_login_method', true), true);
        const usernameFormat = value('account.username_format', true);
        const domainDisplay = value('account.domain_display', true) || 'auto';
        const organization = accountOrganization();
        let username = employee.username;
        if (ad && usernameFormat === 'domain_username') username = `${employee.domain}\\${username}`;
        if (ad && usernameFormat === 'upn') username = `${username}@${employee.upn}`;
        slots.accountName.textContent = showName ? employee.name : t('我的账号', 'My account');
        slots.accountId.textContent = username;
        slots.loginMethod.textContent = showMethod ? (inOffice ? t('已通过企业微信登录', 'Signed in with WeCom') : t('已通过账号密码登录', 'Signed in with a username and password')) : '';
        const showDomain = domainDisplay === 'always' || (domainDisplay === 'auto' && data.multipleRealms);
        const domain = data.multipleRealms || !ad ? employee.organization : employee.domain;
        const directoryLabel = organization ? t(`所属组织 ${organization}`, `Organization ${organization}`)
            : t(`所属域 ${domain}`, `Domain ${domain}`);
        slots.accountOrganization.textContent = showDomain ? directoryLabel : '';
    }

    function update() {
        const signedIn = controls.querySelector('[name="preview-session"]:checked').value === 'employee';
        const inOffice = signedIn && clientControl.querySelector(':checked').value === 'office';
        clientControl.hidden = !signedIn;
        slots.title.textContent = title(signedIn);
        slots.mark.textContent = Array.from(slots.title.textContent)[0];
        const logout = !inOffice || enabled(value('office_client.show_logout', true), true);
        const switchAccount = !inOffice || enabled(value('office_client.show_switch_account', true), false);
        slots.headerAction.textContent = signedIn ? (logout ? t('退出', 'Sign out') : '') : t('登录', 'Sign in');
        slots.heading.textContent = t('员工服务中心', 'Service center');
        slots.primaryAction.textContent = signedIn ? t('修改密码', 'Change password') : t('账号密码登录', 'Sign in with a username and password');
        slots.switchAccount.textContent = signedIn && switchAccount
            ? (data.multipleRealms ? t('切换账号或组织', 'Switch account or organization') : t('切换账号', 'Switch account')) : '';
        slots.accountPanel.hidden = !signedIn;
        if (signedIn) account(inOffice);
        slots.helpName.textContent = text(value('support.name', signedIn)) || t('帮助与支持', 'Help and support');
        slots.helpEmail.textContent = text(value('support.email', signedIn));
        slots.helpPhone.textContent = text(value('support.phone', signedIn));
        slots.copyright.textContent = text(value('footer.copyright', signedIn));
        const paths = [asset(value('logo', signedIn)), asset(value('favicon', signedIn))].filter(Boolean);
        assets.hidden = paths.length === 0;
        slots.assetPaths.textContent = paths.join(' · ');
        applyTheme(signedIn);
    }

    form.addEventListener('input', update);
    form.addEventListener('change', update);
    controls.addEventListener('change', update);
    update();
    controls.hidden = false;
    sample.hidden = false;
})();
