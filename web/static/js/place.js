var KEY = "delvefall_place";

//an offset and not a scroll position, because the page comes back a different length
export function hold(sel, control) {
    var node = document.querySelector(sel);
    if (!node) return;
    var used = control ? document.querySelector(control) : null;
    try {
        sessionStorage.setItem(KEY, JSON.stringify({
            path: location.pathname, sel: sel,
            top: node.getBoundingClientRect().top,
            control: control || "",
            ring: !!used && used.matches(":focus-visible")
        }));
    } catch (e) {
        //storage is off, so the reload lands at the top
    }
}

//the filter panel comes back shut, so focus goes to the summary that opens it
export function holdFilters() {
    var at = document.activeElement;
    hold(".filter-bar", at.closest(".adv-filters") ? ".adv-filters summary"
        : at.id === "filter-query" ? "#filter-query" : ".filter-actions button");
}

export function keep() {
    var saved;
    try {
        saved = JSON.parse(sessionStorage.getItem(KEY) || "null");
        //removed even when unused, or a later refresh opens halfway down
        sessionStorage.removeItem(KEY);
    } catch (e) {
        return false;
    }
    if (!saved || saved.path !== location.pathname) return false;
    var node = document.querySelector(saved.sel);
    if (!node) return false;
    window.scrollTo(0, Math.max(0, window.scrollY + node.getBoundingClientRect().top - saved.top));
    var control = saved.control ? document.querySelector(saved.control) : null;
    //no ring for somebody who clicked
    if (control) control.focus({preventScroll: true, focusVisible: saved.ring});
    return true;
}
