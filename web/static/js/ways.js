//on the document, because /deck/read rewrites its row
(function () {
    function goLine(sel) {
        var form = sel.closest(".deck-mode");
        var go = form && form.querySelector(".deck-mode-go");
        if (!go) return;
        go.textContent = "Make this deck " + sel.options[sel.selectedIndex].text + " →";
    }

    document.addEventListener("change", function (e) {
        var sel = e.target;
        if (sel.matches && sel.matches('.deck-mode-axis select[name="goal"]')) goLine(sel);
    });
})();
