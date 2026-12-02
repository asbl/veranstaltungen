(function () {
    function attachPickers() {
        for (const field of document.querySelectorAll("[data-optional-accent-color]")) {
            const picker = document.createElement("input");
            picker.type = "color";
            if (picker.type !== "color") continue;
            picker.setAttribute("aria-label", "Akzentfarbe auswählen");

            function updatePicker() {
                let color = field.value.trim();
                if (/^#[0-9a-f]{3}$/i.test(color)) {
                    color = "#" + color.slice(1).split("").map(digit => digit + digit).join("");
                }
                picker.value = /^#[0-9a-f]{6}$/i.test(color) ? color : field.placeholder;
            }

            field.addEventListener("input", updatePicker);
            picker.addEventListener("input", () => { field.value = picker.value; });
            updatePicker();
            field.after(picker);
        }
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", attachPickers);
    } else {
        attachPickers();
    }
})();
