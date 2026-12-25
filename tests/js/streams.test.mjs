import { test } from 'node:test';
import assert from 'node:assert/strict';

import { whileVisible } from '../../illuminate/web/js/streams.js';

// A document that can be hidden and shown, and a log of the opens and closes.
function setup(visibilityState = 'visible') {
  const log = [];
  let listener;
  const doc = { visibilityState, addEventListener: (type, fn) => { assert.equal(type, 'visibilitychange'); listener = fn; } };
  const show = (state) => { doc.visibilityState = state; listener(); };
  const streams = whileVisible(doc, () => { log.push('open'); return () => log.push('close'); });
  return { log, show, streams };
}

test('the streams close while the tab is hidden and open again when it shows', () => {
  const { log, show } = setup();
  show('hidden');
  show('hidden');
  show('visible');
  show('visible');
  assert.deepEqual(log, ['open', 'close', 'open']);
});

test('a tab that loads in the background opens nothing until it shows', () => {
  const { log, show, streams } = setup('hidden');
  streams.restart();
  assert.deepEqual(log, []);
  show('visible');
  assert.deepEqual(log, ['open']);
});

test('restart replaces the open streams, as for another server', () => {
  const { log, streams } = setup();
  streams.restart();
  assert.deepEqual(log, ['open', 'close', 'open']);
});
