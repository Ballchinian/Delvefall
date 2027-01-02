import { el, cardLink } from "dom";
import { read, drop, patch, clear, full, KEEP } from "decks";

(function () {
    var box = document.getElementById("deck-recent");
    var list = document.getElementById("deck-recent-list");
    if (!box || !list) return;

    function open(d) {
        //newList first, or a session's swaps come back undone
        document.getElementById("deck-recent-list-field").value = d.newList || d.text;
        document.getElementById("deck-recent-did-field").value = d.id;
        //the name and the commander are separate: "Budget Krenko" is not a card
        document.getElementById("deck-recent-name-field").value = d.label || "";
        document.getElementById("deck-recent-commander-field").value = d.commander || "";
        document.getElementById("deck-recent-form").submit();
    }

    function changes(li, d) {
        var swaps = d.swaps || [];
        var n = swaps.length;
        if (!n) {
            el("span", "ui-quiet-text deck-recent-meta", li, "unchanged");
            return;
        }
        var fold = el("details", "deck-recent-changes", li);
        el("summary", "ui-quiet-text deck-recent-meta", fold,
           n + (n === 1 ? " change" : " changes"));
        var rows = el("ol", "deck-recent-swaps", fold);
        swaps.forEach(function (s) {
            //localStorage can be edited by hand, so one bad swap only loses its own row
            if (!s || !s.out || !s["in"]) return;
            var row = el("li", "deck-recent-swap", rows);
            row.appendChild(cardLink(s.out.name, "swap-made-out"));
            el("span", "swap-made-arrow", row, "→");
            row.appendChild(cardLink(s["in"].name, "swap-made-in"));
        });
    }

    function opener(d, li) {
        var btn = el("button", "ui-button deck-recent-open", li,
                     d.label || (d.count ? d.count + " cards" : "Unnamed deck"));
        btn.type = "button";
        btn.dataset.variant = "link";
        btn.addEventListener("click", function () { open(d); });
        return btn;
    }

    //the icons repeat on every row, so the label names the deck
    function relabel(li, d) {
        var name = d.label || "this deck";
        li.querySelectorAll(".deck-recent-tool").forEach(function (t) {
            t.setAttribute("aria-label",
                (t.classList.contains("deck-recent-drop") ? "forget " : "rename ") + name);
        });
    }

    //only this row is redrawn: a full redraw deletes the button being clicked on another row
    function rename(li, d) {
        var was = li.querySelector(".deck-recent-open");
        if (!was) return;
        //every letter is already saved, so escape puts the old name back
        var before = d.label || "";

        var field = document.createElement("input");
        field.type = "text";
        field.className = "deck-recent-name";
        field.value = before;
        field.placeholder = "Call this deck";
        field.setAttribute("aria-label", "the name of this deck");
        was.replaceWith(field);
        field.focus();
        field.select();

        function done() {
            field.remove();
            li.prepend(opener(d, li));
            relabel(li, d);
        }

        field.addEventListener("input", function () {
            d.label = field.value.trim();
            patch(d.id, {label: d.label});
        });
        field.addEventListener("blur", done);
        field.addEventListener("keydown", function (e) {
            if (e.key === "Enter") field.blur();
            if (e.key === "Escape") {
                d.label = before;
                patch(d.id, {label: before});
                field.blur();
            }
        });
    }

    function draw() {
        var decks = read();
        list.innerHTML = "";
        box.hidden = !decks.length;
        say(decks.length);
        if (!decks.length) return;

        decks.forEach(function (d) {
            var li = el("li", "list-row deck-recent-row", list);
            opener(d, li);
            changes(li, d);

            var tools = el("span", "deck-recent-tools", li);

            var ren = el("button", "ui-button deck-recent-tool", tools, "✎");
            ren.type = "button";
            ren.dataset.variant = "quiet";
            ren.dataset.size = "extra-small";
            ren.title = "rename this deck";
            ren.addEventListener("click", function () { rename(li, d); });

            var del = el("button", "ui-button deck-recent-tool deck-recent-drop", tools, "×");
            del.type = "button";
            del.dataset.variant = "quiet";
            del.dataset.size = "extra-small";
            del.title = "forget this deck";
            del.addEventListener("click", function () {
                //by id: two rows may hold the same cards, and another tab may have changed the shelf
                drop(d.id);
                draw();
            });

            relabel(li, d);
        });
    }

    var room = document.getElementById("deck-recent-room");

    function say(n) {
        if (!room) return;
        room.textContent = n >= KEEP
            ? "This is full at " + KEEP + " decks. Forget one to make room for the next."
            : n + " of " + KEEP + " saved.";
    }

    draw();

    document.getElementById("deck-recent-clear").addEventListener("click", function () {
        //asks first, because these decks are stored nowhere else
        var n = read().length;
        if (n && !confirm("Forget all " + n + " saved deck" + (n === 1 ? "" : "s") +
                          "? They are only in this browser, so this cannot be undone.")) {
            return;
        }
        clear();
        draw();
    });
})();

//refused before the deck is read, because reading one saves it
(function () {
    var note = document.getElementById("deck-full");
    if (!note) return;

    document.querySelectorAll(".deck-import, .deck-paste").forEach(function (form) {
        form.addEventListener("submit", function (e) {
            if (!full()) return;
            e.preventDefault();
            note.hidden = false;
            note.scrollIntoView({block: "nearest", behavior: "smooth"});
        });
    });
})();
