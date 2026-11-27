// Unit-only element doubles: no browser or HTML report is loaded.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(process.argv[2], 'utf8');

function fixture(storage = new Map()) {
  function card(keys) {
    const element = {dataset: {favoriteKeys: JSON.stringify(keys)}, hidden: false};
    const button = {hidden: true, textContent: '', attributes: {},
      classList: {toggle() {}}, setAttribute(key, value) {this.attributes[key] = value;},
      closest(selector) {return selector === '.listing' ? element : button;}};
    element.querySelector = () => button;
    element.querySelectorAll = () => [];
    element.cloneNode = () => card(keys);
    return element;
  }
  const a = card(['https://example.test/a', 'https://example.test/repost-a']);
  const b = card(['https://example.test/b']);
  const grid = {children: [], replaceChildren(...children) {this.children = children;}, append(child) {this.children.push(child);}};
  const note = {textContent: ''};
  const panel = {id: 'favorites', querySelector(selector) {return selector === '.grid' ? grid : note;}};
  const documentEvents = {}, windowEvents = {};
  const scope = {
    originalCards: [a, b], listings: [a, b], panels: [panel], panelCards: new Map([[panel, []]]),
    listingTags: new Map([[a, new Set(['Balcony'])], [b, new Set()]]),
    listingSources: new Map([[a, new Set(['Yad2'])], [b, new Set(['Facebook'])]]),
    listingAreas: new Map([[a, 'Old North'], [b, 'New North']]),
    location: {pathname: '/test-report.html'}, interestStatus: {textContent: ''},
    document: {addEventListener(name, fn) {documentEvents[name] = fn;}, createElement() {return {}; }},
    window: {addEventListener(name, fn) {windowEvents[name] = fn;}},
    localStorage: {getItem(key) {return storage.get(key) ?? null;}, setItem(key, value) {storage.set(key, value);}},
    initializeCard() {}, updateInterest() {}, applyFilters() {}, rememberState() {},
  };
  vm.runInNewContext(source, scope);
  return {a, b, grid, panel, scope, storage, windowEvents,
    click(element) {documentEvents.click({target: element.querySelector('.local-favorite-toggle')});},
    favorites() {return scope.panelCards.get(panel);}};
}

const test = fixture();
test.click(test.a);
assert.equal(test.favorites().length, 1);
const copy = test.favorites()[0];
assert.notEqual(copy, test.a);
assert.equal(copy.querySelector().attributes['aria-pressed'], 'true');
assert.deepEqual([...test.scope.listingSources.get(copy)], ['Yad2']);
assert.equal(test.scope.listingAreas.get(copy), 'Old North');
const key = [...test.storage.keys()][0];
assert.equal(JSON.parse(test.storage.get(key)).length, 2); // Both repost URLs bookmark one apartment.

const reload = fixture(test.storage);
assert.equal(reload.favorites().length, 1); // Persists through regeneration/reload at the same path.
reload.click(reload.favorites()[0]);
assert.equal(reload.favorites().length, 0);
assert.equal(reload.a.querySelector().attributes['aria-pressed'], 'false');
reload.click(reload.a); reload.click(reload.b);
assert.equal(reload.favorites().length, 2);
reload.storage.delete(key);
reload.windowEvents.storage({key});
assert.equal(reload.favorites().length, 0);

const denied = fixture();
denied.scope.localStorage.setItem = () => {throw Error('quota');};
denied.click(denied.a);
assert.equal(denied.favorites().length, 0);
assert.ok(denied.scope.interestStatus.textContent);
console.log('Local favorite lifecycle: OK');
