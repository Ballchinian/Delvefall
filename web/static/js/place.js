//holds your place across a reload. /search reloads on every control it owns,
//because the url IS the search, and a reload costs you your scroll position and
//your place in the tab order.

var KEY = "delvefall_place";

//an OFFSET, not a scroll position: the page comes back a different length.
//takes a landmark selector rather than the control, which can reflow when its
//state changes. `control` is the selector of whatever was used, which takes the
//focus back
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
        //storage off or full. the reload lands at the top, as it always did
    }
}

//the filter panel comes back shut, so a box inside it answers with the summary
//that opens it
export function holdFilters() {
    var at = document.activeElement;
    hold(".filter-bar", at.closest(".adv-filters") ? ".adv-filters summary"
        : at.id === "filter-query" ? "#filter-query" : ".filter-actions button");
}

//true when this page is the answer to a reload hold() was called for
export function keep() {
    var saved;
    try {
        saved = JSON.parse(sessionStorage.getItem(KEY) || "null");
        //read ONCE, used or not: a refresh or a back button is not the reload
        //this was held for, and opening halfway down for no visible reason is
        //worse than opening at the top
        sessionStorage.removeItem(KEY);
    } catch (e) {
        return false;
    }
    if (!saved || saved.path !== location.pathname) return false;
    //landmark gone (different card, panel not drawn this time): stay at the top
    var node = document.querySelector(saved.sel);
    if (!node) return false;
    window.scrollTo(0, Math.max(0, window.scrollY + node.getBoundingClientRect().top - saved.top));
    var control = saved.control ? document.querySelector(saved.control) : null;
    //focusVisible keeps the ring off for somebody who clicked
    if (control) control.focus({preventScroll: true, focusVisible: saved.ring});
    return true;
}
