//node has no importmap, so these names must match the one in base.html

import { pathToFileURL } from "node:url";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const JS = join(dirname(dirname(dirname(fileURLToPath(import.meta.url)))), "web", "static", "js");

const MAP = {
    dom: "dom.js",
    decks: "decks.js",
    report: "report.js",
    changes: "changes.js",
    place: "place.js",
    sort: "sort.js",
    swapview: "swapview.js",
};

//nothing in web/ marks these as modules, so node has to be told
export function resolve(specifier, context, next) {
    const file = MAP[specifier];
    if (file) {
        return {
            url: pathToFileURL(join(JS, file)).href,
            format: "module",
            shortCircuit: true,
        };
    }
    return next(specifier, context);
}
