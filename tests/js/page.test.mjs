import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { RANGES, TABS, pageTitle, rangeLabel } from '../../illuminate/web/js/format.js';
import { morph } from '../../illuminate/web/js/morph.js';

const page = readFileSync(new URL('../../illuminate/web/index.html', import.meta.url), 'utf8');
const css = readFileSync(new URL('../../illuminate/web/css/style.css', import.meta.url), 'utf8');

test('index.html holds the tabs and exact rolling presets, with a local custom range', () => {
  assert.deepEqual([...page.matchAll(/data-tab="([^"]+)"/g)].map((m) => m[1]), TABS);
  assert.deepEqual(TABS.slice(0, 2), ['Overview', 'Tokens']);
  assert.match(page, /id="rangeAll">All time/);
  // Filters holds the engine version choice; the time picker does not repeat it.
  assert.doesNotMatch(page.match(/<dialog id="rangeDialog"[\s\S]*?<\/dialog>/)[0], /<select|Engine version/);
  assert.equal([...page.matchAll(/type="datetime-local"/g)].length, 2);
  const ranges = [...page.matchAll(/data-hours="([^"]+)">([^<]+)</g)];
  assert.deepEqual(ranges.map((m) => m[2].trim()), RANGES.map(rangeLabel));
  assert.deepEqual(ranges.map(m => Number(m[1])), RANGES);
});

test('one top bar holds the brand, tabs, time range, filters, server menu and status', () => {
  const header = page.match(/<header class="topbar">[\s\S]*?<\/header>/)[0];
  // Source order is the order of the one-line layout, for keyboard focus. main.js moves the tabs last in the others.
  const at = ['class="brand"', 'id="tabs"', 'id="ranges"', 'id="filterToggle"', 'id="servers"', 'id="models"', 'id="status"'].map((part) => header.indexOf(part));
  assert.ok(at.every((i) => i >= 0), String(at));
  assert.deepEqual(at, [...at].sort((a, b) => a - b));
  // The panel that Filters opens stays below the bar, and there is no second row of controls.
  assert.doesNotMatch(header, /id="filters"/);
  assert.doesNotMatch(page, /toolbar/);
  const css = readFileSync(new URL('../../illuminate/web/css/style.css', import.meta.url), 'utf8');
  assert.doesNotMatch(css, /\.toolbar/);
});

test('index.html names a description and an icon', () => {
  assert.match(page, /<meta\s+name="description"\s+content="[^"]+"/);
  assert.match(page, /<link rel="icon" href="\/static\/favicon\.svg"/);
});

test('the page keeps the space of its scrollbar, so a longer page does not move the content', () => {
  assert.match(css, /^html \{[^}]*scrollbar-gutter: stable;/m);
});

test('the window title names the tab and the range; Settings has no range', () => {
  assert.equal(pageTitle('Performance', '7d'), 'Illuminate - Performance - 7d');
  assert.equal(pageTitle('Tokens', 'All time'), 'Illuminate - Tokens - All time');
  assert.equal(pageTitle('Settings', '7d'), 'Illuminate - Settings');
});

// The parts of a DOM node that morph uses.
class Node {
  constructor(nodeName, { attrs = {}, children = [], text = '' } = {}) {
    Object.assign(this, { nodeName, nodeType: nodeName === '#text' ? 3 : 1, attrs: { ...attrs }, childNodes: [], text, writes: 0 });
    for (const child of children) this.append(child);
  }
  get attributes() { return Object.entries(this.attrs).map(([name, value]) => ({ name, value })); }
  getAttribute(name) { return this.attrs[name] ?? null; }
  hasAttribute(name) { return name in this.attrs; }
  setAttribute(name, value) { this.attrs[name] = value; this.writes += 1; }
  removeAttribute(name) { delete this.attrs[name]; }
  get nodeValue() { return this.text; }
  set nodeValue(value) { this.text = value; this.writes += 1; }
  insertBefore(child, at) { child.parent = this; this.childNodes.splice(this.childNodes.indexOf(at), 0, child); }
  isEqualNode(other) { return JSON.stringify(this.plain()) === JSON.stringify(other.plain()); }
  plain() { return [this.nodeName, this.attrs, this.text, this.childNodes.map((c) => c.plain())]; }
  append(child) { child.parent?.childNodes.splice(child.parent.childNodes.indexOf(child), 1); child.parent = this; this.childNodes.push(child); }
  remove() { this.parent.childNodes.splice(this.parent.childNodes.indexOf(this), 1); this.parent = null; }
  replaceWith(other) { const list = this.parent.childNodes; list[list.indexOf(this)] = other; other.parent = this.parent; this.parent = null; }
}
const el = (name, attrs, ...children) => new Node(name, { attrs, children });
const text = (value) => new Node('#text', { text: value });

test('morph changes text and attributes in place, so the elements stay', () => {
  const value = text('10');
  const span = el('SPAN', { class: 'a', title: 'old' }, value);
  const root = el('DIV', {}, span);
  morph(root, el('DIV', {}, el('SPAN', { class: 'b' }, text('11'))));
  assert.equal(root.childNodes[0], span);
  assert.equal(span.childNodes[0], value);
  assert.equal(value.text, '11');
  assert.deepEqual(span.attrs, { class: 'b' });
});

test('morph writes nothing when nothing changed', () => {
  const value = text('10');
  const root = el('DIV', { class: 'a' }, value);
  morph(root, el('DIV', { class: 'a' }, text('10')));
  assert.equal(root.writes + value.writes, 0);
});

test('morph adds, drops and replaces children', () => {
  const root = el('UL', {}, el('LI', {}), el('LI', {}));
  morph(root, el('UL', {}, el('P', {}), el('LI', {}), el('LI', {}, text('x'))));
  assert.deepEqual(root.childNodes.map((n) => n.nodeName), ['P', 'LI', 'LI']);
  morph(root, el('UL', {}));
  assert.equal(root.childNodes.length, 0);
});

test('morph replaces a node of another kind', () => {
  const root = el('DIV', {}, text('a'));
  morph(root.childNodes[0], el('B', {}));
  assert.equal(root.childNodes[0].nodeName, 'B');
});

test('morph leaves an opened <details> open', () => {
  const details = el('DETAILS', { open: '' });
  morph(details, el('DETAILS', {}));
  assert.ok(details.hasAttribute('open'));
});

const names = (root) => root.childNodes.map((n) => n.getAttribute('id') ?? n.getAttribute('data-id') ?? n.getAttribute('data-key') ?? n.nodeName);

test('morph keeps the elements around one that comes or goes', () => {
  const [tiles, power] = [el('DIV', { id: 'tiles' }), el('DIV', { id: 'power' })];
  const root = el('MAIN', {}, tiles, power);
  morph(root, el('MAIN', {}, el('DIV', { id: 'tiles' }), el('DIV', { id: 'models' }), el('DIV', { id: 'power' })));
  assert.deepEqual(names(root), ['tiles', 'models', 'power']);
  assert.equal(root.childNodes[2], power);
  morph(root, el('MAIN', {}, el('DIV', { id: 'power' })));
  assert.deepEqual(root.childNodes, [power]);
});

test('morph does not turn one named element into another', () => {
  const old = el('DETAILS', { 'data-id': 'a', open: '' });
  const root = el('DIV', {}, old);
  morph(root, el('DIV', {}, el('DETAILS', { 'data-id': 'b' })));
  assert.deepEqual(names(root), ['b']);
  assert.notEqual(root.childNodes[0], old);
  assert.ok(!root.childNodes[0].hasAttribute('open'));
  morph(root, el('DIV', {}, el('FIGURE', { 'data-key': 'decode' })));
  assert.deepEqual(names(root), ['decode']);
});

test('morph leaves a part that scripts fill, and the size of a drawn canvas', () => {
  const rows = el('SECTION', { id: 'running', 'data-live': '' }, el('TR', {}));
  const canvas = el('CANVAS', { width: '900' });
  const root = el('DIV', {}, rows, canvas);
  morph(root, el('DIV', {}, el('SECTION', { id: 'running', 'data-live': '' }), el('CANVAS', {})));
  assert.equal(rows.childNodes.length, 1);
  assert.equal(canvas.getAttribute('width'), '900');
});

test('morph keeps what the user typed or chose until the data behind it changes', () => {
  const input = Object.assign(el('INPUT', { value: 'a' }), { value: 'typed' });
  const [one, two] = [el('OPTION', { selected: '' }), Object.assign(el('OPTION', {}), { selected: true })];
  const root = el('DIV', {}, input, el('SELECT', {}, one, two));
  const fresh = (value, first) => el('DIV', {}, el('INPUT', { value }), el('SELECT', {}, el('OPTION', first ? { selected: '' } : {}), el('OPTION', first ? {} : { selected: '' })));
  morph(root, fresh('a', true));
  assert.equal(input.value, 'typed');
  assert.equal(one.selected, undefined);
  one.selected = false;
  two.selected = false;
  morph(root, fresh('b', false));
  assert.equal(input.value, 'b');
  assert.equal(two.selected, true);
});

test('morph replaces a drawing as a whole, and only when it changed', () => {
  const drawing = el('svg', {}, el('path', { d: 'M0 0' }));
  const root = el('DIV', {}, drawing);
  morph(root, el('DIV', {}, el('svg', {}, el('path', { d: 'M0 0' }))));
  assert.equal(root.childNodes[0], drawing);
  morph(root, el('DIV', {}, el('svg', {}, el('path', { d: 'M1 1' }))));
  assert.notEqual(root.childNodes[0], drawing);
});

test('morph leaves the field in use alone and updates the rest', () => {
  const doc = {};
  const field = Object.assign(el('SELECT', { title: 'old' }), { ownerDocument: doc });
  const list = el('UL', {}, el('LI', {}));
  const search = Object.assign(el('DIV', { 'data-hold': '' }, list), { ownerDocument: doc, contains: (n) => n === list });
  const value = text('1');
  const root = el('DIV', {}, field, search, value);
  const fresh = () => el('DIV', {}, el('SELECT', { title: 'new' }), el('DIV', { 'data-hold': '' }, el('UL', {})), text('2'));
  doc.activeElement = field;
  morph(root, fresh());
  assert.equal(field.getAttribute('title'), 'old');
  assert.equal(value.text, '2');
  assert.equal(list.childNodes.length, 0); // the focus is elsewhere
  list.append(el('LI', {}));
  doc.activeElement = list;
  morph(root, fresh());
  assert.equal(field.getAttribute('title'), 'new');
  assert.equal(list.childNodes.length, 1);
});
