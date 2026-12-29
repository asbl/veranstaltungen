// Knopf zum Anzeigen von Passwörtern und Codes. Ohne Skript bleibt es beim
// gewöhnlichen Passwortfeld.
document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll('input[type="password"]').forEach(function (input) {
    var row = document.createElement("span");
    row.className = "password-row";
    input.parentNode.insertBefore(row, input);
    row.appendChild(input);

    var button = document.createElement("button");
    button.type = "button";
    button.className = "password-toggle";
    button.textContent = "Anzeigen";
    button.setAttribute("aria-pressed", "false");
    button.setAttribute("aria-label", "Eingabe anzeigen");
    button.addEventListener("click", function () {
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      button.textContent = show ? "Verbergen" : "Anzeigen";
      button.setAttribute("aria-pressed", String(show));
    });
    row.appendChild(button);

    // Beim Absenden wieder verdecken, damit der Browser das Feld als Passwort behandelt.
    if (input.form) {
      input.form.addEventListener("submit", function () { input.type = "password"; });
    }
  });
});
