function fieldName(path) {
    return path.split('.').at(-1).replace(/([a-z0-9])([A-Z])/g, '$1_$2').replaceAll('-', '_').toLowerCase();
}

export const fullCredentialMask = '********';

export function isIdentifierField(path) {
    return /(?:^|_)(?:id|sid|identifier)$/.test(fieldName(path));
}

export function identifierMask(value) {
    if (value == null || value === '') return undefined;
    if (typeof value !== 'string' && typeof value !== 'number') return '****';
    const characters = Array.from(String(value));
    return characters.length <= 8 ? '****' : `${characters.slice(0, 4).join('')}****${characters.slice(-4).join('')}`;
}

export function credentialDisplayHint(path, hint) {
    if (hint === fullCredentialMask) return hint;
    const eligible = isIdentifierField(path) || /^(?:client|app|application|agent)_secret$/.test(fieldName(path));
    if (eligible && typeof hint === 'string' && Array.from(hint).length === 12
        && /^[^\s\p{C}]{4}\*{4}[^\s\p{C}]{4}$/u.test(hint)) return hint;
    return undefined;
}

export function environmentReference(value) {
    if (typeof value !== 'string') return undefined;
    const match = /^\$\{[A-Za-z_][A-Za-z0-9_]{0,127}\}$/u.exec(value);
    return match?.[0] === value ? value : undefined;
}

export function fieldSensitiveHint(path, source) {
    if (source.source === 'environment' || source.reference !== undefined) {
        return environmentReference(source.reference) ?? fullCredentialMask;
    }
    if (source.configured) return credentialDisplayHint(path, source.credential_hint) ?? fullCredentialMask;
    return undefined;
}

export function changeSensitiveHint(change, phase) {
    if (change[`${phase}_present`] === false) return undefined;
    const reference = change[`${phase}_reference`];
    if (reference !== undefined) return environmentReference(reference) ?? fullCredentialMask;
    if (change.secret && change[phase] === false) return undefined;
    return credentialDisplayHint(change.path, change[`${phase}_credential_hint`]) ?? fullCredentialMask;
}

export function previewValue(change, phase, {sensitive, t}) {
    if (change[`${phase}_present`] === false) return t('source.unset');
    if (change.secret || sensitive || change[`${phase}_reference`] !== undefined) {
        return changeSensitiveHint(change, phase) ?? t('source.unset');
    }
    const value = change[phase];
    if (isIdentifierField(change.path)) {
        const masked = identifierMask(value);
        if (masked !== undefined) return masked;
    }
    if (value == null) return '—';
    return typeof value === 'string' ? (value || '""') : JSON.stringify(value);
}
