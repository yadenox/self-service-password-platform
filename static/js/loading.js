(() => {
    'use strict';

    const t = globalThis.SSPPI18n?.t ?? (chinese => chinese);

    const overlay = document.getElementById('site-loading');
    if (!overlay) return;
    const label = overlay.querySelector('[role="status"]');
    const pending = new Map();
    let delay;
    let navigation;

    function paint() {
        label.textContent = pending.values().next().value;
        if (overlay.open) return;
        overlay.hidden = false;
        if (typeof overlay.showModal === 'function') {
            overlay.showModal();
        } else {
            overlay.setAttribute('open', '');
        }
    }

    // Only foreground work joins the same 200 ms delay. Each caller owns its release.
    function begin(message = t('正在加载…', 'Loading…')) {
        function finish() {
            if (!pending.delete(finish)) return;
            if (pending.size) {
                if (overlay.open) paint();
                return;
            }
            window.clearTimeout(delay);
            if (overlay.open) overlay.close?.();
            overlay.removeAttribute('open');
            overlay.hidden = true;
            label.textContent = '';
        }
        pending.set(finish, message);
        if (pending.size === 1) delay = window.setTimeout(paint, 200);
        return finish;
    }

    function cancelNavigation() {
        if (!navigation) return;
        window.clearTimeout(navigation.timer);
        navigation.finish();
        navigation = null;
    }

    function navigate(message) {
        if (navigation) return;
        navigation = {finish: begin(message), timer: window.setTimeout(cancelNavigation, 30000)};
    }

    function reset() {
        cancelNavigation();
        for (const finish of pending.keys()) finish();
    }

    // Block the second activation even before the mask appears. Never disable the
    // submitter: its name and value may select the server-side operation.
    function guard(event) {
        if (!pending.size) return;
        event.preventDefault();
        event.stopImmediatePropagation();
    }

    function destination(url, target) {
        if (target && target.toLowerCase() !== '_self') return null;
        try {
            const link = new URL(url, window.location.href);
            return link.origin === window.location.origin && /^https?:$/.test(link.protocol) ? link : null;
        } catch {
            return null;
        }
    }

    overlay.addEventListener('cancel', event => event.preventDefault());
    window.addEventListener('click', guard, true);
    window.addEventListener('submit', guard, true);
    window.addEventListener('click', event => {
        if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
            event.shiftKey || event.altKey) return;
        const link = event.target.closest?.('a[href]');
        if (!link || link.hasAttribute('download') || link.hasAttribute('data-loading-skip')) return;
        const url = destination(link.href, link.target);
        if (!url || (url.pathname === location.pathname && url.search === location.search &&
            link.href.includes('#'))) return;
        navigate(link.dataset.loadingMessage);
    });
    window.addEventListener('submit', event => {
        const form = event.target;
        const submitter = event.submitter;
        if (event.defaultPrevented || form.hasAttribute('data-loading-skip') ||
            submitter?.hasAttribute('data-loading-skip')) return;
        // Fields named "action" or "method" can shadow the form's DOM properties.
        const attr = name => submitter?.getAttribute('form' + name) ?? form.getAttribute(name);
        const method = (attr('method') || 'get').toLowerCase();
        if (method === 'dialog' || !destination(attr('action') || location.href, attr('target'))) return;
        navigate(submitter?.dataset.loadingMessage || form.dataset.loadingMessage ||
            (method === 'post' ? t('正在提交…', 'Submitting…') : t('正在加载…', 'Loading…')));
    });
    window.addEventListener('pagehide', reset);
    window.addEventListener('pageshow', event => { if (event.persisted) reset(); });
    window.navigation?.addEventListener('navigateerror', cancelNavigation);
    window.SSPPLoading = {begin, cancelNavigation};
})();
