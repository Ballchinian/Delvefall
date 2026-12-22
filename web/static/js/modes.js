import { create, find, patch } from "decks";

(function () {
    var input = document.getElementById("deck-lead-input");
    var hits = document.getElementById("deck-lead-hits");
    var two = document.getElementById("deck-lead-two");
    var twoHits = document.getElementById("deck-lead-two-hits");
    var pairBox = document.getElementById("deck-lead-pair");
    var nameInput = document.getElementById("deck-name-input");
    var title = document.getElementById("deck-title");
    var dataEl = document.getElementById("deck-lead-data");
    if (!input || !hits || !dataEl) return;

    //mates come from the server, so the partner rule lives in python only
    var cards = JSON.parse(dataEl.textContent) || [];
    var matesOf = {};
    cards.forEach(function (c) { matesOf[c.name.toLowerCase()] = c.mates || []; });

    function fields(cls) {
        return Array.prototype.slice.call(document.querySelectorAll(cls));
    }

    function label() {
        var typed = nameInput ? nameInput.value.trim() : "";
        if (typed) return typed;
        var lead = input.value.trim();
        var mate = (pairBox && !pairBox.hidden && two) ? two.value.trim() : "";
        return mate ? lead + " + " + mate : lead;
    }

    var lastLead = null;

    function syncPair() {
        if (!pairBox || !two) return;
        var lead = input.value.trim().toLowerCase();
        var mates = matesOf[lead] || [];
        pairBox.hidden = !mates.length;
        twoPick.setList(mates);
        //only when the first answer changed, or this wipes what is being typed
        if (lead === lastLead) return;
        lastLead = lead;
        two.value = mates.length === 1 ? mates[0] : "";
    }

    function sync() {
        syncPair();
        var lead = input.value.trim();
        fields(".deck-commander-field").forEach(function (f) { f.value = lead; });
        fields(".deck-name-field").forEach(function (f) { f.value = label(); });
        if (title) title.textContent = label() || "Your deck";
        if (nameInput) nameInput.placeholder = label() || "Named after the commander";
        document.dispatchEvent(new CustomEvent("deck-named"));
    }

    //"gow" finds Kratos, God of War
    function loose(name, q) {
        var n = name.toLowerCase(), at = 0;
        for (var i = 0; i < q.length; i++) {
            at = n.indexOf(q[i], at);
            if (at === -1) return false;
            at++;
        }
        return true;
    }

    function combo(box, list, clearBtn, seed) {
        var names = seed || [];
        var active = -1;
        box.setAttribute("role", "combobox");
        box.setAttribute("aria-autocomplete", "list");
        box.setAttribute("aria-expanded", "false");
        box.setAttribute("aria-controls", list.id);
        list.setAttribute("role", "listbox");

        function rows() {
            return Array.prototype.slice.call(list.querySelectorAll(".suggestion"));
        }

        function mark() {
            rows().forEach(function (row, i) {
                row.classList.toggle("active", i === active);
                row.setAttribute("aria-selected", i === active ? "true" : "false");
            });
            if (active < 0) box.removeAttribute("aria-activedescendant");
            else box.setAttribute("aria-activedescendant", rows()[active].id);
        }

        function close() {
            list.style.display = "none";
            box.setAttribute("aria-expanded", "false");
            box.removeAttribute("aria-activedescendant");
            active = -1;
        }

        function pick(name) {
            box.value = name;
            sync();
            draw();
        }

        function draw() {
            var q = box.value.trim().toLowerCase();
            list.innerHTML = "";
            active = -1;
            var show = names.filter(function (n) { return !q || loose(n, q); }).slice(0, 8);
            if (show.length === 1 && show[0].toLowerCase() === q) return close();
            show.forEach(function (n, i) {
                var row = document.createElement("div");
                row.className = "suggestion";
                //aria-activedescendant points at an id
                row.id = list.id + "-" + i;
                row.setAttribute("role", "option");
                row.setAttribute("aria-selected", "false");
                row.textContent = n;
                row.addEventListener("mousedown", function (e) {
                    //mousedown and not click, or the blur below closes the list first
                    e.preventDefault();
                    pick(n);
                });
                list.appendChild(row);
            });
            if (!show.length) return close();
            list.style.display = "block";
            box.setAttribute("aria-expanded", "true");
        }

        box.addEventListener("keydown", function (e) {
            if (list.style.display !== "block") return;
            var n = rows().length;
            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                active = e.key === "ArrowDown" ? (active + 1) % n : (active - 1 + n) % n;
                mark();
            } else if (e.key === "Enter" && active >= 0) {
                //with nothing picked, enter still submits the form
                e.preventDefault();
                pick(rows()[active].textContent);
            } else if (e.key === "Escape") {
                close();
            }
        });

        box.addEventListener("input", function () {
            //a typed name counts without picking a row
            sync();
            draw();
        });
        box.addEventListener("focus", draw);
        box.addEventListener("blur", function () {
            //after the mousedown above has run
            setTimeout(close, 120);
        });
        if (clearBtn) clearBtn.addEventListener("click", function () {
            box.value = "";
            sync();
            draw();
            box.focus();
        });

        return {setList: function (l) { names = l; }};
    }

    //built first, because the first sync reaches for it
    var twoPick = (two && twoHits)
        ? combo(two, twoHits, document.getElementById("deck-lead-two-clear"), [])
        : {setList: function () {}};
    combo(input, hits, document.getElementById("deck-lead-clear"),
          cards.map(function (c) { return c.name; }));

    if (nameInput) nameInput.addEventListener("input", sync);
    sync();
})();

(function () {
    //reading a deck saves it, and this page is the only one that creates an entry
    var el = document.getElementById("deck-remember");
    if (!el) return;
    var D = JSON.parse(el.textContent);
    var note = document.getElementById("deck-save-full");

    var did = D.did;

    function fields(cls) {
        return Array.prototype.slice.call(document.querySelectorAll(cls));
    }

    function listNow() {
        var f = document.querySelector('.deck-mode input[name="list"]');
        return f ? f.value : D.text;
    }

    function named() {
        var f = document.querySelector(".deck-name-field");
        return f ? f.value.trim() : "";
    }

    function leader() {
        var f = document.querySelector(".deck-commander-field");
        return f ? f.value.trim() : "";
    }

    //the hub refuses a full shelf earlier. this covers a precon sent straight here
    function refuse() {
        if (note) note.hidden = false;
    }

    function remember() {
        var text = listNow();
        if (!text) return;

        if (!did) {
            did = create({text: text, count: D.count,
                          label: named(), commander: leader()});
            if (!did) return refuse();
            //the entry did not exist when the server drew these
            fields(".deck-did-field").forEach(function (f) { f.value = did; });
            return;
        }

        var entry = find(did);
        //deleted in another tab, and a rename must not bring it back
        if (!entry) return;

        //the count names a deck that has no name
        var change = {label: named(), commander: leader(), count: D.count};
        if (text && text !== entry.text) {
            //once there are swaps, entry.text is the list they were made against and must not move
            if ((entry.swaps || []).length) change.newList = text;
            else change.text = text;
        }
        patch(did, change);
    }

    document.addEventListener("deck-named", remember);

    //matching a missed card changes the list after the name has settled
    document.querySelectorAll(".deck-mode").forEach(function (form) {
        form.addEventListener("submit", remember);
    });

    //sync() fired its event before this listener existed
    remember();
})();
