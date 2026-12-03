(function () {
    const form = document.getElementById("duty-raster-form");
    if (!form) return;
    const body = form.querySelector(".raster-table tbody");
    const head = form.querySelector(".raster-table thead tr");
    const slotTotal = form.querySelector("#id_slot-TOTAL_FORMS");
    const taskTotal = form.querySelector("#id_task-TOTAL_FORMS");

    function fromTemplate(selector, index) {
        const holder = document.createElement("template");
        holder.innerHTML = form.querySelector(selector).innerHTML.replaceAll("__prefix__", index);
        return holder.content.firstElementChild;
    }

    function cell(row, column) {
        const td = document.createElement("td");
        td.dataset.column = column;
        const label = document.createElement("label");
        label.className = "raster-cell";
        const box = document.createElement("input");
        box.type = "checkbox";
        box.name = `cell-${row}-${column}`;
        box.checked = true;
        box.setAttribute("aria-label", `Dienst in Zeitraum ${row + 1}, Spalte ${column + 1}`);
        label.append(box);
        td.append(label);
        return td;
    }

    function addSlot() {
        const index = Number(slotTotal.value);
        const row = document.createElement("tr");
        row.dataset.row = index;
        row.append(fromTemplate("[data-slot-template]", index));
        for (let column = 0; column < Number(taskTotal.value); column++) row.append(cell(index, column));
        body.append(row);
        slotTotal.value = index + 1;
        return row;
    }

    function addTask() {
        const index = Number(taskTotal.value);
        const header = fromTemplate("[data-task-template]", index);
        head.append(header);
        for (const row of body.rows) row.append(cell(Number(row.dataset.row), index));
        taskTotal.value = index + 1;
        return header;
    }

    // Entfernte Zeilen und Spalten bleiben sichtbar, aber abgeblendet.
    function mark() {
        for (const row of body.rows) {
            row.classList.toggle("raster-removed", row.querySelector('[name$="-remove"]').checked);
        }
        for (const header of head.querySelectorAll(".raster-task")) {
            const removed = header.querySelector('[name$="-remove"]').checked;
            for (const part of form.querySelectorAll(`.raster-table [data-column="${header.dataset.column}"]`)) {
                part.classList.toggle("raster-removed", removed);
            }
        }
    }

    function minutes(value) {
        const [hours, rest] = value.split(":").map(Number);
        return hours * 60 + rest;
    }

    function clock(value) {
        return [Math.floor(value / 60), value % 60].map(part => String(part).padStart(2, "0")).join(":");
    }

    function split() {
        const message = form.querySelector("[data-split-message]");
        const start = form.querySelector("[data-split-start]").value;
        const end = form.querySelector("[data-split-end]").value;
        const length = Math.round(Number(form.querySelector("[data-split-hours]").value) * 60);
        if (!start || !end || minutes(start) >= minutes(end) || !(length >= 15)) {
            message.textContent = "Bitte Beginn, ein späteres Ende und mindestens 0,25 Stunden angeben.";
            return;
        }
        const times = [];
        for (let at = minutes(start); at < minutes(end); at += length) {
            times.push([clock(at), clock(Math.min(at + length, minutes(end)))]);
        }
        while (body.rows.length < times.length) addSlot();
        [...body.rows].forEach((row, index) => {
            row.querySelector('[name$="-remove"]').checked = index >= times.length;
            if (index < times.length) {
                row.querySelector('[name$="-start_time"]').value = times[index][0];
                row.querySelector('[name$="-end_time"]').value = times[index][1];
            }
        });
        mark();
        message.textContent = `${times.length} Zeiträume übernommen. Noch nicht gespeichert.`;
    }

    form.querySelector("[data-add-slot]").addEventListener("click", () => {
        addSlot().querySelector('input[type="time"]').focus();
    });
    form.querySelector("[data-add-task]").addEventListener("click", () => {
        addTask().querySelector('input[type="text"]').focus();
    });
    form.querySelector("[data-split]").addEventListener("click", split);
    form.addEventListener("change", mark);

    const slots = body.querySelectorAll('[name$="-start_time"]');
    const ends = body.querySelectorAll('[name$="-end_time"]');
    if (slots.length) {
        form.querySelector("[data-split-start]").value = slots[0].value;
        form.querySelector("[data-split-end]").value = ends[ends.length - 1].value;
    }
    for (const part of form.querySelectorAll("[data-raster-script]")) part.hidden = false;
    mark();
})();
