// Der Versand eines Anmeldecodes dauert ein paar Sekunden. Ein zweites Tippen
// schickte einen zweiten Code und machte den ersten ungültig.
document.addEventListener("submit", function (event) {
  var form = event.target;
  if (!form.matches("form[data-submit-once]")) {
    return;
  }
  if (form.dataset.sent) {
    event.preventDefault();
    return;
  }
  form.dataset.sent = "1";
  form.setAttribute("aria-busy", "true");
});
// Zurück-Taste: Die Seite kommt aus dem Cache und muss wieder absendbar sein.
window.addEventListener("pageshow", function () {
  document.querySelectorAll("form[data-submit-once]").forEach(function (form) {
    delete form.dataset.sent;
    form.removeAttribute("aria-busy");
  });
});
