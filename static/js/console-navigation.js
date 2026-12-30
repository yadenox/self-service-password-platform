(() => {
    const toggle = document.querySelector('[data-console-menu-toggle]');
    if (!toggle) return;
    const sidebar = document.getElementById(toggle.getAttribute('aria-controls'));
    if (!sidebar) return;

    function setExpanded(expanded) {
        toggle.setAttribute('aria-expanded', String(expanded));
        sidebar.dataset.menu = expanded ? 'open' : 'closed';
    }

    setExpanded(false);
    toggle.hidden = false;
    toggle.addEventListener('click', () => setExpanded(toggle.getAttribute('aria-expanded') === 'false'));
    sidebar.addEventListener('click', event => {
        const link = event.target.closest('a');
        if (link?.hash && link.pathname === window.location.pathname && toggle.offsetWidth) setExpanded(false);
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && !event.defaultPrevented && !document.querySelector('dialog[open]') &&
                toggle.offsetWidth && toggle.getAttribute('aria-expanded') === 'true') {
            setExpanded(false);
            toggle.focus();
        }
    });
})();
