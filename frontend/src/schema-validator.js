import {dereference, validate} from '@cfworker/json-schema';
import {createTranslator} from './i18n.js';

const constraints = new Set([
    'required', 'type', 'enum', 'const', 'format', 'minLength', 'maxLength',
    'minimum', 'maximum', 'minItems', 'maxItems', 'uniqueItems',
]);

function pathFromPointer(pointer) {
    return pointer.slice(2).split('/').map(segment => decodeURIComponent(segment).replace(/~1/g, '/').replace(/~0/g, '~'));
}

function constraintError(error, t) {
    const path = error.instanceLocation === '#' ? [] : pathFromPointer(error.instanceLocation);
    const missing = error.keyword === 'required' && /^Instance does not have required property "(.*)"\.$/.exec(error.error);
    if (missing) path.push(missing[1]);
    const keyword = error.keyword === 'pattern' ? 'format' : error.keyword;
    const message = t(`validation.${constraints.has(keyword) ? keyword : 'invalid'}`);
    return {path, name: error.keyword, schemaPath: error.keywordLocation, message, stack: message};
}

export function toErrorSchema(errors) {
    const result = Object.create(null);
    for (const {path, message} of errors) {
        const segments = typeof path === 'string' ? [path] : path || [];
        let target = result;
        for (const segment of segments) {
            if (segment === '__errors') break;
            target = target[segment] ||= Object.create(null);
        }
        target.__errors ||= [];
        if (!target.__errors.includes(message)) target.__errors.push(message);
    }
    return result;
}

export function schemaValidator(locale) {
    const language = typeof locale === 'boolean' ? (locale ? 'zh-hans' : 'en') : locale;
    const t = createTranslator(language);
    const indexes = new WeakMap();

    function indexed(schema) {
        if (typeof schema === 'boolean') return {schema, lookup: {}};
        if (!indexes.has(schema)) {
            // The validator indexes references by adding metadata to its copy of the schema.
            const copy = structuredClone(schema);
            indexes.set(schema, {schema: copy, lookup: dereference(copy)});
        }
        return indexes.get(schema);
    }

    function check(schema, data, root, shortCircuit) {
        const current = indexed(schema);
        const lookup = schema === root ? current.lookup : {...current.lookup, ...indexed(root).lookup};
        // React may retain undefined values while an empty input is being edited.
        const instance = JSON.parse(JSON.stringify(data));
        return validate(instance, current.schema, '7', lookup, shortCircuit);
    }

    function errorsFor(schema, data) {
        try {
            return check(schema, data ?? {}, schema, false).errors.map(error => constraintError(error, t));
        } catch {
            const message = t('validation.unavailable');
            return [{path: [], message, stack: message}];
        }
    }

    return {
        isValid(schema, data, root) {
            try {
                return data !== undefined && check(schema, data, root, true).valid;
            } catch {
                return false;
            }
        },
        rawValidation(schema, data) {
            return {errors: errorsFor(schema, data)};
        },
        validateFormData(data, schema) {
            const errors = errorsFor(schema, data);
            return {errors, errorSchema: toErrorSchema(errors)};
        },
    };
}
