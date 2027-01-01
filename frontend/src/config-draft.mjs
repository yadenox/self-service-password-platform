const own = (value, key) => value != null && Object.hasOwn(value, key);

function sameValue(left, right) {
    if (Object.is(left, right)) return true;
    if (!left || !right || typeof left !== 'object' || typeof right !== 'object') return false;
    if (Array.isArray(left) !== Array.isArray(right)) return false;
    const keys = Object.keys(left);
    return keys.length === Object.keys(right).length && keys.every(key => own(right, key) && sameValue(left[key], right[key]));
}

export class ConfigDraft {
    constructor(document) {
        this.properties = new Map(Object.entries(document.dataSchema?.properties ?? {}));
        this.fields = new Map(Object.entries(document.uiSchema?.fields ?? {}));
        this.sources = new Map(Object.entries(document.sources ?? {}));
        this.baseline = new Map(Object.entries(document.data ?? {}).filter(([path]) => (
            this.properties.has(path) && !this.isSensitive(path)
        )));
        this.edits = new Map();
    }

    isWriteOnly(path) {
        return this.properties.get(path)?.writeOnly === true || this.fields.get(path)?.secret === true;
    }

    isSensitive(path) {
        const source = this.sources.get(path);
        return this.isWriteOnly(path) || source?.redacted === true || Boolean(source?.reference)
            || source?.source === 'environment';
    }

    canEdit(path) {
        const property = this.properties.get(path);
        return Boolean(property && property.readOnly !== true && this.fields.get(path)?.readOnly !== true);
    }

    value(path) {
        const edit = this.edits.get(path);
        return edit ? edit.value : this.baseline.get(path);
    }

    isVisible(path) {
        const condition = this.fields.get(path)?.visibleWhen;
        if (!condition || !this.properties.has(condition.path)) return true;
        const value = this.value(condition.path) ?? this.properties.get(condition.path)?.default;
        if (value === undefined) return true;
        return sameValue(value, condition.equals);
    }

    visiblePaths(paths) {
        return paths.filter(path => this.properties.has(path) && this.isVisible(path));
    }

    countEdits(paths) {
        return paths.reduce((count, path) => count + Number(this.edits.has(path)), 0);
    }

    discard(paths) {
        if (paths === undefined) {
            const changed = this.edits.size > 0;
            this.edits.clear();
            return changed;
        }
        let changed = false;
        for (const path of paths) changed = this.edits.delete(path) || changed;
        return changed;
    }

    update(path, value) {
        if (!this.canEdit(path) || sameValue(this.value(path), value)) return false;
        if (this.isSensitive(path) && (value === '' || value === undefined)) {
            return this.edits.delete(path);
        }
        if (sameValue(this.baseline.get(path), value)) {
            return this.edits.delete(path);
        }
        this.edits.set(path, value === undefined ? {action: 'missing'} : {action: 'set', value: structuredClone(value)});
        return true;
    }

    canReset(path) {
        return this.canEdit(path) && this.edits.get(path)?.action !== 'remove'
            && (this.sources.get(path)?.removable === true || this.edits.has(path));
    }

    reset(path) {
        if (!this.canReset(path)) return false;
        if (this.sources.get(path)?.removable === true) this.edits.set(path, {action: 'remove'});
        else this.edits.delete(path);
        return true;
    }

    clearSensitiveEdits() {
        let cleared = false;
        for (const path of this.edits.keys()) {
            if (this.isSensitive(path)) cleared = this.edits.delete(path) || cleared;
        }
        return cleared;
    }

    updateFromForm(paths, data, fieldPath) {
        if (fieldPath) {
            return paths.includes(fieldPath) && this.update(fieldPath, own(data, fieldPath) ? data[fieldPath] : undefined);
        }
        // Field-aware widgets report their path. With a whole-form update, only
        // explicit keys are candidates. Hidden or omitted values are not removals.
        let changed = false;
        for (const path of paths) {
            if (own(data, path)) changed = this.update(path, data[path]) || changed;
        }
        return changed;
    }

    view(paths) {
        return Object.fromEntries(paths.flatMap(path => {
            const value = this.value(path);
            return value === undefined ? [] : [[path, structuredClone(value)]];
        }));
    }

    patch() {
        const changes = [];
        const remove = [];
        const missing = [];
        for (const [path, edit] of this.edits) {
            if (edit.action === 'set') changes.push([path, structuredClone(edit.value)]);
            else if (edit.action === 'remove') remove.push(path);
            else missing.push(path);
        }
        return {changes: Object.fromEntries(changes), remove, missing};
    }
}
