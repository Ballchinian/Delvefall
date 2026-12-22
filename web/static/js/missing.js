(function () {
    var box = document.getElementById("deck-missing");
    if (!box) return;

    //every form holds its own copy of the list
    function fields() {
        return Array.prototype.slice.call(
            document.querySelectorAll('input[name="list"], textarea[name="list"]'));
    }

    function addLine(name) {
        fields().forEach(function (f) {
            var v = f.value || "";
            f.value = v + (v.slice(-1) === "\n" || !v ? "" : "\n") + "1 " + name;
        });
    }

    box.addEventListener("click", function (e) {
        var btn = e.target.closest(".deck-missing-try");
        if (!btn) return;
        var row = btn.closest(".deck-missing-row");
        var fix = row.querySelector(".deck-missing-fix");
        btn.hidden = true;
        fix.hidden = false;
        var input = row.querySelector(".deck-missing-input");
        var drop = row.querySelector(".deck-missing-drop");
        input.focus();
        input.select();
        wireSuggest(input, drop, function (name) {
            input.value = name;
            take(row, btn.dataset.raw, name);
        });
        //wireSuggest has closed the list by now, so defaultPrevented is the only sign it took the key
        input.addEventListener("keydown", function (e) {
            if (e.key !== "Enter" || e.defaultPrevented) return;
            e.preventDefault();
            take(row, btn.dataset.raw, input.value.trim());
        });
    });

    //one request per row, or a double press adds the card twice
    function take(row, raw, name) {
        if (row.dataset.sending) {
            return;
        }
        row.dataset.sending = "1";
        var said = row.querySelector(".deck-missing-said");
        said.textContent = "adding…";
        fetch("/deck/found", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({raw: raw, name: name})
        }).then(function (r) { return r.json(); }).then(function (j) {
            if (!j.ok) { said.textContent = j.msg || "Couldn't find that one."; return; }
            addLine(j.name);
            row.classList.add("is-fixed");
            row.querySelector(".deck-missing-fix").hidden = true;
            said.textContent = "added " + j.name;
            box.querySelector(".deck-missing-again").hidden = false;
            //modes.js saves the deck from this, so it has to move too
            var mem = document.getElementById("deck-remember");
            if (mem) {
                try {
                    var m = JSON.parse(mem.textContent);
                    m.count = (m.count || 0) + 1;
                    mem.textContent = JSON.stringify(m);
                } catch (e) {}
            }
        }).catch(function () {
            said.textContent = "Couldn't reach the card database. Try again in a moment.";
        }).finally(function () {
            delete row.dataset.sending;
        });
    }

})();
