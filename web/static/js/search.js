import { announce, announceMore, announceResults, el, resultCard } from "dom";
import { wireReports } from "report";
import { hold, holdFilters, keep } from "place";
import { wireSort } from "sort";

//before anything below changes the page height
if (keep()) {
    announceResults();
}

var ANCHOR = window.ANCHOR;
var cardName = window.CARD_NAME;

//the page's address carries the name, and the endpoints take it as q
function withName() {
    var params = new URLSearchParams(window.location.search);
    params.set("q", cardName);
    return params;
}

wireSort(document.querySelector(".filter-bar"));

//kept current while typing, because this is what stops the form submitting
var filterForm = document.querySelector(".filter-bar");
//every pair the server checks
var RANGES = [["pmin", "pmax", "price"], ["mvmin", "mvmax", "mana value"],
              ["smin", "smax", "salt"]];

function checkRanges() {
    RANGES.forEach(function(r) {
        var lo = filterForm.elements[r[0]];
        var hi = filterForm.elements[r[1]];
        if (!lo || !hi) {
            return;
        }
        var a = parseFloat(lo.value);
        var b = parseFloat(hi.value);
        hi.setCustomValidity(!isNaN(a) && !isNaN(b) && a > b
            ? "The highest " + r[2] + " has to be at least the lowest (" + lo.value + "), or nothing can fit between them."
            : "");
    });
}

filterForm.addEventListener("input", checkRanges);
checkRanges();

filterForm.addEventListener("submit", holdFilters);

//a box in a shut panel cannot take focus, so the browser would refuse to submit and say nothing
filterForm.addEventListener("invalid", function(e) {
    var fold = e.target.closest("details");
    if (fold) {
        fold.open = true;
    }
}, true);

function buildResult(r) {
    var card = resultCard(r, cardName, {anchor: ANCHOR, flag: true});
    card.setAttribute("role", "listitem");
    return card;
}

//the depth is never in the url, so a reload is back at the strong matches
var offset = 20;
var band = null;     //null is the strong matches, a number is that band
var btn = document.getElementById("load-more");
//one at a time, or a second click appends the same twenty again
var loading = false;

function loadNext() {
    if (loading) {
        return;
    }
    loading = true;
    var stepping = btn.dataset.next !== undefined;
    var target = stepping ? Number(btn.dataset.next) : band;
    var words = btn.dataset.words;
    var resting = btn.textContent;
    btn.textContent = "Loading...";
    var params = withName();
    params.set("offset", stepping ? 0 : offset);
    if (target !== null) {
        params.set("band", target);
    } else {
        params.delete("band");
    }
    return fetch("/more?" + params.toString())
        .then(function(r) { return r.json(); })
        .then(function(data) {
            var grid = document.querySelector(".card-grid");
            if (stepping) {
                band = target;
                offset = 0;
                if (data.results.length) {
                    el("div", "weak-divider", grid, words).setAttribute("role", "listitem");
                }
            }
            var added = data.results.map(function(r) {
                return grid.appendChild(buildResult(r));
            });
            enhanceCardFrames(grid);
            offset = offset + data.results.length;
            if (data.has_more) {
                delete btn.dataset.next;
                delete btn.dataset.words;
                btn.textContent = "Load 20 more";
            } else if (data.next_band) {
                btn.dataset.next = data.next_band.lo;
                btn.dataset.words = data.next_band.words;
                btn.textContent = "Show " + data.next_band.count + " " + data.next_band.words;
            } else {
                btn.remove();
            }
            announceMore(added, btn);
            return data;
        })
        .catch(function() {
            btn.textContent = resting;
            announce("Couldn't load more cards. Try again.");
            return null;
        })
        .finally(function() {
            loading = false;
        });
}

if (btn) {
    if (btn.dataset.next !== undefined) {
        offset = 0;
    }
    btn.onclick = loadNext;
}

document.querySelectorAll(".oracle-line").forEach(function(el) {
    el.onclick = function() {
        var params = new URLSearchParams(window.location.search);
        var picked = [];
        if (params.get("lines")) {
            picked = params.get("lines").split(",");
        }
        var i = picked.indexOf(el.dataset.idx);
        if (i == -1) {
            picked.push(el.dataset.idx);
        } else {
            picked.splice(i, 1);
        }
        if (picked.length) {
            params.set("lines", picked.join(","));
        } else {
            params.delete("lines");
        }
        //the block, because a pick adds a hint under the line
        hold(".oracle", '.oracle-line[data-idx="' + el.dataset.idx + '"]');
        window.location.search = params.toString();
    };
});

//notags means ignore this tag, yestags means the line picker missed it
document.querySelectorAll(".tag-chip").forEach(function(el) {
    el.onclick = function() {
        var params = new URLSearchParams(window.location.search);
        var state = el.dataset.state;
        var key = (state == "aside" || state == "kept") ? "yestags" : "notags";
        var list = params.get(key) ? params.get(key).split(",") : [];
        var i = list.indexOf(el.dataset.tag);
        if (i == -1) {
            list.push(el.dataset.tag);
        } else {
            list.splice(i, 1);
        }
        if (list.length) {
            params.set(key, list.join(","));
        } else {
            params.delete(key);
        }
        //the picker, because a chip changing state can move to another row
        hold(".tag-picker", '.tag-chip[data-tag="' + el.dataset.tag + '"]');
        window.location.search = params.toString();
    };
});

var reports = wireReports({
    query: function () { return withName().toString(); },
    grid: document.querySelector(".card-grid")
});

document.getElementById("report-missing").onclick = function(e) {
    e.preventDefault();
    reports.open("missing", null);
};

//only there when a line is picked
var reportTagLink = document.getElementById("report-tag");
if (reportTagLink) {
    reportTagLink.onclick = function(e) {
        e.preventDefault();
        reports.open("tag", null);
    };
}

wireSuggest(document.getElementById("report-input"), document.getElementById("report-suggest"),
    function(name) { document.getElementById("report-input").value = name; });

//the card's own name and not what was typed
var recent = [];
try {
    recent = JSON.parse(localStorage.getItem("recent_searches") || "[]");
} catch (e) {}
recent = recent.filter(function(n) { return n != cardName; });
recent.unshift(cardName);
//storage can be off
try {
    localStorage.setItem("recent_searches", JSON.stringify(recent.slice(0, 8)));
} catch (e) {
}
