function numberOrder(value) {
    return Number.isFinite(value) ? value : Number.MAX_SAFE_INTEGER;
}

function matches(query, parts) {
    const terms = query.trim().toLocaleLowerCase().split(/\s+/);
    const haystack = parts.filter(Boolean).join(' ').toLocaleLowerCase();
    return terms.every(term => haystack.includes(term));
}

export function menuRealms(groups) {
    const realms = new Map();
    for (const group of groups) {
        if (group.realm && !realms.has(group.realm)) realms.set(group.realm, group.realmLabel || group.realm);
    }
    const counts = new Map();
    for (const label of realms.values()) counts.set(label, (counts.get(label) || 0) + 1);
    return new Map(Array.from(realms, ([id, label]) => [id, counts.get(label) > 1 ? `${label} (${id})` : label]));
}

export function selectedGroup(groups, draft, preferred) {
    const available = groups.filter(group => draft.visiblePaths(group.fields).length);
    return available.find(group => group.id === preferred) || available[0];
}

function groupTopic(group) {
    return group.id.startsWith(`${group.realm}.`) ? group.id.slice(group.realm.length + 1) : group.id;
}

export function groupWithinRealm(groups, draft, current, realm) {
    if (!current?.realm || !realm || current.realm === realm) return current;
    const candidates = groups.filter(group => group.realm === realm && draft.visiblePaths(group.fields).length);
    return candidates.find(group => groupTopic(group) === groupTopic(current)) || candidates[0]
        || groups.find(group => !group.realm && draft.visiblePaths(group.fields).length);
}

export function menuSections(groups, draft, {query = '', realm = '', changedOnly = false} = {}) {
    const sections = new Map();
    for (const group of groups) {
        if (realm && group.realm && realm !== group.realm) continue;
        const visible = draft.visiblePaths(group.fields);
        if (!visible.length) continue;
        const changes = draft.countEdits(group.fields);
        if (changedOnly && !changes) continue;
        const terms = [group.id, group.label, group.categoryLabel, group.realm, group.realmLabel,
            ...visible.flatMap(path => [path, draft.fields.get(path)?.label])];
        if (!matches(query, terms)) continue;

        const id = group.category || 'modules';
        if (!sections.has(id)) {
            sections.set(id, {id, label: group.categoryLabel || group.category, icon: group.categoryIcon,
                order: numberOrder(group.categoryOrder), groups: [], changes: 0});
        }
        const section = sections.get(id);
        section.groups.push({...group, changes});
        section.changes += changes;
    }
    for (const section of sections.values()) {
        section.groups.sort((a, b) => numberOrder(a.order) - numberOrder(b.order));
    }
    return [...sections.values()].sort((a, b) => a.order - b.order);
}

function categoryIds(groups) {
    return new Set(groups.map(group => group.category).filter(id => /^[a-z][a-z0-9_-]{0,63}$/.test(id || '')));
}

export function expandedFromStorage(value, groups) {
    const known = categoryIds(groups);
    try {
        const categories = JSON.parse(value);
        return new Set(Array.isArray(categories) ? categories.filter(id => known.has(id)) : []);
    } catch {
        return new Set();
    }
}

export function expandedForStorage(expanded, groups) {
    const known = categoryIds(groups);
    return JSON.stringify([...expanded].filter(id => known.has(id)).sort());
}
