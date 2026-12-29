// Wer ohne Konto auf eine Aktion tippt, soll nach der Anmeldung wieder an
// derselben Stelle stehen: Der Anker des Eintrags wandert ins Rücksprungziel.
(() => {
    const ENTRY = "li[id], tr[id], .games-list-item[id], div[id^='duty-'], section[id]";

    const withAnchor = (url, element) => {
        const target = new URL(url, window.location.href);
        const next = target.searchParams.get("next");
        const entry = element.closest(ENTRY);
        // Nur der Rückweg auf diese Seite bekommt einen Anker.
        if (!target.pathname.startsWith("/accounts/login/") || next !== window.location.pathname || !entry) {
            return null;
        }
        target.searchParams.set("next", `${next}#${entry.id}`);
        return target.pathname + target.search;
    };

    document.addEventListener("submit", (event) => {
        const url = withAnchor(event.target.getAttribute("action") || "", event.target);
        if (url) event.target.setAttribute("action", url);
    }, true);

    document.addEventListener("click", (event) => {
        const link = event.target.closest("a[href]");
        if (!link) return;
        const url = withAnchor(link.getAttribute("href"), link);
        if (url) link.setAttribute("href", url);
    }, true);
})();
