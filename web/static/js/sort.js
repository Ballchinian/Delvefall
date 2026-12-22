//the sort beside Apply, on /search and /custom. window.SORT_DIRS is each field's
//two directions, written by the template.
//
//WCAG 3.2.2: it waits for Apply, because a select fires change on every arrow
//key and submitting there reloads the page mid-choice

export function wireSort(bar) {
    var field = bar.querySelector('select[name="sort"]');
    var dir = bar.querySelector('select[name="dir"]');
    var apply = bar.querySelector(".filter-actions button");
    if (!field || !window.SORT_DIRS) return;

    function chosen() {
        return field.value + (dir.disabled ? "" : ":" + dir.value);
    }

    var applied = chosen();

    function cue() {
        apply.classList.toggle("is-waiting", chosen() !== applied);
    }

    field.addEventListener("change", function () {
        var spec = window.SORT_DIRS[field.value] || {};
        //disabled as well as hidden, so it stays out of what is sent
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
