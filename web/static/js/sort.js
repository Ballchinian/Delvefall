//WCAG 3.2.2: waits for Apply, because arrow keys fire change on every step
export function wireSort(bar) {
    var field = bar.querySelector('select[name="sort"]');
    var dir = bar.querySelector('select[name="dir"]');
    var applies = bar.querySelectorAll(".filter-actions button, .adv-apply");
    if (!field || !window.SORT_DIRS) return;

    function chosen() {
        return field.value + (dir.disabled ? "" : ":" + dir.value);
    }

    var applied = chosen();

    function cue() {
        applies.forEach(function (apply) {
            apply.classList.toggle("is-waiting", chosen() !== applied);
        });
    }

    field.addEventListener("change", function () {
        var spec = window.SORT_DIRS[field.value] || {};
        //disabled too, so it is not sent
        dir.hidden = dir.disabled = !spec.asc;
        if (spec.asc) {
            dir.options[0].textContent = spec.asc[1];
            dir.options[1].textContent = spec.desc[1];
            dir.value = spec["default"] || "desc";
        }
        cue();
    });
    dir.addEventListener("change", cue);
}
