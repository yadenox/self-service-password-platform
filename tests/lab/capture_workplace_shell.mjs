export function shellLabels(provider, language) {
    const chinese = language === 'zh-hans';
    const platform = provider.label[language];
    return {
        platform, provider: provider.id, app: 'PasswordSelfService',
        workbench: chinese ? '桌面工作台' : 'Desktop workbench',
        simulation: chinese ? '模拟环境' : 'Simulation',
        apps: chinese ? '员工应用' : 'Employee apps',
        journey: provider.heading[language],
        all: chinese ? '全部应用' : 'All apps',
        other: chinese ? '其他' : 'Other',
        search: chinese ? '搜索应用' : 'Find an app',
        favorite: chinese ? '添加常用' : 'Add favorite',
        favoriteAdded: chinese ? '已添加常用' : 'Favorite added',
        service: chinese ? '账号自助服务' : 'Account self-service',
        note: chinese ? '使用虚构目录账号演示' : 'Fictional directory account',
        open: chinese ? '打开应用' : 'Open app',
    };
}

export const shellStyles = `
body.capture-host { --rail: 92px; --bar: 48px; margin: 0; min-height: 100vh; box-sizing: border-box;
    padding: var(--bar) 0 0 var(--rail); }
.capture-shell { position: fixed; inset: 0; pointer-events: none; --rail-ink: #294b6a; --rail-bg: #deedf7;
    font: 14px/1.5 system-ui, 'Noto Sans CJK SC', sans-serif; z-index: 2147483000; }
.capture-shell[data-provider="feishu"] { --rail-ink: #514777; --rail-bg: #eae6f4; }
.capture-bar { position: fixed; top: 0; right: 0; left: var(--rail); height: var(--bar);
    display: flex; align-items: center; gap: 18px; padding: 0 27px; box-sizing: border-box;
    border-bottom: 1px solid #d8e0e9; background: #f5f7fa; color: #1a2d45; z-index: 1; }
.capture-bar > strong { font-size: 14px; background: white; padding: 7px 13px;
    border: 1px solid #dce4ec; border-radius: 7px; }
.capture-tab { color: #465a73; font-size: 13px; }
.capture-mode { margin-inline-start: auto; color: #263b57; background: #ecf2f9;
    padding: 4px 11px; border-radius: 6px; font-weight: 700; }
.capture-rail { position: fixed; inset: 0 auto 0 0; width: var(--rail); display: flex;
    flex-direction: column; color: var(--rail-ink); background: var(--rail-bg); }
.capture-rail > strong { min-height: var(--bar); padding: 0 8px; display: grid; place-items: center;
    font-size: 15px; border-bottom: 1px solid #52668130; }
.capture-rail > span { margin: 18px 8px 0; padding: 8px 4px; border-radius: 8px;
    background: #ffffff9c; text-align: center; font-size: 11px; font-weight: 670; }
.capture-rail > span::before { content: '▦'; display: block; font-size: 24px; color: #306dca; }
.capture-rail > img { align-self: center; margin: 19px 0; }
.capture-rail-icons { display: grid; gap: 12px; justify-items: center; padding-top: 18px; color: #65768d; font-size: 16px; }
.capture-rail > small { margin: auto 8px 14px; color: inherit; font-size: 10px; text-align: center; }
.capture-launcher { min-height: calc(100vh - var(--bar)); padding: 40px 42px; box-sizing: border-box;
    background: #f4f6f9; color: #172945; font: 16px/1.5 system-ui, 'Noto Sans CJK SC', sans-serif; }
.capture-launcher h1 { margin: 0 0 3px; font-size: 27px; }
.capture-launcher > p { margin: 0 0 24px; color: #435971; }
.capture-apps { display: flex; align-items: center; gap: 10px; margin-bottom: 16px; font-size: 14px; }
.capture-apps strong { color: #163d75; background: #e5edf8; border-radius: 7px; padding: 6px 12px; }
.capture-apps span { color: #506279; padding: 6px 10px; }
.capture-apps input { color: #21354f; background: white; border: 1px solid #d4dfeb; border-radius: 7px; padding: 7px 11px; }
.capture-grid { display: flex; gap: 14px; flex-wrap: wrap; }
.capture-app { display: flex; gap: 18px; align-items: center; padding: 17px 20px; width: min(470px, 100%);
    box-sizing: border-box; border: 1px solid #d4dfec; border-radius: 14px; box-shadow: 0 5px 18px #17365015;
    background: #fff; color: #162946; text-align: left; text-decoration: none; }
.capture-app:hover, .capture-app:focus-visible { border-color: #1559cc; outline: 2px solid #1559cc; outline-offset: 3px; }
.capture-app strong { display: block; font-size: 20px; }
.capture-app small { display: block; color: #435971; font-size: 15px; }
.capture-app > span:last-child { margin-inline-start: auto; color: #1559cc; white-space: nowrap; font-size: 15px; font-weight: 700; }
.capture-favorite { display: flex; gap: 13px; align-items: center; padding: 16px; min-width: 193px;
    color: #455773; background: #edf0f5; border: 1px solid #dbe2ec; border-radius: 14px; font: inherit; cursor: pointer; }
.capture-favorite b { font-size: 25px; font-weight: 400; }
`;

export function workbench(provider, language) {
    const label = shellLabels(provider, language);
    return `<!doctype html><html lang="${language}"><head><meta charset="utf-8"><title>${label.workbench}</title></head>
<body><main class="capture-launcher"><h1>${label.workbench}</h1><p>${label.journey}</p>
${provider.id === 'wework' ? `<div class="capture-apps"><strong>${label.all}</strong><span>${label.other}</span><input type="search" aria-label="${label.search}" placeholder="${label.search}"></div>` : ''}
<div class="capture-grid"><a class="capture-app" href="/auth?provider=${provider.id}&amp;next=serviceCenter">
<img src="/static/img/employee-mark.svg" width="58" height="58" alt="">
<span><strong>${label.app}</strong><small>${label.service}</small></span><span>${label.open} →</span></a>
<button class="capture-favorite" type="button" aria-pressed="false"><b aria-hidden="true">+</b><span>${label.favorite}</span></button></div>
</main></body></html>`;
}

export function installShell({origin, labels, styles}) {
    if (window !== window.top || location.origin !== origin) return;
    function render() {
        const home = location.pathname === '/__capture/workbench';
        const style = document.createElement('style');
        style.textContent = styles;
        document.head.append(style);
        document.body.classList.add('capture-host');
        const chrome = document.createElement('div');
        chrome.className = 'capture-shell';
        chrome.dataset.provider = labels.provider;
        const rail = document.createElement('div');
        rail.className = 'capture-rail';
        const brand = document.createElement('strong');
        brand.textContent = labels.platform;
        const active = document.createElement('span');
        active.textContent = home ? labels.apps : labels.service;
        const footer = document.createElement('small');
        footer.textContent = labels.note;
        const icon = document.createElement('img');
        icon.src = '/static/img/employee-mark.svg';
        icon.width = 24;
        icon.height = 24;
        icon.alt = '';
        const icons = document.createElement('div');
        icons.className = 'capture-rail-icons';
        icons.setAttribute('aria-hidden', 'true');
        for (const glyph of ['◈', '▤', '◷', '☆']) {
            const item = document.createElement('span');
            item.textContent = glyph;
            icons.append(item);
        }
        rail.append(brand, icons, active, icon, footer);
        const bar = document.createElement('div');
        bar.className = 'capture-bar';
        const name = document.createElement('strong');
        name.textContent = home ? labels.apps : labels.app;
        const badge = document.createElement('span');
        badge.className = 'capture-mode';
        badge.textContent = labels.simulation;
        if (!home && labels.provider === 'wework') {
            const tab = document.createElement('span');
            tab.className = 'capture-tab';
            tab.textContent = labels.workbench;
            bar.append(tab);
        }
        bar.append(name, badge);
        chrome.append(rail, bar);
        document.body.prepend(chrome);
        if (home) document.querySelector('.capture-apps input')?.addEventListener('input', event => {
            const tile = document.querySelector('.capture-app');
            tile.style.display = tile.textContent.toLowerCase().includes(event.target.value.trim().toLowerCase()) ? '' : 'none';
        });
        if (home) {
            const favorite = document.querySelector('.capture-favorite');
            favorite.addEventListener('click', () => {
                const added = favorite.getAttribute('aria-pressed') === 'false';
                favorite.setAttribute('aria-pressed', String(added));
                favorite.querySelector('span').textContent = added ? labels.favoriteAdded : labels.favorite;
            });
        }
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', render, {once: true});
    else render();
}
