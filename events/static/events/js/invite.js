// Die Marke des Einladungslinks steht hinter „#“ und erreicht den Server erst
// durch diese Seite - so landet sie in keinem Protokoll.
(() => {
    const form = document.getElementById("invite-form");
    const token = window.location.hash.slice(1);
    if (!form || !token) return;
    document.getElementById("invite-token").value = token;
    // Aus der Adresszeile nehmen, damit sie nicht beim Teilen mitwandert.
    window.history.replaceState(null, "", window.location.pathname);
    document.getElementById("invite-open").hidden = false;
    document.getElementById("invite-incomplete").hidden = true;
    form.submit();
})();
