(function () {
    //everything is in the page: /deck/read is a POST result with no url to fetch from
    var sorts = document.getElementById("deck-sorts");
    var endsNav = document.getElementById("deck-ends");
    var panels = Array.prototype.slice.call(document.querySelectorAll(".deck-metric"));
    if (!panels.length) return;

    var swapEl = document.getElementById("deck-swap-axes");
    var swaps = swapEl ? JSON.parse(swapEl.textContent) : null;
    var swapAxis = document.querySelector('#deck-swap-start select[name="goal"]');

    var ends = {}, shown = {};

    function lists(panel) {
        return [panel.querySelector(".deck-cards"),
                panel.querySelector(".deck-card-grid")].filter(Boolean);
    }

    //a second copy of each list would double the page, and css order does nothing in a multi-column list
    function paint(panel) {
        var end = ends[panel.id], n = shown[panel.id];
        lists(panel).forEach(function (box) {
            var kids = Array.prototype.slice.call(box.children);
            kids.sort(function (a, b) { return (+a.dataset.i) - (+b.dataset.i); });
            if (end === "asc") kids.reverse();
            kids.forEach(function (el, rank) {
                box.appendChild(el);
                el.classList.toggle("is-over", rank >= n);
            });
        });
        var more = panel.querySelector(".deck-card-more");
        if (more) {
            var grid = panel.querySelector(".deck-card-grid");
            var left = (grid ? grid.children.length : 0) - n;
            more.hidden = left <= 0;
            var label = more.querySelector(".deck-card-more-left");
            if (label) label.textContent = left > 0 ? left + " more" : "";
        }
    }

    //.on is only a colour, so pressed says it aloud
    function markEnds(panel) {
        if (!endsNav || panel !== panels[at]) return;
        var end = ends[panel.id] || "desc";
        endsNav.querySelectorAll(".deck-end").forEach(function (b) {
            var mine = b.dataset.end === end;
            b.textContent = b.dataset.end === "asc" ? panel.dataset.labelAsc
                                                    : panel.dataset.label;
            b.classList.toggle("on", mine);
            b.setAttribute("aria-pressed", mine ? "true" : "false");
        });
    }

    function setEnd(panel, end) {
        ends[panel.id] = end;
        panel.querySelectorAll(".deck-reading").forEach(function (r) {
            r.hidden = r.dataset.end !== end;
        });
        markEnds(panel);
        var head = panel.querySelector(".deck-cards-head");
        if (head) head.textContent = end === "asc" ? head.dataset.labelAsc : head.dataset.label;
        paint(panel);
        offer();
    }

    //a panel with no direction leaves the picker as it was
    function offer() {
        if (!swaps || !swapAxis) return;
        var panel = panels[at];
        var end = ends[panel.id] || "desc";
        var reading = panel.querySelector('.deck-reading[data-end="' + end + '"]');
        var link = reading ? reading.querySelector(".deck-board-link a") : null;
        var sortKey = link ? (link.getAttribute("href").split("sort=")[1] || "") : "";
        var s = swaps[sortKey];
        if (!s) return;
        swapAxis.value = s.axis + ":" + s.dir;
        //ways.js writes the row's text from this event
        swapAxis.dispatchEvent(new Event("change", {bubbles: true}));
    }

    var at = 0;
    var host = document.querySelector("[data-opened]");
    var opened = host ? host.dataset.opened : "";
    panels.forEach(function (s, i) { if (s.id === "metric-" + opened) at = i; });

    //visible in the html, so it works without a script
    var money = document.getElementById("deck-money");

    function go(i) {
        at = (i + panels.length) % panels.length;
        panels.forEach(function (s, n) { s.hidden = n !== at; });
        if (money) money.hidden = panels[at].id !== "metric-price";
        if (sorts) sorts.querySelectorAll(".deck-sort").forEach(function (b) {
            var mine = b.dataset.panel === panels[at].id;
            b.classList.toggle("on", mine);
            b.setAttribute("aria-pressed", mine ? "true" : "false");
        });
        markEnds(panels[at]);
        //no scrolling, or the next press misses the button
        offer();
    }

    panels.forEach(function (panel) {
        var namesBox = panel.querySelector(".deck-cards");
        var step = (namesBox && parseInt(namesBox.dataset.step, 10)) || 12;
        shown[panel.id] = step;
        panel.dataset.step = step;
        setEnd(panel, "desc");

        var more = panel.querySelector(".deck-card-more-btn");
        if (more) more.addEventListener("click", function () {
            var have = (panel.querySelector(".deck-card-grid") || {children: []}).children.length;
            shown[panel.id] = Math.min(shown[panel.id] + step, have);
            paint(panel);
            enhanceCardFrames(panel);
        });

        //the names list shares this count and has no control of its own
        var open = panel.querySelector(".deck-card-open");
        if (open) open.addEventListener("toggle", function () {
            if (open.open || shown[panel.id] === step) return;
            shown[panel.id] = step;
            paint(panel);
        });
    });

    if (endsNav) {
        endsNav.querySelectorAll(".deck-end").forEach(function (btn) {
            btn.addEventListener("click", function () {
                var panel = panels[at];
                //twelve cards into one end is not twelve into the other
                shown[panel.id] = parseInt(panel.dataset.step, 10) || 12;
                setEnd(panel, btn.dataset.end);
            });
        });
        endsNav.hidden = false;
    }

    if (sorts && panels.length > 1) {
        sorts.querySelectorAll(".deck-sort").forEach(function (btn) {
            btn.addEventListener("click", function () {
                var to = panels.findIndex(function (p) { return p.id === btn.dataset.panel; });
                if (to > -1) go(to);
            });
        });

        document.addEventListener("keydown", function (e) {
            if (e.ctrlKey || e.metaKey || e.altKey) return;
            var t = e.target;
            if (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable) return;
            if (e.key === "ArrowLeft") { go(at - 1); }
            else if (e.key === "ArrowRight") { go(at + 1); }
            else return;
            e.preventDefault();
        });
        sorts.hidden = false;
    }
    go(at);
})();
