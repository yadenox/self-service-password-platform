(() => {
    const menus = [];
    const toastTimers = new WeakMap();
    const targetSelector = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex="0"]';

    function toast(region, message, duration = 3500) {
        if (!region) return;
        window.clearTimeout(toastTimers.get(region));
        region.textContent = message;
        if (duration > 0) {
            toastTimers.set(region, window.setTimeout(() => { region.textContent = ''; }, duration));
        }
    }

    function placeDropdown(trigger, panel) {
        const {clientWidth, clientHeight} = document.documentElement;
        const triggerRect = trigger.getBoundingClientRect();
        const below = Math.max(0, clientHeight - triggerRect.bottom - 16);
        const above = Math.max(0, triggerRect.top - 16);
        const useAbove = panel.scrollHeight > below && above > below;
        panel.dataset.side = useAbove ? 'above' : 'below';
        panel.style.setProperty('--ui-dropdown-max-height', `${useAbove ? above : below}px`);
        panel.style.removeProperty('--ui-dropdown-x');
        const rect = panel.getBoundingClientRect();
        const shift = Math.max(8 - rect.left, Math.min(0, clientWidth - rect.right - 8));
        panel.style.setProperty('--ui-dropdown-x', `${shift}px`);
    }

    document.querySelectorAll('details[data-ui-dropdown]').forEach(details => {
        const trigger = details.querySelector(':scope > summary');
        const panel = details.querySelector(':scope > .ui-dropdown-panel');
        if (!trigger || !panel) return;
        const views = new Map(Array.from(
            panel.querySelectorAll('[data-ui-dropdown-view]'), view => [view.dataset.uiDropdownView, view],
        ));
        const history = [];

        function show(name) {
            views.forEach((view, key) => { view.hidden = key !== name; });
            if (details.open) placeDropdown(trigger, panel);
        }

        function back() {
            const previous = history.pop();
            show(previous.name);
            previous.button.focus();
        }

        const menu = {
            details,
            close() { details.open = false; },
            position() { if (details.open) placeDropdown(trigger, panel); },
        };
        menus.push(menu);
        if (views.has('root')) {
            show('root');
            panel.querySelectorAll('[data-ui-dropdown-go]').forEach(button => {
                const next = button.dataset.uiDropdownGo;
                if (!views.has(next)) return;
                button.hidden = false;
                button.addEventListener('click', () => {
                    if (next === 'root' && history.length) {
                        while (history.length > 1) history.pop();
                        back();
                        return;
                    }
                    const current = Array.from(views).find(([, view]) => !view.hidden)?.[0];
                    if (!current || next === current) return;
                    const nextView = views.get(next);
                    history.push({name: current, button});
                    show(next);
                    (nextView.querySelector('[data-ui-dropdown-focus]') || nextView.querySelector(targetSelector))?.focus();
                });
            });
        }

        details.addEventListener('toggle', () => {
            if (details.open) {
                menus.forEach(other => { if (other !== menu) other.close(); });
                menu.position();
            } else {
                history.length = 0;
                if (views.has('root')) show('root');
            }
        });
        details.addEventListener('keydown', event => {
            if (event.key !== 'Escape' || !details.open) return;
            event.preventDefault();
            event.stopPropagation();
            if (history.length) back();
            else {
                menu.close();
                trigger.focus();
            }
        });
        menu.position();
    });

    if (menus.length) {
        const closeOutside = event => menus.forEach(menu => {
            if (menu.details.open && !menu.details.contains(event.target)) menu.close();
        });
        document.addEventListener('pointerdown', closeOutside);
        document.addEventListener('focusin', closeOutside);
        window.addEventListener('resize', () => menus.forEach(menu => menu.position()));
    }

    document.querySelectorAll('.ui-tooltip').forEach(tooltip => {
        tooltip.addEventListener('keydown', event => {
            if (event.key === 'Escape' && !tooltip.hasAttribute('data-dismissed')) {
                tooltip.dataset.dismissed = '';
                event.stopPropagation();
            }
        });
        const reset = event => {
            if (!tooltip.contains(event.relatedTarget)) delete tooltip.dataset.dismissed;
        };
        tooltip.addEventListener('focusout', reset);
        tooltip.addEventListener('pointerleave', reset);
    });

    document.querySelectorAll('details[data-ui-dialog-fallback]').forEach(fallback => {
        const dialog = document.createElement('dialog');
        const trigger = fallback.querySelector(':scope > summary');
        const content = fallback.querySelector(':scope > [data-ui-dialog-content]');
        const close = content?.querySelector('[data-ui-dialog-close]');
        if (typeof dialog.showModal !== 'function' || !trigger || !content || !close) return;
        dialog.className = 'ui-dialog';
        const heading = document.createElement('h2');
        heading.textContent = trigger.textContent.trim();
        dialog.setAttribute('aria-label', heading.textContent);
        trigger.setAttribute('aria-haspopup', 'dialog');
        dialog.append(heading);
        fallback.after(dialog);
        trigger.addEventListener('click', event => {
            if (fallback.open || dialog.open) return;
            dialog.append(content);
            try {
                dialog.showModal();
            } catch {
                fallback.append(content);
                return;
            }
            event.preventDefault();
            close.hidden = false;
            (content.querySelector('[data-ui-dialog-focus]') || close).focus();
        });
        close.addEventListener('click', () => dialog.close());
        dialog.addEventListener('close', () => {
            if (dialog.open) return;
            close.hidden = true;
            fallback.append(content);
            trigger.focus();
        });
    });

    window.SSPPUI = Object.freeze({toast});
})();
