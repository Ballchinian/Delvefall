//a plain script: defer would run it after the inline scripts that call wireSuggest
var suggestBoxes = 0;

function wireSuggest(input, box, pick) {
    var timer;
    var seq = 0;      //answers can arrive out of order, so a stale one is dropped by its number
    var active = -1;

    if (!box.id) {
        box.id = "suggest-" + (++suggestBoxes);
    }
    box.setAttribute("role", "listbox");
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-controls", box.id);

    function hide() {
        box.style.display = "none";
        input.setAttribute("aria-expanded", "false");
        input.removeAttribute("aria-activedescendant");
        active = -1;
    }

    function mark() {
        box.querySelectorAll(".suggestion").forEach(function(el, i) {
            el.classList.toggle("active", i == active);
            el.setAttribute("aria-selected", i == active ? "true" : "false");
        });
        if (active < 0) {
            input.removeAttribute("aria-activedescendant");
        } else {
            input.setAttribute("aria-activedescendant",
                box.querySelectorAll(".suggestion")[active].id);
        }
    }

    input.addEventListener("input", function() {
        clearTimeout(timer);
        var q = input.value.trim();
        if (q.length < 2) {
            hide();
            return;
        }
        timer = setTimeout(function() {
            var mine = ++seq;
            fetch("/suggest?q=" + encodeURIComponent(q))
                .then(function(r) { return r.json(); })
                .then(function(data) {
                    if (mine != seq) {
                        return;
                    }
                    box.innerHTML = "";
                    active = -1;
                    if (data.names.length == 0) {
                        hide();
                        return;
                    }
                    data.names.forEach(function(name, i) {
                        var div = document.createElement("div");
                        div.className = "suggestion";
                        //aria-activedescendant points at an id
                        div.id = box.id + "-" + i;
                        div.setAttribute("role", "option");
                        div.setAttribute("aria-selected", "false");
                        div.textContent = name;
                        div.onclick = function() {
                            hide();
                            pick(name);
                        };
                        box.appendChild(div);
                    });
                    box.style.display = "block";
                    input.setAttribute("aria-expanded", "true");
                })
                .catch(hide);
        }, 150);
    });

    input.addEventListener("keydown", function(e) {
        if (box.style.display != "block") {
            return;
        }
        var n = box.querySelectorAll(".suggestion").length;
        if (e.key == "ArrowDown" || e.key == "ArrowUp") {
            e.preventDefault();
            active = e.key == "ArrowDown" ? (active + 1) % n : (active - 1 + n) % n;
            mark();
        } else if (e.key == "Enter" && active >= 0) {
            e.preventDefault();
            var name = box.querySelectorAll(".suggestion")[active].textContent;
            hide();
            pick(name);
        } else if (e.key == "Escape") {
            hide();
        }
    });

    document.addEventListener("click", function(e) {
        if (!box.contains(e.target) && e.target != input) {
            hide();
        }
    });
}

//real buttons get this from the browser. space is stopped, or the page scrolls
document.addEventListener("keydown", function(e) {
    if (e.key != "Enter" && e.key != " ") {
        return;
    }
    var el = e.target.closest('[role="button"][tabindex]');
    if (!el) {
        return;
    }
    e.preventDefault();
    el.click();
});

//the home page has no nav menu
var navMenu = document.querySelector(".nav-menu");
if (navMenu) {
    document.addEventListener("click", function(e) {
        if (navMenu.open && !navMenu.contains(e.target)) {
            navMenu.open = false;
        }
    });
    document.addEventListener("keydown", function(e) {
        if (e.key == "Escape") {
            navMenu.open = false;
        }
    });
}

var searchInput = document.querySelector(".search-form input");
wireSuggest(searchInput, document.getElementById("suggestions"), function(name) {
    searchInput.value = name;
    document.querySelector(".search-form").submit();
});

function scryfallSearch(name) {
    //an exact name search goes straight to the card
    return "https://scryfall.com/search?q=" + encodeURIComponent('!"' + name + '"');
}

document.addEventListener("click", function(e) {
    if (!e.ctrlKey && !e.metaKey) {
        return;
    }
    var link = e.target.closest("a[data-card], a[data-source]");
    if (!link) {
        return;
    }
    e.preventDefault();
    window.open(link.dataset.source || link.dataset.scryfall
                    || scryfallSearch(link.dataset.card),
                "_blank", "noopener");
});
