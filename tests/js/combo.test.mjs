import { test } from 'node:test';
import assert from 'node:assert/strict';

import { comboHtml, matches, mountCombo } from '../../illuminate/web/js/combo.js';
import { FakeElement } from './fakes.mjs';

const NAMES = ['config.models.a.prefill-span', 'cpu.governor', 'gpu.2f:00.power_cap_w', 'gpu.32:00.power_cap_w', 'x<y'];

function setup(value = '') {
  const root = new FakeElement();
  const input = new FakeElement({ value });
  const list = new FakeElement({ hidden: true });
  Object.assign(root.children, { '#k': input, '#kList': list });
  const picked = [];
  mountCombo(root, 'k', NAMES, (name) => picked.push(name));
  const key = (name) => { let stopped = false; input.onkeydown({ key: name, preventDefault: () => { stopped = true; } }); return stopped; };
  const type = (text) => { input.value = text; input.oninput(); };
  const listed = () => [...list.innerHTML.matchAll(/<li[^>]*>([^<]*)</g)].map((m) => m[1]);
  return { input, list, picked, key, type, listed };
}

test('every typed word must be in a name', () => {
  assert.deepEqual(matches(NAMES, ' GPU  cap '), ['gpu.2f:00.power_cap_w', 'gpu.32:00.power_cap_w']);
  assert.deepEqual(matches(NAMES, ''), NAMES);
  assert.deepEqual(matches(NAMES, 'gpu governor'), []);
  const bare = comboHtml('k', 'Setting', '', { bare: true, placeholder: 'Search settings' });
  assert.doesNotMatch(bare, /<label/);
  assert.match(bare, /placeholder="Search settings" aria-label="Setting"/);
  assert.match(comboHtml('k', 'Setting', 'x<y'), /type="search"[^>]*value="x&lt;y"[\s\S]*id="kList"[^>]*hidden/);
});

test('the list opens with every name and narrows while typing', () => {
  const { input, list, type, listed } = setup('cpu.governor');
  input.onfocus();
  assert.equal(list.hidden, false);
  assert.equal(listed().length, NAMES.length);
  assert.match(list.innerHTML, /x&lt;y/);
  type('32 power');
  assert.deepEqual(listed(), ['gpu.32:00.power_cap_w']);
  input.onclick();  // already open: what was typed stays filtered
  assert.equal(listed().length, 1);
  type('nothing like it');
  assert.deepEqual(listed(), ['No match']);
});

test('a name is chosen with the keys or the mouse', () => {
  const { input, list, picked, key, type } = setup();
  input.onfocus();
  type('power');
  assert.ok(key('ArrowDown'));
  assert.ok(key('ArrowDown'));  // stops at the last one
  assert.match(list.innerHTML, /class="on" aria-selected="true">gpu\.32/);
  key('ArrowUp');
  key('ArrowDown');
  assert.equal(key('a'), false);
  key('Enter');
  assert.equal(input.value, 'gpu.32:00.power_cap_w');
  assert.equal(list.hidden, true);
  input.onfocus();
  let kept = false;
  list.onmousedown({ preventDefault: () => { kept = true; }, target: { dataset: { i: '1' } } });
  assert.ok(kept);
  list.onmousedown({ preventDefault() {}, target: { dataset: {} } });  // the edge of the list
  assert.deepEqual(picked, ['gpu.32:00.power_cap_w', 'cpu.governor']);
});

test('leaving the field keeps the choice unless the field was emptied', () => {
  const { input, picked, key, type } = setup('cpu.governor');
  input.onfocus();
  type('half typed');
  input.onblur();
  assert.equal(input.value, 'cpu.governor');
  input.onfocus();
  type('gp');
  key('Escape');
  assert.equal(input.value, 'cpu.governor');
  input.onfocus();
  type('nothing like it');
  key('Enter');  // no match: nothing to choose
  input.onblur();
  assert.deepEqual(picked, []);
  input.onfocus();
  type('');
  key('Enter');
  assert.deepEqual(picked, ['']);
  input.onfocus();
  type('cpu');
  key('Enter');
  type('  ');
  input.onblur();
  assert.deepEqual(picked, ['', 'cpu.governor', '']);
  mountCombo(new FakeElement(), 'k', NAMES, () => {});  // not on the page
});

test('a reload does not reset a search that is open', () => {
  const root = new FakeElement();
  const [input, list] = [new FakeElement({ value: '' }), new FakeElement({ hidden: true })];
  Object.assign(root.children, { '#k': input, '#kList': list });
  const picked = [];
  const mount = () => mountCombo(root, 'k', ['alpha', 'beta'], (name) => picked.push(name));
  mount();
  input.onfocus();
  input.value = 'bet';
  input.oninput();
  mount();
  input.onkeydown({ key: 'Enter', preventDefault() {} });
  assert.deepEqual(picked, ['beta']);
});
