import React, {useEffect, useRef, useState} from 'react';
import {ariaDescribedByIds} from '@rjsf/utils';
import {identifierMask} from './config-display.mjs';

export function MaskedIdentifierWidget(props) {
    const {id, label, value, placeholder, readonly, disabled, registry, schema, onBlur, onFocus} = props;
    const {t} = registry.formContext;
    const [editing, setEditing] = useState(false);
    const locked = readonly || disabled;
    const masked = identifierMask(value);

    useEffect(() => {
        if (locked) setEditing(false);
    }, [locked]);

    const editable = !locked && (editing || masked === undefined);
    const Input = props.options.enumOptions ? registry.widgets.SelectWidget
        : schema.type === 'string' ? registry.widgets.TextWidget : registry.widgets.UpDownWidget;
    const edit = t('form.controls.editIdentifier');
    return (
        <>
            {editable ? <Input {...props} autofocus={editing || props.autofocus}
                onFocus={(field, current) => { setEditing(true); onFocus(field, current); }}
                onBlur={(field, current) => { setEditing(false); onBlur(field, current); }} />
                : <input id={id} className="form-control" type="text" readOnly value={masked ?? ''} disabled={disabled}
                    placeholder={placeholder}
                    aria-describedby={ariaDescribedByIds(id)} />}
            {!locked && masked !== undefined && <div className="schema-field-meta">
                <button type="button" className="schema-field-reset quiet" aria-label={`${edit} · ${label}`}
                    onClick={() => setEditing(true)} disabled={editing}>{edit}</button>
            </div>}
        </>
    );
}

function ChoiceList({items, selected, onToggle, readonly, inline, name, describedBy, onKeyDown}) {
    return (
        <div className={`schema-choice-list${inline ? ' schema-choice-inline' : ''}`} onKeyDown={onKeyDown}>
            {items.map(({value, label, disabled}) => (
                <label key={value} className="schema-choice">
                    <input type="checkbox" name={name} value={value} checked={selected.includes(value)}
                        aria-describedby={describedBy} disabled={readonly || disabled}
                        onChange={event => onToggle(value, event.target.checked)} />
                    <span>{label}</span>
                </label>
            ))}
        </div>
    );
}

function SelectionTags({items, onRemove, empty, t}) {
    if (!items.length) return <p className="schema-option-empty">{empty}</p>;
    return (
        <ul className="schema-option-tags">
            {items.map(({value, label, disabled}, index) => (
                <li key={`${index}:${value}`} className="schema-option-tag">
                    <span>{label}</span>
                    {onRemove && !disabled && (
                        <button type="button" aria-label={t('widgets.removeSelection', {name: label})}
                            onClick={() => onRemove(index, value)}>×</button>
                    )}
                </li>
            ))}
        </ul>
    );
}

function widgetChoices({options, value, onChange}) {
    const selected = Array.isArray(value) ? value : [];
    const items = (options.enumOptions || []).map(({value, label}) => ({
        value,
        label,
        disabled: options.enumDisabled?.includes(value) || false,
    }));
    const onToggle = (option, checked) => {
        if (checked && !selected.includes(option)) onChange([...selected, option]);
        if (!checked) onChange(selected.filter(value => value !== option));
    };
    return {items, selected, onToggle};
}

export function CheckboxesWidget(props) {
    const {id, label, htmlName, options, disabled, readonly, registry} = props;
    const {items, selected, onToggle} = widgetChoices(props);
    return (
        <div id={id} role="group" aria-label={label} aria-describedby={ariaDescribedByIds(id)}>
            {items.length ? (
                <ChoiceList items={items} selected={selected} onToggle={onToggle}
                    readonly={disabled || readonly} inline={options.inline} name={htmlName} />
            ) : <p className="schema-option-empty">{registry.formContext.t('widgets.noOptions')}</p>}
        </div>
    );
}

export function MultiSelectWidget(props) {
    const {id, label, htmlName, options, disabled, readonly, registry, onChange, rawErrors} = props;
    const {items, selected, onToggle} = widgetChoices(props);
    const {t} = registry.formContext;
    const restricted = disabled || readonly;
    const [expanded, setExpanded] = useState(false);
    const [query, setQuery] = useState('');
    const wrapper = useRef(null);
    const trigger = useRef(null);
    const search = useRef(null);
    const panel = useRef(null);
    const open = expanded && !restricted;
    const describedBy = ariaDescribedByIds(id);
    const panelId = `${id}-options`;
    const text = query.trim().toLowerCase();
    const filtered = items.filter(({label, value}) => `${label} ${value}`.toLowerCase().includes(text));
    const byValue = new Map(items.map(item => [item.value, item]));
    const choiceInputs = () => Array.from(panel.current?.querySelectorAll('input[type="checkbox"]:enabled') || []);
    const action = t('widgets.chooseOptions');

    function close() {
        setExpanded(false);
        setQuery('');
    }

    useEffect(() => {
        if (restricted) close();
        if (!open) return;
        (search.current || choiceInputs()[0])?.focus();
        function outside(event) {
            if (!wrapper.current?.contains(event.target)) close();
        }
        document.addEventListener('pointerdown', outside);
        return () => document.removeEventListener('pointerdown', outside);
    }, [open, restricted]);

    function onOptionsKey(event) {
        const inputs = choiceInputs();
        const position = inputs.indexOf(event.target);
        const last = inputs.length - 1;
        if (event.key === 'ArrowDown' && position >= 0) {
            event.preventDefault();
            inputs[Math.min(position + 1, last)].focus();
        } else if (event.key === 'ArrowUp' && position >= 0) {
            event.preventDefault();
            (position === 0 && search.current ? search.current : inputs[Math.max(0, position - 1)]).focus();
        }
    }

    function onSearchKey(event) {
        if (['ArrowDown', 'ArrowUp', 'Enter'].includes(event.key) && !event.nativeEvent.isComposing) {
            event.preventDefault();
            const inputs = choiceInputs();
            if (event.key === 'ArrowDown') inputs[0]?.focus();
            if (event.key === 'ArrowUp') inputs.at(-1)?.focus();
        }
    }

    function onEscape(event) {
        if (event.key === 'Escape' && open && !event.nativeEvent.isComposing) {
            event.preventDefault();
            event.stopPropagation();
            close();
            trigger.current.focus();
        }
    }

    const chips = selected.map(value => byValue.get(value) || {value, label: value});
    const showTags = options.showSelectedTags !== false || restricted;
    const buttonText = showTags || !selected.length ? action : t('widgets.selectedCount', {count: selected.length});
    const clearable = options.clearable !== false && selected.some(value => !byValue.get(value)?.disabled);

    return (
        <div ref={wrapper} className="schema-multi" role="group" aria-label={label} aria-describedby={describedBy}
            onKeyDown={onEscape} onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) close(); }}>
            {showTags && (
                <SelectionTags items={chips} empty={t('widgets.noSelections')} t={t}
                    onRemove={restricted ? undefined : (_index, option) => {
                        trigger.current.focus();
                        onToggle(option, false);
                    }} />
            )}
            {!restricted && (
                <div className="schema-multi-actions">
                    <button id={id} type="button" ref={trigger} className="schema-multi-trigger quiet"
                        aria-label={`${label} · ${buttonText}`} aria-expanded={open} aria-controls={panelId}
                        aria-invalid={!!rawErrors?.length}
                        aria-describedby={describedBy} onClick={() => open ? close() : setExpanded(true)}>
                        {buttonText}
                    </button>
                    {clearable && (
                        <button type="button" className="schema-multi-clear quiet" onClick={() => {
                            trigger.current.focus();
                            onChange(selected.filter(value => byValue.get(value)?.disabled));
                        }}>
                            {t('widgets.clearSelections')}
                        </button>
                    )}
                </div>
            )}
            {restricted && <span id={id} />}
            <div className="schema-multi-panel" id={panelId} hidden={!open} ref={panel}>
                {options.searchable !== false && (
                    <input type="search" className="schema-multi-search form-control" ref={search} value={query}
                        aria-label={t('widgets.searchOptions')} placeholder={t('widgets.searchOptions')}
                        onChange={event => setQuery(event.target.value)} onKeyDown={onSearchKey} />
                )}
                {filtered.length ? (
                    <ChoiceList items={filtered} selected={selected} onToggle={onToggle}
                        readonly={restricted} name={htmlName} onKeyDown={onOptionsKey} />
                ) : <p role="status" className="schema-option-empty">
                    {t(items.length ? 'widgets.noMatchingOptions' : 'widgets.noOptions')}
                </p>}
            </div>
        </div>
    );
}

export function TagsWidget({id, label, value, onChange, disabled, readonly, registry, schema, rawErrors}) {
    const {t} = registry.formContext;
    const [text, setText] = useState('');
    const input = useRef(null);
    const items = (Array.isArray(value) ? value : []).map(value => ({value, label: value}));
    const restricted = disabled || readonly;
    const canAdd = !restricted && !!text.trim()
        && (!schema.uniqueItems || !items.some(item => item.value === text));

    function add() {
        if (!canAdd) return;
        onChange([...items.map(item => item.value), text]);
        setText('');
        input.current?.focus();
    }

    return (
        <div className="schema-tags" role="group" aria-label={label} aria-describedby={ariaDescribedByIds(id)}>
            <SelectionTags items={items} empty={t('widgets.noTags')} t={t} onRemove={restricted ? undefined : index => {
                input.current?.focus();
                onChange(items.filter((_, itemIndex) => itemIndex !== index).map(item => item.value));
            }} />
            {!restricted ? (
                <div className="schema-tags-actions">
                    <input id={id} ref={input} type="text" className="schema-tags-input form-control" value={text}
                        autoComplete="off" placeholder={t('widgets.newTag')} aria-invalid={!!rawErrors?.length}
                        onChange={event => setText(event.target.value)} onKeyDown={event => {
                            if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                                event.preventDefault();
                                add();
                            }
                        }} />
                    <button type="button" className="schema-tags-add quiet" disabled={!canAdd} onClick={add}>
                        {t('widgets.addTag')}
                    </button>
                </div>
            ) : <span id={id} />}
        </div>
    );
}
