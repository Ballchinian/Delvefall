export function wireReports(opts) {
    var bar = document.getElementById("report-bar");
    if (!bar) return null;
    var title = document.getElementById("report-title");
    var pick = document.getElementById("report-pick");
    var input = document.getElementById("report-input");
    var reason = document.getElementById("report-reason");
    var msg = document.getElementById("report-msg");
    var suggest = document.getElementById("report-suggest");
    var tagPick = document.getElementById("report-tag-pick");
    var kind = "";
    var opener = null;
    var flagged = null;

    function open(want, flag) {
        if (flagged) flagged.el.classList.remove("flagged");
        opener = document.activeElement;
        kind = want;
        flagged = flag || null;
        if (kind === "tag") {
            title.textContent = "Which tag is on the wrong line? Whether it should be there or shouldn't is worked out from where it sits now, so just pick it.";
            reason.placeholder = "(optional) which line does it really belong to?";
        } else if (flagged) {
            flagged.el.classList.add("flagged");
            title.textContent = 'You flagged "' + flagged.name + '" as a bad match. Please put a small description about why it\'s bad.';
            reason.placeholder = "why is it a bad match?";
        } else {
            title.textContent = "Which card should be here? It gets checked against your filters first, and only real gaps reach the log.";
            reason.placeholder = "(optional) anything else worth knowing?";
        }
        if (pick) pick.hidden = (kind !== "missing");
        if (tagPick) tagPick.hidden = (kind !== "tag");
        bar.hidden = false;
        msg.hidden = true;
        if (input) input.value = "";
        reason.value = "";
        bar.scrollIntoView({behavior: "smooth", block: "nearest"});
        if (kind === "missing" && input) input.focus();
        else if (kind === "tag" && tagPick) tagPick.focus();
        else reason.focus();
    }

    function close() {
        if (flagged) flagged.el.classList.remove("flagged");
        flagged = null;
        kind = "";
        bar.hidden = true;
        if (suggest) suggest.style.display = "none";
        if (opener) opener.focus({preventScroll: true});
    }

    //captured, so an open suggestion list still gets the first escape
    bar.addEventListener("keydown", function (e) {
        if (e.key !== "Escape" || (suggest && suggest.style.display === "block")) return;
        close();
    }, true);

    function say(text, good) {
        msg.textContent = text;
        msg.className = good ? "good" : "bad";
        msg.hidden = false;
    }

    //from the chips on screen, so no tag can be named that is not showing
    function fillTags(root) {
        if (!tagPick) return;
        tagPick.innerHTML = "";
        (root || document).querySelectorAll(".tag-chip").forEach(function (chip) {
            var o = document.createElement("option");
            var state = chip.dataset.state;
            o.value = chip.dataset.tag;
            o.textContent = chip.dataset.tag + (state === "aside" ? " (set aside)"
                : state === "kept" ? " (put back by you)"
                : state === "off" ? " (switched off)" : " (kept)");
            tagPick.appendChild(o);
        });
    }

    document.getElementById("report-cancel").onclick = close;

    //one at a time, because this writes a row. set after the checks, so a rejected press can be retried
    var sending = false;

    document.getElementById("report-send").onclick = function () {
        if (sending) {
            return;
        }
        var body = {kind: kind, reason: reason.value.trim()};
        if (kind === "misplaced") {
            if (!body.reason) return say("Say a few words about why it's a bad match first.", false);
            body.got_id = flagged.id;
        } else if (kind === "tag") {
            body.tag = tagPick ? tagPick.value : "";
            if (!body.tag) return say("Pick which tag looks wrong first.", false);
        } else {
            body.expected = input ? input.value.trim() : "";
            if (!body.expected) return say("Type a card name first.", false);
        }
        sending = true;
        fetch("/feedback?" + opts.query(), {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(body)
        })
            .then(function (r) { return r.json(); })
            .then(function (d) { say(d.msg, d.ok); })
            .catch(function () { say("Something went wrong sending that, sorry.", false); })
            .finally(function () { sending = false; });
    };

    //on the grid, so cards added later are covered
    if (opts.grid) {
        opts.grid.addEventListener("click", function (e) {
            var btn = e.target.closest(".report-flag");
            if (btn) {
                open("misplaced", {id: btn.dataset.id, name: btn.dataset.name,
                                   el: btn.closest(".result")});
            }
        });
    }

    return {open: open, close: close, fillTags: fillTags};
}
