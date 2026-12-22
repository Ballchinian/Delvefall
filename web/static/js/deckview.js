//swaps never reach the server, so this browser's shelf is the only record of them

import { paintChanges, rebuild, addedList, carryList } from "changes";
import { find, patch } from "decks";
import { el, pairCard } from "dom";

(function () {
    var dataEl = document.getElementById("deck-view-data");
    if (!dataEl) return;
    var D = JSON.parse(dataEl.textContent);

    var entry = find(D.did);

    //by name for swaps saved without a card id
    function markSwapped(swaps) {
        var grid = document.querySelector(".deck-card-fold .deck-card-grid");
        if (!grid) return;
        var byOid = {}, byName = {};
        swaps.forEach(function (s) {
            if (s["in"].oracle_id) byOid[s["in"].oracle_id] = s.out.name;
            byName[s["in"].name] = s.out.name;
        });
        Array.prototype.forEach.call(grid.children, function (tile) {
            var name = tile.querySelector(".card-name");
            if (!name) return;
            var had = tile.querySelector(".deck-card-swapped");
            if (had) had.remove();
            var was = byOid[tile.dataset.oid] || byName[name.textContent];
            if (!was) return;
            el("span", "deck-card-swapped", name.parentNode, "*").title =
                "swapped in for " + was;
        });
    }

    //the server drew the list as posted, so the card coming back is drawn from the shelf's copy
    function restoreTile(s) {
        var grid = document.querySelector(".deck-card-fold .deck-card-grid");
        if (!grid) return;
        var tile = null;
        Array.prototype.forEach.call(grid.children, function (t) {
            var n = t.querySelector(".card-name");
            if (!n) return;
            if ((s["in"].oracle_id && t.dataset.oid === s["in"].oracle_id) ||
                n.textContent === s["in"].name) tile = t;
        });
        if (!tile) return;
        var fresh = pairCard(s.out);
        fresh.dataset.oid = s.out.oracle_id || "";
        fresh.setAttribute("role", "listitem");
        //is-over belongs to the position, not the card
        if (tile.classList.contains("is-over")) fresh.classList.add("is-over");
        tile.replaceWith(fresh);
        enhanceCardFrames(grid);
    }

    function revert(i) {
        if (!entry) return;
        restoreTile(entry.swaps[i]);
        entry.swaps.splice(i, 1);
        //from the deck as imported, or the returning card would be missing
        entry.newList = rebuild(entry.text, entry.swaps);
        entry.added = addedList(entry.swaps);
        //only these fields, or a rename made in another tab is undone
        patch(D.did, {swaps: entry.swaps, newList: entry.newList,
                      added: entry.added});
        draw();
    }

    function draw() {
        var swaps = (entry && entry.swaps) || [];
        paintChanges({
            swaps: swaps,
            added: entry ? entry.added : "",
            newList: entry ? entry.newList : "",
            text: entry ? entry.text : D.text,
            goal: entry ? entry.goal : ""
        }, {
            onRevert: entry ? revert : null,
            note: swaps.length
                ? swaps.length + " card" + (swaps.length === 1 ? " has" : "s have")
                  + " been changed since this deck was imported"
                  + (entry && entry.goal ? ", making it " + entry.goal : "") + "."
                : ""
        });
        markSwapped(swaps);
        //the mode rows hold the list as posted
        carryList(entry && entry.newList);
    }

    draw();
})();
