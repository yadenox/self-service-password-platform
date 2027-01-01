(() => {
    const toggle = document.querySelector('[data-console-menu-toggle]');
    if (!toggle) return;
    const navigation = document.getElementById(toggle.getAttribute('aria-controls'));
    if (!navigation) return;
    const compact = window.matchMedia('(max-width: 67rem)');

    function isExpanded() {
        return compact.matches && toggle.getAttribute('aria-expanded') === 'true';
    }

    function setExpanded(expanded) {
        toggle.setAttribute('aria-expanded', String(expanded));
        navigation.dataset.menu = expanded ? 'open' : 'closed';
        if (!expanded) {
            navigation.querySelectorAll('details[open]').forEach(group => { group.open = false; });
        }
    }

    setExpanded(false);
    toggle.hidden = false;
    toggle.addEventListener('click', () => setExpanded(!isExpanded()));
    compact.addEventListener('change', () => {
        const focused = document.activeElement;
        const mobileFocus = compact.matches && navigation.contains(focused);
        const desktopFocus = !compact.matches && focused === toggle;
        setExpanded(false);
        if (mobileFocus) toggle.focus();
        if (desktopFocus) navigation.querySelector('a')?.focus();
    });

    function closeOutside(event) {
        if (isExpanded() && !navigation.contains(event.target) && !toggle.contains(event.target)) {
            setExpanded(false);
        }
    }
    document.addEventListener('pointerdown', closeOutside);
    document.addEventListener('focusin', closeOutside);

    navigation.addEventListener('click', event => {
        const link = event.target.closest('a[href]');
        if (!link?.hash || link.pathname !== location.pathname || link.search !== location.search) return;
        if (isExpanded()) {
            setExpanded(false);
            toggle.focus();
            return;
        }
        const group = link.closest('details');
        if (group) {
            group.open = false;
            group.querySelector('summary')?.focus();
        }
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && !event.defaultPrevented && !document.querySelector('dialog[open]') &&
                isExpanded()) {
            setExpanded(false);
            event.preventDefault();
            toggle.focus();
        }
    });
})();
