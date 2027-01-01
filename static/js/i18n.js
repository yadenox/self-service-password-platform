(() => {
    'use strict';

    const document = globalThis.document;
    const language = document?.documentElement?.lang?.toLowerCase() || '';
    const payload = document?.getElementById?.('sspp-language-pack');
    let pack;
    if (payload) {
        try {
            const parsed = JSON.parse(payload.textContent);
            if (parsed?.language === language) pack = parsed;
        } catch {
            // A malformed optional dictionary leaves the built-in messages available.
        }
    }
    const locale = pack?.language || (/^en(?:-|$)/.test(language) ? 'en' : 'zh-CN');
    const dictionary = pack?.javascript || {};
    const t = (chinese, english) => Object.hasOwn(dictionary, chinese) && typeof dictionary[chinese] === 'string'
        ? dictionary[chinese] : locale === 'en' ? english : chinese;

    globalThis.SSPPI18n = {locale, t};
})();
