import React, {useLayoutEffect} from 'react';
import {createRoot} from 'react-dom/client';
// The package's root export also loads its AJV-backed test registry.
import Form from '@rjsf/core/lib/components/Form.js';
import getDefaultRegistry from '@rjsf/core/lib/getDefaultRegistry.js';
import {englishStringTranslator} from '@rjsf/utils';
import {credentialDisplayHint, environmentReference, isIdentifierField} from './config-display.mjs';
import {createTranslator, normalizeLocale} from './i18n.js';
import {schemaValidator, toErrorSchema} from './schema-validator.js';
import {CheckboxesWidget, MaskedIdentifierWidget, MultiSelectWidget, TagsWidget} from './schema-widgets.jsx';

const {FieldTemplate: DefaultField} = getDefaultRegistry().templates;
const scalarTypes = new Set(['string', 'integer', 'number']);
const rjsfKeys = {
    Item: 'arrayItemTitle',
    'Missing items definition': 'missingItems',
    'No items yet. Use the button below to add some.': 'emptyArray',
    Yes: 'yes', No: 'no', Close: 'close', Errors: 'errors',
    'New Value': 'newValue', Add: 'add', 'Add Item': 'addItem', Copy: 'copy',
    'Expand Cycle': 'expandCycle', 'Move down': 'moveDown', 'Move up': 'moveUp', Remove: 'remove',
    Now: 'now', Clear: 'clear', 'Select a date': 'selectDate', Preview: 'preview',
    'Decrease value by 1': 'decrement', 'Increase value by 1': 'increment',
    'Add data for optional field': 'addOptional', 'Remove data for optional field': 'removeOptional',
    'No data for optional field': 'emptyOptional', Type: 'type', Value: 'value', 'clear input': 'clearInput',
    'Unknown field type %1': 'unknownFieldType', 'Option %1': 'option', '%1 option %2': 'titleOption',
    '%1 Key': 'key', '%1 (deprecated)': 'deprecated',
    'Circular reference ($ref cycle) detected for field "%1". You may choose to expand to the next cycle break':
        'cycleDetected',
    'Invalid "%1" object field configuration: _%2_.': 'invalidObject',
    'Unsupported field schema.': 'unsupportedField',
    'Unsupported field schema for field `%1`.': 'unsupportedFieldWithId',
    'Unsupported field schema: _%1_.': 'unsupportedFieldWithReason',
    'Unsupported field schema for field `%1`: _%2_.': 'unsupportedFieldWithIdAndReason',
};

function rjsfStringTranslator(t) {
    return (text, params = []) => {
        if (!Object.hasOwn(rjsfKeys, text)) return englishStringTranslator(text, params);
        const values = Object.fromEntries(params.map((value, index) => [`value${index + 1}`, value]));
        return t(`form.rjsf.${rjsfKeys[text]}`, values);
    };
}

function DirectoryField(props) {
    const {id, fieldPathId: {path}, registry, hidden, label} = props;
    const {paths, fields, onReset, t} = registry.formContext;
    useLayoutEffect(() => {
        paths.set(id, path);
        return () => { if (paths.get(id) === path) paths.delete(id); };
    }, [id, path, paths]);

    const name = path[0];
    const info = path.length === 1 && fields[name];
    if (!info || hidden) return <DefaultField {...props} />;

    const hint = environmentReference(info.credentialHint) ?? credentialDisplayHint(name, info.credentialHint);
    const mask = supportsCredentialPlaceholder(props.schema, info) ? undefined : hint;
    const resetLabel = t('form.controls.restoreDefault');
    return (
        <div className={info.changed ? 'schema-field schema-field-changed' : 'schema-field'} data-field-path={name}>
            <DefaultField {...props} />
            {(mask || info.badge || (info.canReset && onReset)) && (
                <div className="schema-field-meta">
                    {mask && <code className="schema-field-badge">{mask}</code>}
                    {info.badge && <span className="schema-field-badge">{info.badge}</span>}
                    {info.canReset && onReset && !props.readonly && !props.disabled && (
                        <button type="button" className="schema-field-reset quiet" onClick={() => onReset(name)}
                            aria-label={`${resetLabel} · ${label || name}`}>
                            {resetLabel}
                        </button>
                    )}
                </div>
            )}
        </div>
    );
}

function buttonTemplate(label, action) {
    return function ArrayButton({id, className, disabled, onClick, registry}) {
        return <button type="button" id={id} className={`schema-item-button schema-item-${action} ${className || ''}`}
            disabled={disabled} onClick={onClick}>{registry.translateString(label)}</button>;
    };
}

const templates = {
    FieldTemplate: DirectoryField,
    ButtonTemplates: {
        AddButton: buttonTemplate('Add', 'add'),
        CopyButton: buttonTemplate('Copy', 'copy'),
        MoveUpButton: buttonTemplate('Move up', 'up'),
        MoveDownButton: buttonTemplate('Move down', 'down'),
        RemoveButton: buttonTemplate('Remove', 'remove'),
        ClearButton: buttonTemplate('Clear', 'clear'),
    },
};

const fieldWidgets = {checkboxes: CheckboxesWidget, multiSelect: MultiSelectWidget, tags: TagsWidget};
const widgets = {...fieldWidgets, maskedIdentifier: MaskedIdentifierWidget};
const widgetFlags = {checkboxes: ['inline'], multiSelect: ['searchable', 'clearable', 'showSelectedTags'], tags: []};

function enumLabels(schema, choices) {
    if (!choices || !Array.isArray(schema.enum)) return undefined;
    const labels = new Map(choices);
    return schema.enum.map(value => labels.get(value) ?? String(value));
}

function fieldSchemas(schema) {
    const fields = {...schema.properties};
    const branches = [schema.then, schema.else, ...(schema.allOf || []), ...(schema.oneOf || []), ...(schema.anyOf || [])];
    for (const branch of branches.filter(Boolean)) {
        for (const [name, property] of Object.entries(fieldSchemas(branch))) {
            fields[name] = {...fields[name], ...property, writeOnly: fields[name]?.writeOnly || property.writeOnly};
        }
    }
    return fields;
}

function allowedArrayWidget(schema, widget) {
    if (!Object.hasOwn(fieldWidgets, widget) || schema.type !== 'array' || schema.items?.type !== 'string') return false;
    const items = schema.items;
    if (widget === 'tags') {
        return !['enum', 'const', 'oneOf', 'anyOf'].some(field => Object.hasOwn(items, field));
    }
    return schema.uniqueItems === true && Array.isArray(items.enum) && items.enum.every(value => typeof value === 'string');
}

function passwordWidget(schema, metadata) {
    return schema.type === 'string' && (schema.writeOnly || metadata.secret || metadata['ui:widget'] === 'password');
}

function supportsCredentialPlaceholder(schema, metadata) {
    return passwordWidget(schema, metadata) || (scalarTypes.has(schema.type)
        && !['enum', 'const', 'oneOf', 'anyOf'].some(rule => Object.hasOwn(schema, rule)));
}

function widgetOptions(schema, metadata = {}, path = '') {
    const result = {};
    const widget = metadata['ui:widget'];
    if (passwordWidget(schema, metadata)) {
        result['ui:widget'] = 'password';
        result['ui:autocomplete'] = 'new-password';
        result['ui:options'] = {emptyValue: ''};
    } else if (scalarTypes.has(schema.type) && isIdentifierField(path)) {
        result['ui:widget'] = 'maskedIdentifier';
        if (schema.type === 'string') result['ui:options'] = {emptyValue: ''};
    } else if (schema.type === 'string') {
        result['ui:options'] = {emptyValue: ''};
        if (metadata.editor === 'textarea' || widget === 'textarea') result['ui:widget'] = 'textarea';
    } else if (allowedArrayWidget(schema, widget)) {
        result['ui:widget'] = widget;
        const preferences = metadata['ui:options'];
        result['ui:options'] = Object.fromEntries(widgetFlags[widget]
            .filter(key => typeof preferences?.[key] === 'boolean').map(key => [key, preferences[key]]));
    }
    const hint = environmentReference(metadata.credentialHint) ?? credentialDisplayHint(path, metadata.credentialHint);
    if (hint && supportsCredentialPlaceholder(schema, metadata)) result['ui:placeholder'] = hint;
    if (metadata.read_only) result['ui:readonly'] = true;
    const names = enumLabels(schema, metadata.choices);
    if (names) result['ui:enumNames'] = names;
    for (const [name, childSchema] of Object.entries(fieldSchemas(schema))) {
        result[name] = widgetOptions(childSchema, {}, name);
    }
    if (schema.items && !Array.isArray(schema.items)) {
        result.items = widgetOptions(schema.items, {choices: metadata.choices});
    }
    return result;
}

function formWidgets(schema, {fields, groups}) {
    const options = Object.fromEntries(Object.entries(fieldSchemas(schema))
        .map(([name, childSchema]) => [name, widgetOptions(childSchema, fields[name], name)]));
    const order = [...new Set((groups || []).flatMap(group => group.fields))].filter(name => Object.hasOwn(options, name));
    if (order.length) options['ui:order'] = [...order, '*'];
    return options;
}

let sequence = 0;

/** Mount a form without a submit control. Its owner is responsible for saving changes. */
export function mountSchemaForm(element, initialOptions) {
    const root = createRoot(element);
    const paths = new Map();
    const ref = React.createRef();
    const idPrefix = `schema-editor-${++sequence}`;
    const validators = new Map();
    let options = initialOptions;

    function render() {
        const {schema, uiSchema = {}, data = {}, locale, onChange, onReset, errors = [], readOnly = false} = options;
        const language = normalizeLocale(locale);
        const t = createTranslator(language);
        if (!validators.has(language)) validators.set(language, schemaValidator(language));
        const fields = uiSchema.fields || {};
        const externalErrors = Array.isArray(errors) ? errors : Object.entries(errors).flatMap(([path, messages]) =>
            messages.map(message => ({path, message})));

        root.render(
            <Form tagName="div" ref={ref} idPrefix={idPrefix} noHtml5Validate showErrorList={false}
                schema={schema} uiSchema={formWidgets(schema, {...uiSchema, fields})} formData={data}
                formContext={{paths, fields, onReset, language, t}} validator={validators.get(language)}
                templates={templates} widgets={widgets} translateString={rjsfStringTranslator(t)}
                readonly={readOnly} extraErrors={toErrorSchema(externalErrors)}
                experimental_defaultFormStateBehavior={{arrayMinItems: {populate: 'never'}, requiredBooleanDefault: 'skip'}}
                onChange={({formData}, id) => {
                    if (id) onChange?.(formData, {path: paths.get(id)});
                }}>
                <></>
            </Form>,
        );
    }

    render();
    return {
        update(changes) {
            options = {...options, ...changes};
            render();
        },
        validate() { return ref.current?.validateForm() ?? false; },
        destroy() { root.unmount(); },
    };
}
