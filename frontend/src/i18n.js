import english from './locales/en.js';
import chinese from './locales/zh-hans.js';

const messages = Object.freeze({en: english, 'zh-hans': chinese});
const defaultLocale = 'zh-hans';
const aliases = new Map([['zh', defaultLocale], ['zh-cn', defaultLocale]]);
const parameter = /\{([A-Za-z][A-Za-z0-9_]*)\}/g;

function activeLanguagePack(document = globalThis.document) {
    const payload = document?.getElementById?.('sspp-language-pack');
    if (!payload) return null;
    try {
        const pack = JSON.parse(payload.textContent);
        return pack?.language && pack.language === document.documentElement?.lang ? pack : null;
    } catch {
        return null;
    }
}

export function normalizeLocale(language) {
    const locale = typeof language === 'string' ? language.trim().toLowerCase() : '';
    const [base] = locale.split('-', 1);
    if (locale === activeLanguagePack()?.language) return locale;
    if (Object.hasOwn(messages, locale)) return locale;
    if (Object.hasOwn(messages, base)) return base;
    return aliases.get(locale) ?? aliases.get(base) ?? defaultLocale;
}

export function createTranslator(language) {
    const locale = normalizeLocale(language);
    const pack = activeLanguagePack();
    const localized = messages[locale] ?? (pack?.language === locale ? pack.frontend : null) ?? {};
    const fallback = messages[defaultLocale];
    return (key, values) => {
        const template = Object.hasOwn(localized, key) && typeof localized[key] === 'string' ? localized[key] :
            Object.hasOwn(fallback, key) ? fallback[key] : key;
        const replacements = values ?? {};
        return template.replace(parameter, (original, name) =>
            Object.hasOwn(replacements, name) && replacements[name] != null ? String(replacements[name]) : original);
    };
}
