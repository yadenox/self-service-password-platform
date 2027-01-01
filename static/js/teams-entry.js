(() => {
    const app = globalThis.microsoftTeams?.app;
    const link = document.getElementById('teams-browser-link');
    if (!app || !link) return;

    app.initialize().then(() => {
        function openBrowser(event) {
            if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            app.openLink(link.href).catch(() => {
                link.removeEventListener('click', openBrowser);
                window.open(link.href, '_blank', 'noopener,noreferrer');
            });
        }
        link.addEventListener('click', openBrowser);
    }).catch(() => {
        // Outside Teams, the link uses the browser's normal navigation.
    });
})();
