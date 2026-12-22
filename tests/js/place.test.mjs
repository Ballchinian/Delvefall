//what a reload gives back on /search: the same spot on the page, and the keyboard
//on the control that caused it.
//
//the fakes are the few browser pieces place.js touches, so a reload here is a
//second keep() against the same storage

import test from "node:test";
import assert from "node:assert";

import { hold, keep } from "place";

function page(path, nodes) {
    globalThis.location = {pathname: path};
    globalThis.window = {scrollY: 0, scrollTo() {}};
    globalThis.document = {activeElement: null, querySelector: (sel) => nodes[sel] || null};
}

function control(ring = true) {
    const node = {
        focused: 0,
        getBoundingClientRect: () => ({top: 0}),
        matches: () => ring,
        focus(opts) { node.focused += 1; node.opts = opts; },
    };
    return node;
}

function storage() {
    const kept = {};
    globalThis.sessionStorage = {
        getItem: (k) => (k in kept ? kept[k] : null),
        setItem: (k, v) => { kept[k] = v; },
        removeItem: (k) => { delete kept[k]; },
    };
}


test("a reload puts the keyboard back on the control that caused it", () => {
    storage();
    page("/search", {".bar": control(), "#apply": control()});
    hold(".bar", "#apply");
    const apply = control();
    page("/search", {".bar": control(), "#apply": apply});
    assert.equal(keep(), true);
    assert.equal(apply.focused, 1);
    assert.equal(apply.opts.preventScroll, true, "focusing must not move the page");
});

test("a second reload leaves the keyboard alone", () => {
    storage();
    const apply = control();
    page("/search", {".bar": control(), "#apply": apply});
    hold(".bar", "#apply");
    keep();
    assert.equal(keep(), false);
    assert.equal(apply.focused, 1);
});

test("a different page takes no focus", () => {
    storage();
    const apply = control();
    page("/search", {".bar": control(), "#apply": apply});
    hold(".bar", "#apply");
    page("/custom", {".bar": control(), "#apply": apply});
    assert.equal(keep(), false);
    assert.equal(apply.focused, 0);
});

test("a control that is gone after the reload breaks nothing", () => {
    storage();
    page("/search", {".bar": control(), "#line": control()});
    hold(".bar", "#line");
    page("/search", {".bar": control()});
    assert.equal(keep(), true);
});
