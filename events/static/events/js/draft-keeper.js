// Wer ohne Login eine Frage, Idee oder einen Kommentar absendet, muss sich
// erst einloggen. Der Text bleibt so lange in diesem Tab liegen und steht
// danach wieder im Feld - abgeschickt wird er nur von der Person selbst.
document.addEventListener("DOMContentLoaded", () => {
    const keyFor = (form) => `entwurf:${window.location.pathname}:${form.dataset.draft}`;
    const needsLogin = (form) => (form.getAttribute("action") || "").startsWith("/accounts/login/");
    // Privatmodus oder gesperrter Speicher: dann eben ohne Entwurf.
    const storage = (() => {
        try { return window.sessionStorage; } catch (error) { return null; }
    })();
    if (!storage) return;

    document.addEventListener("submit", (event) => {
        const form = event.target;
        const field = form.matches("form[data-draft]") && form.querySelector("textarea");
        if (field && needsLogin(form) && field.value.trim()) {
            try { storage.setItem(keyFor(form), field.value); } catch (error) { /* voll */ }
        }
    }, true);

    let first = null;
    document.querySelectorAll("form[data-draft]").forEach((form) => {
        const text = storage.getItem(keyFor(form));
        const field = form.querySelector("textarea");
        if (!text || !field) return;
        field.value = text;
        form.hidden = false;
        for (let node = form.parentElement; node; node = node.parentElement) {
            if (node.tagName === "DETAILS") node.open = true;
        }
        // Der Knopf, der das Formular sonst öffnet, ist jetzt überflüssig.
        const toggle = (form.id && document.querySelector(`.comment-toggle[data-target="${form.id}"]`))
            || (form.previousElementSibling && form.previousElementSibling.matches(".comment-toggle")
                ? form.previousElementSibling : null);
        if (toggle) toggle.hidden = true;
        if (!needsLogin(form)) {
            storage.removeItem(keyFor(form));
            const note = document.createElement("p");
            note.className = "draft-note";
            note.setAttribute("role", "status");
            note.textContent = "Dein Text ist noch da – bitte jetzt absenden.";
            form.prepend(note);
            first = first || form;
        }
    });
    if (first) first.scrollIntoView({ block: "center" });
});
