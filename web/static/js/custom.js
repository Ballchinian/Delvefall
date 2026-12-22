import { announce, announceMore, announceResults, el, resultCard } from "dom";
import { hold, holdFilters, keep } from "place";
import { wireSort } from "sort";

//before anything below changes the page height
if (keep()) {
    announceResults();
}

var form = document.querySelector(".custom-form");
var text = document.getElementById("custom-text");
var nameBox = document.getElementById("custom-name");

//read once: load more asks for page two of the list on screen, not of the form as edited since
var asked = new URLSearchParams(new FormData(form));

//the request itself starts a sleeping service, so it loads while somebody types
var woken = false;

text.addEventListener("focus", function() {
    if (woken) {
        return;
    }
    woken = true;
    //the form's own message covers a service that is not there yet
    fetch("/custom/wake", {method: "POST"}).catch(function() {});
});

var previewName = document.getElementById("preview-name");
var previewRules = document.getElementById("preview-rules");
//past this the server refuses the text anyway
var MAX_LINES = Number(text.dataset.maxLines);

//as views/custom.py folds them. the box itself is left alone, or the caret jumps
function foldSymbols(line) {
    return line.replace(/\{[^{}]+\}/g, function(token) {
        return token.replace(/[a-z]/g, function(c) {
            return c.toUpperCase();
        });
    });
}

function paint() {
    setPicked([]);
    previewName.textContent = nameBox.value.trim();
    previewRules.textContent = "";
    text.value.split("\n").filter(function(line) {
        return line.trim();
    }).slice(0, MAX_LINES).forEach(function(line) {
        manaFill(el("p", "", previewRules), foldSymbols(line));
    });
}

//from the card as drawn, so a second click before the answer asks the same thing again
function picked() {
    return Array.prototype.map.call(previewRules.querySelectorAll(".oracle-line.picked"),
        function(line) {
            return line.dataset.idx;
        });
}

function setPicked(values) {
    Array.prototype.forEach.call(form.querySelectorAll('input[name="lines"]'),
        function(input) {
            input.remove();
        });
    values.forEach(function(value) {
        var input = document.createElement("input");
        input.type = "hidden";
        input.name = "lines";
        input.value = value;
        form.appendChild(input);
    });
}

previewRules.addEventListener("click", function(e) {
    var line = e.target.closest(".oracle-line");
    if (!line) {
        return;
    }
    var idx = line.dataset.idx;
    var on = picked();
    setPicked(on.indexOf(idx) === -1 ? on.concat([idx]) : on.filter(function(value) {
        return value !== idx;
    }));
    hold("#preview-rules", '.oracle-line[data-idx="' + idx + '"]');
    form.requestSubmit();
});

//each submit holds a server thread, up to 90s on a cold start
var go = form.querySelector(".custom-go button");
var goLabel = go.textContent;
var submitting = false;
var waiting = null;

form.addEventListener("submit", function(e) {
    if (submitting) {
        e.preventDefault();
        return;
    }
    submitting = true;
    if ((e.submitter || document.activeElement).closest(".filter-bar") ||
        document.activeElement.closest(".filter-bar")) {
        holdFilters();
    }
    go.disabled = true;
    go.textContent = "Finding the closest cards...";
    if (!waiting) {
        waiting = el("span", "custom-note", go.parentNode,
                     "If the matcher was asleep it takes about ten seconds to wake.");
    }
    waiting.hidden = false;
});

//a page restored from the back-forward cache comes back mid submit
window.addEventListener("pageshow", function(e) {
    if (e.persisted) {
        submitting = false;
        go.disabled = false;
        go.textContent = goLabel;
        if (waiting) {
            waiting.hidden = true;
        }
    }
});

nameBox.addEventListener("input", paint);
text.addEventListener("input", paint);

var bar = form.querySelector(".filter-bar");
if (bar) {
    wireSort(bar);
}

//a box in a shut panel cannot take focus, so the browser would refuse to submit and say nothing
form.addEventListener("invalid", function(e) {
    var fold = e.target.closest("details");
    if (fold) {
        fold.open = true;
    }
}, true);

//posted, because the typed text must never be in a url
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
    var body = new URLSearchParams(asked);
    body.set("offset", stepping ? 0 : offset);
    if (target !== null) {
        body.set("band", target);
    } else {
        body.delete("band");
    }
    return fetch("/custom/more", {method: "POST", body: body})
        .then(function(r) {
            //a 503 is a sleeping model, not the end of the list
            if (!r.ok) {
                throw new Error("the matcher answered " + r.status);
            }
            return r.json();
        })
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
                //no report flag: a typed card is not in the database
                var card = resultCard(r, "", {flag: false});
                card.setAttribute("role", "listitem");
                return grid.appendChild(card);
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
