import { announce, el, cardLink, resultCard } from "dom";
import { wireReports } from "report";
import { paintChanges, rebuild, addedList, carryList } from "changes";
import { find, patch } from "decks";
(function () {
    var dataEl = document.getElementById("swap-data");
    if (!dataEl) return;
    var D = JSON.parse(dataEl.textContent);

    if (!D.queue.length) return;

    //only grows: a card swapped in would be offered twice, and one swapped out would be offered back
    var deck = D.deck.slice();

    var entry = find(D.did);

    var swaps = (entry && entry.swaps ? entry.swaps.slice() : []);

    //as imported: the list on this page already has the earlier swaps in it
    var baseList = (entry && entry.text) || D.text;

    //per axis, because another metric is another queue
    var session = (entry && entry.session && entry.session.axis === D.axis &&
                   entry.session.dir === D.dir) ? entry.session : null;

    //fixed when the walk starts, or every visit reorders the cards behind it
    var queue = D.queue;
    if (session && session.order) {
        var byId = {};
        D.queue.forEach(function (c) { byId[c.oracle_id] = c; });
        //the shelf's own objects, so revert() can match them
        swaps.forEach(function (s) {
            if (!byId[s.out.oracle_id]) byId[s.out.oracle_id] = s.out;
        });
        queue = session.order.map(function (id) { return byId[id]; }).filter(Boolean);
    }
    if (!queue.length) return;

    //card ids and not positions, so a card that left shifts nothing
    var index = {};
    queue.forEach(function (c, i) { index[c.oracle_id] = i; });

    var at = 0;

    //where this walk began. never trim `swaps` itself, rebuild() replays them all
    var carried = swaps.length;

    var limit = Math.min(D.batch, queue.length);

    //undefined: not asked. "pending": on its way. []: asked, and nothing does this job
    var cache = {};
    var nothing = [];

    var LOOKAHEAD = 3;

    var $ = function (id) { return document.getElementById(id); };
    var options = $("swap-options"), note = $("swap-note");
    var skipBtn = $("swap-skip"), backBtn = $("swap-back");

    //each step keeps its index, because show() skips cards and at - 1 can be a dead end
    var trail = [];

    //an empty `at` is a walk that finished its batch
    if (session) {
        if (session.carried !== undefined) carried = session.carried;
        limit = Math.min(Math.max(session.limit || 0, D.batch), queue.length);
        at = index[session.at] !== undefined ? index[session.at] : limit;
        trail = (session.trail || []).map(function (t) {
            return {at: index[t.id], took: t.took};
        }).filter(function (t) { return t.at !== undefined; });
        nothing = (session.nothing || []).map(function (id) { return queue[index[id]]; })
                                         .filter(Boolean);
    }

    //the same names /search puts in its url
    var picks = {lines: [], notags: [], yestags: []};

    function clearPicks() {
        picks = {lines: [], notags: [], yestags: []};
    }

    function picked() {
        return !!(picks.lines.length || picks.notags.length || picks.yestags.length);
    }

    //the card and the picks, so narrowing asks a new question
    function keyFor(card) {
        return card.oracle_id + "|" + picks.lines.join(",") + "|" +
            picks.notags.join(",") + "|" + picks.yestags.join(",");
    }

    //html drawn by the server from the partial /search uses
    var panels = {};

    //how many matches were held back for costing the wrong amount
    var held = {};

    function load(i, force) {
        var card = queue[i];
        if (!card) return Promise.resolve();
        var key = i === at ? keyFor(card) : card.oracle_id + "|||";
        if (!force && cache[key] !== undefined) return Promise.resolve();
        cache[key] = "pending";
        return fetch("/deck/swap/cards", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({card: card.oracle_id, deck: deck, colors: D.colors,
                                  axis: D.axis, dir: D.dir,
                                  lines: i === at ? picks.lines : [],
                                  notags: i === at ? picks.notags : [],
                                  yestags: i === at ? picks.yestags : []})
        }).then(function (r) { return r.json(); }).then(function (j) {
            var cards = j.cards || [];
            cache[key] = cards;
            if (j.panel) panels[key] = j.panel;
            held[key] = {n: j.offband || 0, lo: j.mv_lo, hi: j.mv_hi};
            //only the plain question: an empty filtered answer says nothing about the card
            if (!cards.length && key === card.oracle_id + "|||" && nothing.indexOf(card) === -1) {
                nothing.push(card);
                //a dead end is part of the walk
                remember();
            }
            if (i === at) show();
        }).catch(function () {
            //not cached, so coming back tries again
            delete cache[key];
            if (i === at) note.textContent = "Could not reach the card database. Try again in a moment.";
        });
    }

    function prefetch() {
        var n = 0;
        for (var i = at + 1; i < limit && n < LOOKAHEAD; i++) {
            if (cache[queue[i].oracle_id + "|||"] === undefined) { load(i); n++; }
        }
    }

    function show() {
        //silent, because these cards are named together at the end
        while (at < limit) {
            var known = cache[queue[at].oracle_id + "|||"];
            if (Array.isArray(known) && !known.length) { at++; continue; }
            break;
        }
        if (at >= limit) return finish();
        $("swap-at").textContent = at + 1;
        $("swap-live").hidden = false;
        if (backBtn) backBtn.hidden = !trail.length;
        //the loop above can move on without a decision, so the place is saved here too
        remember();

        var card = queue[at];
        var key = keyFor(card);
        var out = $("swap-out-card");
        options.innerHTML = "";

        if (panels[key]) {
            out.innerHTML = panels[key];
            wirePanel(out);
        } else if (!out.querySelector(".searched-card")) {
            out.innerHTML = "";
            out.appendChild(build(card));
        }
        enhanceCardFrames(out);

        var got = offerable(cache[key]);
        if (Array.isArray(got)) {
            render(got, held[key]);
        } else {
            note.textContent = "Looking for replacements…";
            load(at);
        }
        prefetch();
        land();
    }

    //a decision redraws its own button, so focus moves to the next card
    var acted = false, announced = "";
    document.addEventListener("click", function () { acted = true; }, true);

    function land() {
        if (!acted) return;
        var over = $("swap-live").hidden;
        var words = over ? "No more cards in this batch" : "Now replacing " + queue[at].name;
        if (words !== announced) {
            announced = words;
            announce(words);
        }
        var now = document.activeElement;
        if (now && now !== document.body && now.getClientRects().length) return;
        (over ? $("swap-done") : skipBtn).focus({preventScroll: true});
    }

    function wirePanel(root) {
        root.querySelectorAll(".oracle-line").forEach(function (line) {
            line.onclick = function () {
                var idx = line.dataset.idx;
                var i = picks.lines.indexOf(idx);
                if (i === -1) picks.lines.push(idx); else picks.lines.splice(i, 1);
                repick('.oracle-line[data-idx="' + idx + '"]');
            };
        });
        //notags means ignore this tag, yestags means the line picker missed it
        root.querySelectorAll(".tag-chip").forEach(function (chip) {
            chip.onclick = function () {
                var state = chip.dataset.state;
                var key = (state === "aside" || state === "kept") ? "yestags" : "notags";
                var list = picks[key];
                var i = list.indexOf(chip.dataset.tag);
                if (i === -1) list.push(chip.dataset.tag); else list.splice(i, 1);
                repick('.tag-chip[data-tag="' + chip.dataset.tag + '"]');
            };
        });
        //the panel is redrawn on every card, and its handlers go with it
        if (reports) {
            reports.fillTags(root);
            var link = root.querySelector("#report-tag");
            if (link) link.onclick = function (e) {
                e.preventDefault();
                reports.open("tag", null);
            };
        }
    }

    function repick(control) {
        note.textContent = "Looking for replacements…";
        options.innerHTML = "";
        if (moreBtn) moreBtn.hidden = true;
        load(at, true).then(function () {
            show();
            var again = $("swap-out-card").querySelector(control);
            if (again) again.focus({preventScroll: true});
        });
    }

    function build(c, anchorName) {
        return resultCard(c, anchorName, {flag: !!anchorName});
    }

    //this page has no url of its own
    var reports = wireReports({
        grid: options,
        query: function () {
            var p = new URLSearchParams();
            p.set("q", queue[at].name);
            if (picks.lines.length) p.set("lines", picks.lines.join(","));
            if (picks.notags.length) p.set("notags", picks.notags.join(","));
            if (picks.yestags.length) p.set("yestags", picks.yestags.join(","));
            p.set("from", "swap");
            return p.toString();
        }
    });

    var shown = 0;
    var moreBtn = $("swap-options-more");

    function paintOptions(cards) {
        var outName = queue[at].name;
        for (var i = options.children.length; i < Math.min(shown, cards.length); i++) {
            var c = cards[i];
            var card = build(c, outName);
            card.setAttribute("role", "listitem");
            var take_btn = el("button", "swap-take", card, "Swap this in");
            take_btn.type = "button";
            //twelve buttons all read "Swap this in" otherwise
            take_btn.setAttribute("aria-label", "Swap this in, " + c.name + ", replacing "
                                  + outName);
            take_btn.addEventListener("click", (function (pick) {
                return function () { take(pick); };
            })(c));
            options.appendChild(card);
        }
        var left = cards.length - options.children.length;
        if (moreBtn) {
            moreBtn.hidden = left <= 0;
            moreBtn.textContent = left > 0
                ? "Show " + Math.min(D.offer, left) + " more" + (left > D.offer ? "" : " (the last)")
                : "";
        }
        enhanceCardFrames(options);
    }

    function costNote(h) {
        if (!h || !h.n || h.lo === null || h.lo === undefined) return "";
        return " " + h.n + (h.n === 1 ? " other match was" : " other matches were")
            + " left out for costing outside " + Math.max(0, h.lo) + " to " + h.hi
            + ": what a card does is not what it costs, and the slot has a curve.";
    }

    //an answer can predate a later swap, so cards now in the deck are dropped here
    function offerable(cards) {
        if (!Array.isArray(cards)) return cards;
        return cards.filter(function (c) { return deck.indexOf(c.oracle_id) === -1; });
    }

    function render(cards, h) {
        options.innerHTML = "";
        if (!cards.length) {
            //emptied by the pickers is the visitor's own filter, so the walk stays put
            if (!picked()) { at++; return show(); }
            note.textContent = "Nothing matches with those lines and tags."
                + costNote(h) + " Widen it above, or keep the card you have.";
            if (moreBtn) moreBtn.hidden = true;
            return;
        }
        note.textContent = "Pick one to swap it in, or keep the card you have."
            + costNote(h);
        shown = D.offer;
        paintOptions(cards);
    }

    if (moreBtn) moreBtn.addEventListener("click", function () {
        var got = offerable(cache[keyFor(queue[at])]);
        if (!Array.isArray(got)) return;
        shown = Math.min(shown + D.offer, got.length);
        paintOptions(got);
    });

    //only when it is off screen, so the cursor stays over the button on a wide one
    var SMOOTH = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    function bringUp() {
        var live = $("swap-live");
        var node = live.hidden ? $("swap-done") : live;
        if (!node) return;
        var top = node.getBoundingClientRect().top;
        if (top >= 0 && top <= window.innerHeight) return;
        window.scrollTo({top: Math.max(0, window.scrollY + top - 12),
                         behavior: SMOOTH ? "smooth" : "auto"});
    }

    function take(c) {
        //whole cards, because the review has no url to ask for them
        swaps.push({out: queue[at], in: c, match: c.match});
        deck.push(c.oracle_id);
        trail.push({at: at, took: true});
        at++;
        clearPicks();
        show();
        bringUp();
    }

    function back() {
        if (!trail.length) return;
        var step = trail.pop();
        if (step.took) {
            //both lists are in order, so the last swap is the one being undone
            var s = swaps.pop();
            var at_in = deck.indexOf(s["in"].oracle_id);
            if (at_in > -1) deck.splice(at_in, 1);
        }
        at = step.at;
        clearPicks();
        $("swap-done").hidden = true;
        $("swap-live").hidden = false;
        show();
        bringUp();
    }

    //the queue keeps its order: putting the card back in it would move everything after
    function revert(i) {
        var s = swaps[i];
        var at_in = deck.indexOf(s["in"].oracle_id);
        if (at_in > -1) deck.splice(at_in, 1);
        swaps.splice(i, 1);
        //undoing an earlier swap shortens the part this walk starts after
        if (i < carried) carried--;
        //by card, because nothing keeps the two orders the same
        for (var t = 0; t < trail.length; t++) {
            if (trail[t].took && queue[trail[t].at] === s.out) {
                trail[t].took = false;
                break;
            }
        }
        finish();
    }

    skipBtn.addEventListener("click", function () {
        trail.push({at: at, took: false});
        at++;
        clearPicks();
        show();
        bringUp();
    });
    if (backBtn) backBtn.addEventListener("click", back);

    var restartBtn = $("swap-restart");

    function markPlace() {
        if (restartBtn) restartBtn.hidden = !(at || trail.length);
    }

    if (restartBtn) restartBtn.addEventListener("click", function () {
        if (!window.confirm("Start again from the worst card?\n\nEvery swap you have "
                            + "already made stays in the deck. What is forgotten is your "
                            + "place in the walk, so the cards you kept get offered "
                            + "again.")) return;
        //the queue as the deck stands now, swaps included
        queue = D.queue;
        index = {};
        queue.forEach(function (c, i) { index[c.oracle_id] = i; });
        trail = [];
        nothing = [];
        cache = {};
        at = 0;
        carried = swaps.length;
        limit = Math.min(D.batch, queue.length);
        $("swap-checked").textContent = limit;
        $("swap-done").hidden = true;
        $("swap-nothing").hidden = true;
        $("swap-more").hidden = true;
        $("swap-live").hidden = false;
        clearPicks();
        remember();
        show();
        bringUp();
    });

    $("swap-keep-going").addEventListener("click", function () {
        limit = Math.min(limit + D.batch, queue.length);
        $("swap-checked").textContent = limit;
        $("swap-more").hidden = true;
        $("swap-done").hidden = true;
        $("swap-nothing").hidden = true;
        $("swap-live").hidden = false;
        show();
    });

    //bound once: finish() runs per batch and would stack a listener each time
    $("swap-nothing-box").addEventListener("toggle", function () {
        if (this.open) enhanceCardFrames(this);
    });

    function finish() {
        var more_left = queue.length - limit;
        if (more_left > 0) {
            $("swap-more-left").textContent = Math.min(D.batch, more_left);
            $("swap-more").hidden = false;
        } else {
            $("swap-more").hidden = true;
        }
        $("swap-at").textContent = Math.min(at, limit);
        $("swap-live").hidden = true;
        var done = $("swap-done");
        done.hidden = false;

        if (nothing.length) {
            var costly = nothing.filter(function (c) {
                var h = held[c.oracle_id + "|||"];
                return h && h.n;
            }).length;
            var costEl = $("swap-nothing-cost");
            if (costEl) {
                costEl.textContent = costly
                    ? (costly === 1 ? "One of them has" : costly + " of them have")
                      + " matches that do the job at a different mana value, held"
                      + " back because a slot has a curve."
                    : "";
            }
            var box = $("swap-nothing"), list = $("swap-nothing-list");
            var pics = $("swap-nothing-cards");
            list.innerHTML = "";
            pics.innerHTML = "";
            nothing.forEach(function (c) {
                el("li", "swap-made-row", list).appendChild(cardLink(c.name, "swap-made-out"));
                pics.appendChild(build(c, ""));
            });
            box.hidden = false;
        }

        //from the deck as imported, or the earlier swaps are applied twice
        var built = rebuild(baseList, swaps);
        var mine = swaps.slice(carried);
        paintChanges({swaps: mine, added: addedList(mine),
                      newList: built, text: D.text, goal: D.goal},
                     {draw: build,
                      //back to an index in the full list
                      onRevert: function (i) { revert(i + carried); }});

        //a deck not on the shelf has no other copy of its list
        if (!entry) {
            var listBox = $("deck-list-box");
            if (listBox) listBox.hidden = false;
        }

        //every form still holds the list as posted
        carryList(built);

        remember();
        land();
    }

    function keep(c) {
        //only the card coming in is measured against another
        return {oracle_id: c.oracle_id, name: c.name, image: c.image,
                image_back: c.image_back || "",
                sideways: !!c.sideways, flip: !!c.flip,
                scryfall_uri: c.scryfall_uri, price: c.price,
                rank: c.rank, salt: c.salt, age: c.age,
                price_vs: c.price_vs || "", rank_vs: c.rank_vs || "",
                salt_vs: c.salt_vs || "", age_vs: c.age_vs || ""};
    }

    //on every decision, or leaving midway loses the swaps
    function remember() {
        var built = rebuild(baseList, swaps);
        //not on the shelf: a precon, or deleted in another tab
        carryList(built);
        markPlace();
        if (!entry) return;
        patch(D.did, {
            swaps: swaps.map(function (s) {
                return {out: keep(s.out), "in": keep(s["in"])};
            }),
            goal: D.goal,
            newList: built,
            added: addedList(swaps),
            //ids, because a position means nothing once the order changes
            session: {
                axis: D.axis, dir: D.dir, limit: limit, carried: carried,
                order: queue.map(function (c) { return c.oracle_id; }),
                //empty means the batch is finished
                at: queue[at] ? queue[at].oracle_id : "",
                trail: trail.map(function (t) {
                    return {id: queue[t.at].oracle_id, took: t.took};
                }),
                nothing: nothing.map(function (c) { return c.oracle_id; })
            }
        });
    }

    //a resumed walk can open past the first batch
    $("swap-checked").textContent = limit;
    markPlace();
    show();
    $("swap-loading").hidden = true;
})();
