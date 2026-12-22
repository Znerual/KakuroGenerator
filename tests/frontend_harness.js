// Loads a static script into a sandbox with a minimal DOM, runs a snippet and
// prints every string that was written as HTML.
const fs = require('fs');
const vm = require('vm');

const [, , scriptPath, snippet] = process.argv;
const written = [];
const elements = {};

function element() {
    let html = '';
    return {
        style: {}, dataset: {}, value: '',
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
        appendChild() {}, addEventListener() {}, removeChild() {}, setAttribute() {},
        insertAdjacentHTML(_, s) { written.push(String(s)); },
        querySelector: () => element(),
        querySelectorAll: () => [],
        getContext: () => ({}),
        set innerHTML(s) { html = String(s); written.push(html); },
        get innerHTML() { return html; },
    };
}

const byKey = key => elements[key] || (elements[key] = element());
const context = {
    console: { log() {}, error() {}, warn() {} },
    document: {
        readyState: 'loading',
        addEventListener() {},
        createElement: () => element(),
        getElementById: byKey,
        querySelector: byKey,
        querySelectorAll: () => [],
    },
    window: { addEventListener() {}, location: { search: '' } },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout() {}, setInterval() {}, clearInterval() {},
    URLSearchParams, Date,
    Chart: class { destroy() {} },
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(scriptPath, 'utf8'), context);
Promise.resolve(vm.runInContext(snippet, context)).then(() => {
    process.stdout.write(JSON.stringify(written));
});
