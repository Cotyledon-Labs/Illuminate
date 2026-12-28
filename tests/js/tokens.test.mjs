import { test } from 'node:test';
import assert from 'node:assert/strict';
import { render, mount, cost } from '../../illuminate/web/js/tabs/tokens.js';
import * as overview from '../../illuminate/web/js/tabs/overview.js';

const row = { count: 2, input: 1000000, cached: 250000, unknown: 1000, output: 500000, missing: 0 };
const rates = { input: 2, output: 8, cached: 0.2 };
const data = { tokens: { ...row, models: { '<test>': row }, days: { 0: 500000 } },
  range: { start: 0, end: 40 * 86400 }, token_prices: { '<test>': rates } };

test('cached input is charged once and unknown cache uses the normal input rate', () => {
  assert.equal(cost(row, rates), 5.55);
  assert.equal(cost(row), null);
  const html = render(data);
  for (const text of ['&lt;test&gt;', '$5.55', 'Jan 1970', 'Feb 1970', 'Busiest day', 'Unknown cache', '1970-01-01']) assert.ok(html.includes(text), text);
  assert.ok(!html.includes('<test>'));
  assert.match(html, /1970-01-01 to 1970-02-10/);
  assert.match(render({ ...data, range: { ...data.range, all: true }, tokens: { ...data.tokens, days: { 39: 500000 } } }), /1970-02-09 to 1970-02-10/);
  assert.match(render({ ...data, token_prices: { '<test>': { ...rates, cached: 0, input: 0, output: 0.001 } } }), /&lt;\$0.01/);
  assert.match(overview.render(data), /Input tokens.*Output tokens/s);
});

test('partial data, no pricing and zero usage stay distinct', () => {
  const zero = { count: 1, input: 0, cached: 0, unknown: 0, output: 0, missing: 1 };
  const d = { ...data, tokens: { ...zero, models: { a: zero }, days: { 0: 0 } } };
  assert.match(render(d), /Set prices/);
  assert.match(render(d), /incomplete/);
  assert.doesNotMatch(render(d), /NaN|Infinity/);
  assert.match(render({ ...data, tokens: { ...row, models: { a: zero, '<test>': row }, days: { 1: 4, 2: 12 } } }), /1 of 2/);
  assert.match(render({ tokens: { count: 0 } }), /No finished requests/);
  assert.match(render({ ...data, tokens: { ...data.tokens, unknown: 0 }, token_prices: { '<test>': { ...rates, output: 0, cached: 0, input: 0 } } }), /\$0.00/);
});

test('saving sends only the edited model and reports failures', async () => {
  const note = {};
  const form = { dataset: { model: '__proto__' }, elements: { input: { value: '1' }, cached: { value: '0' }, output: { value: '2' } }, querySelector: () => note };
  let saved, refreshed = 0;
  const ctx = { refresh: () => refreshed++, save: async (v) => { saved = v; return { ok: true }; } };
  mount({ querySelectorAll: () => [form] }, data, ctx);
  const submit = () => form.onsubmit({ preventDefault() {} });
  await submit();
  assert.deepEqual(saved.token_prices.__proto__, { input: 1, cached: 0, output: 2 });
  assert.deepEqual(Object.keys(saved.token_prices), ['__proto__']);
  assert.equal(refreshed, 1);
  ctx.save = async () => ({ ok: false, error: 'denied' });
  await submit();
  assert.equal(note.textContent, 'denied');
  ctx.save = async () => { throw Error('offline'); };
  await submit();
  assert.equal(note.textContent, 'offline');
});
