//nothing here is sent to the server. decks are found by id only, because names and lists can repeat
export var KEY = "delvefall_recent_decks";

//so the list stays readable. a full shelf refuses a new deck and never drops one
export var KEEP = 10;

//the random part keeps two tabs saving in the same millisecond apart
function newId() {
    return "d" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
}

export function read() {
    var decks;
    try { decks = JSON.parse(localStorage.getItem(KEY)) || []; }
    catch (e) { return []; }
    if (!Array.isArray(decks)) return [];

    //old entries have no id. written back, because an id that changes on each read finds nothing
    var stamped = false;
    decks.forEach(function (d) {
        if (d && !d.id) { d.id = newId(); stamped = true; }
    });
    if (stamped) write(decks);
    return decks;
}

//no limit here: create() refuses, and cutting would lose a deck
export function write(decks) {
    try { localStorage.setItem(KEY, JSON.stringify(decks)); }
    catch (e) {
        //private browsing or a full quota: the site works without a shelf
    }
}

export function full() {
    return read().length >= KEEP;
}

export function find(id) {
    if (!id) return null;
    var got = null;
    read().forEach(function (d) { if (!got && d.id === id) got = d; });
    return got;
}

//always a new deck: two imports of one list may go two ways
export function create(entry) {
    var decks = read();
    if (decks.length >= KEEP) return "";
    entry.id = newId();
    entry.at = Date.now();
    decks.unshift(entry);
    write(decks);
    return entry.id;
}

//reads the shelf again, because another tab may have changed it since
export function patch(id, fields) {
    if (!id) return false;
    var decks = read(), found = false;
    decks.forEach(function (d) {
        if (d.id !== id) return;
        found = true;
        Object.keys(fields).forEach(function (k) { d[k] = fields[k]; });
        d.at = Date.now();
    });
    if (found) write(decks);
    return found;
}

export function drop(id) {
    write(read().filter(function (d) { return d.id !== id; }));
}

export function clear() {
    try { localStorage.removeItem(KEY); }
    catch (e) {
        //storage is off, so there was nothing to clear
    }
}

//a card as the shelf holds it
export function shelfCard(c) {
    return {oracle_id: c.oracle_id, name: c.name, image: c.image,
            image_back: c.image_back || "",
            sideways: !!c.sideways, flip: !!c.flip,
            scryfall_uri: c.scryfall_uri, price: c.price,
            rank: c.rank, salt: c.salt, age: c.age,
            //only the card coming in is measured against another
            price_vs: c.price_vs || "", rank_vs: c.rank_vs || "",
            salt_vs: c.salt_vs || "", age_vs: c.age_vs || ""};
}
