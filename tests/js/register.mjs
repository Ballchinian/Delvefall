//only what the tested functions touch. a test that needs a real dom belongs in a browser

import { register } from "node:module";

register("./resolve.mjs", import.meta.url);

class MemoryStorage {
    constructor() {
        this.map = new Map();
    }
    getItem(k) {
        return this.map.has(k) ? this.map.get(k) : null;
    }
    setItem(k, v) {
        this.map.set(k, String(v));
    }
    removeItem(k) {
        this.map.delete(k);
    }
    clear() {
        this.map.clear();
    }
}

globalThis.MemoryStorage = MemoryStorage;
globalThis.localStorage = new MemoryStorage();

//card-frames.js is a classic script, so these are globals
globalThis.manaFill = function () {};
globalThis.enhanceCardFrames = function () {};
