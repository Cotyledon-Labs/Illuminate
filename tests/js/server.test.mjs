import { test } from 'node:test';
import assert from 'node:assert/strict';

import { modelSelectorHtml, selectorHtml, tabsFor } from '../../illuminate/web/js/server.js';

const ALL = ['Overview', 'Tokens', 'Requests', 'Performance', 'Memory', 'Hardware', 'Analysis', 'Settings'];

test('the dropdown appears for two or more servers and marks the selected one', () => {
  assert.equal(selectorHtml([], 'a'), '');
  assert.equal(selectorHtml(undefined, 'a'), '');
  assert.equal(selectorHtml([{ id: 'a', type: 'x' }], 'a'), '');
  const html = selectorHtml([{ id: 'a', type: 'radiance' }, { id: 'b<', type: 'ollama' }], 'b<');
  assert.match(html, /<option value="a">a \(radiance\)/);
  assert.match(html, /<option value="b&lt;" selected>/);
});

test('every server shows the tabs that its capabilities can fill', () => {
  assert.deepEqual(tabsFor(ALL, undefined), ALL); // no server list: everything
  assert.deepEqual(tabsFor(ALL, { type: 'radiance', local: true, capabilities: [] }), ALL); // not probed yet
  const full = { type: 'llamacpp', local: true, capabilities: ['samples', 'requests', 'kv'] };
  assert.deepEqual(tabsFor(ALL, full), ALL);
  assert.deepEqual(tabsFor(ALL, { ...full, capabilities: ['models'] }), ['Overview', 'Hardware', 'Analysis', 'Settings']);
  assert.deepEqual(tabsFor(ALL, { ...full, capabilities: ['samples', 'requests'] }),
    ['Overview', 'Tokens', 'Requests', 'Performance', 'Hardware', 'Analysis', 'Settings']);
  assert.ok(tabsFor(ALL, { ...full, capabilities: ['experts'] }).includes('Memory'));
});

test('Hardware shows only for a server on this host', () => {
  assert.ok(tabsFor(ALL, { type: 'ollama', local: true, capabilities: ['models'] }).includes('Hardware'));
  assert.ok(!tabsFor(ALL, { type: 'ollama', local: false, capabilities: ['models'] }).includes('Hardware'));
});

test('the model menu offers the average and each model, once there are several', () => {
  assert.equal(modelSelectorHtml(undefined, ''), '');
  assert.equal(modelSelectorHtml(['a'], ''), '');
  const html = modelSelectorHtml(['a', 'b<'], 'b<');
  assert.match(html, /<select id="modelSelect"><option value="">All models \(average\)<\/option>/);
  assert.match(html, /<option value="b&lt;" selected>b&lt;<\/option>/);
  assert.match(modelSelectorHtml(['a', 'b'], ''), /<option value="" selected>/);
});
