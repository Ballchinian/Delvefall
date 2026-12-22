import { el, cardLink } from "dom";

export function costNote(h) {
    if (!h || !h.n || h.lo === null || h.lo === undefined) return "";
    return " " + h.n + (h.n === 1 ? " other match was" : " other matches were")
        + " left out for costing outside " + Math.max(0, h.lo) + " to " + h.hi
        + ": what a card does is not what it costs, and the slot has a curve.";
}

export function wirePanel(root, toggle) {
    root.querySelectorAll(".oracle-line").forEach(function (line) {
        line.onclick = function () {
            var idx = line.dataset.idx;
            toggle("lines", idx, '.oracle-line[data-idx="' + idx + '"]');
        };
    });
    //notags means ignore this tag, yestags means the line picker missed it
    root.querySelectorAll(".tag-chip").forEach(function (chip) {
        chip.onclick = function () {
            var state = chip.dataset.state, tag = chip.dataset.tag;
            toggle((state === "aside" || state === "kept") ? "yestags" : "notags", tag,
                   '.tag-chip[data-tag="' + tag + '"]');
        };
    });
}

var SMOOTH = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;

//only when it is off screen, so the cursor stays over the button on a wide one
export function bringUp() {
    var live = document.getElementById("swap-live");
    var node = live.hidden ? document.getElementById("swap-done") : live;
    if (!node) return;
    var top = node.getBoundingClientRect().top;
    if (top >= 0 && top <= window.innerHeight) return;
    window.scrollTo({top: Math.max(0, window.scrollY + top - 12),
                     behavior: SMOOTH ? "smooth" : "auto"});
}

export function paintNothing(cards, heldFor, build) {
    var costly = cards.filter(function (c) {
        var h = heldFor(c);
        return h && h.n;
    }).length;
    var costEl = document.getElementById("swap-nothing-cost");
    if (costEl) {
        costEl.textContent = costly
            ? (costly === 1 ? "One of them has" : costly + " of them have")
              + " matches that do the job at a different mana value, held"
              + " back because a slot has a curve."
            : "";
    }
    var list = document.getElementById("swap-nothing-list");
    var pics = document.getElementById("swap-nothing-cards");
    list.innerHTML = "";
    pics.innerHTML = "";
    cards.forEach(function (c) {
        el("li", "swap-made-row", list).appendChild(cardLink(c.name, "swap-made-out"));
        pics.appendChild(build(c, ""));
    });
    document.getElementById("swap-nothing").hidden = false;
}
