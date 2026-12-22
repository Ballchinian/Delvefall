//battles and split cards start upright, so the grid stays even
function enhanceCardFrames(root) {
    root.querySelectorAll(".card-frame").forEach(function(frame) {
        if (frame.dataset.wired) {
            return;
        }
        frame.dataset.wired = "1";
        var sideways = frame.dataset.sideways == "1";
        var flip = frame.dataset.flip == "1";
        var back = frame.dataset.back || "";
        if (!sideways && !flip && !back) {
            return;
        }
        var img = frame.querySelector("img");
        var overlay = document.createElement("div");
        overlay.className = "card-overlay";

        var rot = null;
        if (sideways || flip) {
            rot = document.createElement("button");
            rot.textContent = flip ? "↻ flip" : "↻ rotate";
            rot.onclick = function() {
                frame.classList.toggle(flip ? "flipped" : "sideways");
            };
            overlay.appendChild(rot);
        }

        if (back) {
            var front = img.src;
            var showingBack = false;
            var backImg = null;
            var preload = function() {
                if (!backImg) {
                    backImg = new Image();
                    backImg.src = back;
                }
            };
            frame.addEventListener("mouseenter", preload, { once: true });

            var showFace = function() {
                img.src = showingBack ? back : front;
                frame.classList.remove("flipped");
                frame.classList.remove("sideways");
                if (rot) {
                    rot.style.display = showingBack ? "none" : "";
                }
            };
            var turn = document.createElement("button");
            turn.textContent = "⇄ transform";
            turn.onclick = function() {
                showingBack = !showingBack;
                preload();
                if (showingBack && !backImg.complete) {
                    //swapping to an image still loading shows a blank frame
                    backImg.onload = function() {
                        if (showingBack) {
                            showFace();
                        }
                    };
                } else {
                    showFace();
                }
            };
            overlay.appendChild(turn);
        }

        frame.appendChild(overlay);
    });
}

//dom nodes, so no rules text can become markup. no "{" inside a token: [^}]+ is quadratic on a run of them
function manaFill(el, text) {
    var re = /\{([^{}]+)\}/g;
    var last = 0;
    var m;
    while ((m = re.exec(text)) !== null) {
        var url = (window.MANA_URLS || {})[m[1].replace(/\//g, "")];
        if (!url) {
            continue;
        }
        el.appendChild(document.createTextNode(text.slice(last, m.index)));
        var img = document.createElement("img");
        img.src = url;
        img.alt = m[0];
        img.width = 16;
        img.height = 16;
        el.appendChild(img);
        last = m.index + m[0].length;
    }
    el.appendChild(document.createTextNode(text.slice(last)));
}

//held once: repeated on every tile, these would be a fifth of a precon page
var CARD_TIPS = {
    originality: "originality: one minus how close this card's nearest match anywhere in Magic gets, so a card at 0.30 has something out there 70% like it",
    rank: "play rate: edhrec's rank for how often this card is played in commander, where #1 is the most played card in the format",
    salt: "salt out of about 3, from edhrec's salt survey, where players vote on the cards they least enjoy facing",
    age: "card age: how long ago this card was first printed, counted from its earliest printing, so a reprint does not make an old card new"
};

function fillCardTip(el) {
    if (el && el.dataset.tip && !el.title) {
        el.title = CARD_TIPS[el.dataset.tip] || "";
    }
}

//one event covers the mouse and the first touch
document.addEventListener("pointerover", function(e) {
    fillCardTip(e.target.closest("[data-tip]"));
});

//touch screens show no title tooltips
document.addEventListener("click", function(e) {
    if (window.matchMedia("(hover: hover)").matches) {
        return;
    }
    var open = document.querySelector(".tap-tip");
    var el = e.target.closest(".match-line, .more-lines, .concept-tags, .result-rank, .percent, .price-vs, .rank-vs, .unique-standing");
    //some browsers fire no pointerover on a tap
    fillCardTip(el);
    if (open) {
        var same = open.anchorEl == el;
        open.remove();
        if (same) {
            return;
        }
    }
    if (!el || !el.title || e.target.closest("a, button")) {
        return;
    }
    var tip = document.createElement("div");
    tip.className = "tap-tip";
    tip.textContent = el.title;
    tip.anchorEl = el;
    el.after(tip);
});

document.addEventListener("DOMContentLoaded", function() {
    enhanceCardFrames(document);
});
