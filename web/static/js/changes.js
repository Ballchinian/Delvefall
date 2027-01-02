import { el, cardLink, pairCard, swapPair, fitText } from "dom";

var $ = function (id) { return document.getElementById(id); };

var SHOW = 12;

var shown = SHOW;

var lastState = null, lastOpts = null;

//the same shapes parse_decklist strips
var LINE_SB = /^\s*SB:\s*/i;
var LINE_COUNT = /^\s*\d+\s*[xX]?\s+/;
var LINE_TRAILERS = /\s*(\([^)]*\)|\[[^\]]*\]|\*[^*]*\*|<[^>]*>)\s*/g;
var LINE_HASH = /\s+#.*$/;

function nameOf(line) {
    return line.replace(LINE_HASH, "").replace(LINE_SB, "").replace(LINE_COUNT, "")
               .replace(LINE_TRAILERS, " ").trim().toLowerCase();
}

//names are swapped inside the original text, so counts, headers and formatting survive
export function rebuild(text, swaps) {
    text = text || "";
    (swaps || []).forEach(function (s) {
        var out = s.out.name, into = s["in"].name;
        var want = out.toLowerCase();
        var lines = text.split("\n");
        var hit = -1;
        //the whole name first: "Fog" is also inside "Fog Bank"
        for (var i = 0; i < lines.length; i++) {
            if (nameOf(lines[i]) === want) { hit = i; break; }
        }
        //a guess, for a face name or a line shape nameOf cannot read
        if (hit === -1) {
            for (i = 0; i < lines.length; i++) {
                if (lines[i].toLowerCase().indexOf(want) !== -1) { hit = i; break; }
            }
        }
        if (hit === -1) {
            text += "\n# swap by hand: " + out + " -> " + into;
        } else {
            var re = new RegExp(out.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "i");
            lines[hit] = lines[hit].replace(re, into);
            text = lines.join("\n");
        }
    });
    return text;
}

export function addedList(swaps) {
    return (swaps || []).map(function (s) { return "1 " + s["in"].name; }).join("\n");
}

//a deck has no url, so every form on the page carries it and all of them have to move
export function carryList(text) {
    if (!text) return;
    document.querySelectorAll('input[name="list"], textarea[name="list"]')
        .forEach(function (f) { f.value = text; });
}

function paintMore(total) {
    var more = $("deck-changes-more");
    if (!more) return;
    var left = total - shown;
    more.hidden = left <= 0;
    var label = $("deck-changes-left");
    if (label) label.textContent = left > 0 ? left + " more" : "";
    var btn = $("deck-changes-more-btn");
    if (!btn) return;
    btn.textContent = left >= SHOW ? "Show " + SHOW + " more" : "Show the last " + left;
    if (btn.dataset.wired) return;
    btn.dataset.wired = "1";
    btn.addEventListener("click", function () {
        shown = shown + SHOW;
        paintChanges(lastState, lastOpts);
        var pics = $("deck-changes-pics");
        if (pics && pics.open) enhanceCardFrames(pics);
    });
}

function undo(parent, label, i, fn) {
    var b = el("button", "ui-button swap-undo", parent, label);
    b.dataset.variant = "outline";
    b.dataset.size = "extra-small";
    b.type = "button";
    b.addEventListener("click", function () { fn(i); });
}

//selected either way, because the clipboard api is blocked on http and in some browsers
function wireCopy(btnId, boxId, said) {
    var btn = $(btnId);
    if (!btn || btn.dataset.wired) return;
    btn.dataset.wired = "1";
    btn.addEventListener("click", function () {
        var out = $(boxId);
        out.select();
        navigator.clipboard.writeText(out.value).then(function () {
            btn.textContent = said || "Copied";
        }).catch(function () { btn.textContent = "Press Ctrl+C"; });
    });
}

//state.added is this session's cards on /deck/swap and every added card on /deck/view
export function paintChanges(state, opts) {
    opts = opts || {};
    lastState = state;
    lastOpts = opts;
    var swaps = state.swaps || [];
    shown = Math.max(SHOW, Math.min(shown, swaps.length));

    var box = $("deck-changes");
    if (box) {
        var list = $("deck-changes-list");
        var pairs = $("deck-changes-pairs");
        //a revert changes the index of everything after it
        list.innerHTML = "";
        pairs.innerHTML = "";
        $("deck-changes-note").textContent = opts.note || "";
        swaps.forEach(function (s, i) {
            var li = el("li", "list-row", list);
            li.appendChild(cardLink(s.out.name, "swap-made-out"));
            el("span", "swap-made-arrow", li, "→");
            li.appendChild(cardLink(s["in"].name, "swap-made-in"));

            var row = swapPair(pairs, s, opts.draw || pairCard);
            //built and then hidden, because a revert works off a row's index
            if (i >= shown) {
                li.classList.add("is-over");
                row.classList.add("is-over");
            }
            if (opts.onRevert) {
                undo(li, "put it back", i, opts.onRevert);
                undo(row, "Put " + s.out.name + " back", i, opts.onRevert);
            }
        });
        box.hidden = !swaps.length;
        paintMore(swaps.length);
        var pics = $("deck-changes-pics");
        if (pics && !pics.dataset.wired) {
            pics.dataset.wired = "1";
            pics.addEventListener("toggle", function () {
                if (pics.open) enhanceCardFrames(pics);
            });
        }
        if (pics && pics.open) enhanceCardFrames(pics);
    }

    var added = state.added !== undefined ? state.added : addedList(swaps);
    var addedBox = $("deck-added-box");
    if (addedBox) {
        $("deck-added").value = added;
        addedBox.hidden = !added;
        var addedNote = $("deck-added-note");
        if (addedNote && opts.addedNote) addedNote.textContent = opts.addedNote;
        fitText($("deck-added"));
    }

    var listBox = $("deck-list");
    if (listBox) {
        if (state.newList) listBox.value = state.newList;
        //putting the last swap back makes this the imported deck again
        var changed = state.newList && state.text && state.newList !== state.text;
        $("deck-list-note").textContent = changed
            ? "The deck as it stands, with the swaps above applied. Ready to paste back "
              + "wherever it came from."
            : "Every line this deck was read from, ready to paste back wherever it came from.";
        fitText(listBox);
    }

    wireCopy("deck-copy-list", "deck-list", "Copied");
    wireCopy("deck-copy-added", "deck-added", "Copied");
}
