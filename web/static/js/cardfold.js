//every card is already in the page: a pasted deck has no url to fetch more from
(function () {
    var folds = document.querySelectorAll(".deck-card-fold");
    if (!folds.length) return;

    folds.forEach(function (fold) {
        var grid = fold.querySelector(".deck-card-grid");
        var more = fold.querySelector(".deck-card-more");
        if (!grid || !more) return;

        var step = parseInt(grid.dataset.step, 10) || 20;
        var btn = more.querySelector(".deck-card-more-btn");
        var left = more.querySelector(".deck-card-more-left");
        var shown = step;

        //read every time, because both pages replace tiles in the grid
        function tiles() {
            return Array.prototype.slice.call(grid.children);
        }

        function paint() {
            var cards = tiles();
            cards.forEach(function (card, i) {
                card.classList.toggle("is-over", i >= shown);
            });
            var rest = cards.length - shown;
            more.hidden = rest <= 0;
            if (left) left.textContent = rest > 0 ? rest + " more" : "";
            if (btn) {
                btn.textContent = rest >= step ? "Load " + step + " more"
                                               : "Load the last " + rest;
            }
        }

        btn.addEventListener("click", function () {
            shown = Math.min(shown + step, grid.children.length);
            paint();
            enhanceCardFrames(grid);
        });

        fold.addEventListener("toggle", function () {
            if (fold.open) {
                enhanceCardFrames(grid);
                return;
            }
            if (shown === step) return;
            shown = step;
            paint();
        });

        paint();
    });
})();
