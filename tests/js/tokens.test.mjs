import { test } from 'node:test';
import assert from 'node:assert/strict';
import { render, mount, cost } from '../../illuminate/web/js/tabs/tokens.js';
import * as overview from '../../illuminate/web/js/tabs/overview.js';
import { activity } from '../../illuminate/web/js/tabs/tokenActivity.js';

const row = { count: 2, input: 1000000, cached: 250000, estimated: 50000, estimated_input: 200000, rate_input: 1000, unknown: 1000, output: 500000, missing: 0 };
const rates = { input: 2, output: 8, cached: 0.2 };

test('calendar days, Monday weeks and peak hours follow browser time through DST', () => {
  const tz = process.env.TZ;
  try {
    process.env.TZ = 'America/New_York';
    const minute = iso => Date.parse(iso) / 60000;
    const minutes = { [minute('2026-11-01T03:30Z')]: 4, [minute('2026-11-01T05:30Z')]: 5,
      [minute('2026-11-01T06:30Z')]: 7, [minute('2026-11-02T05:30Z')]: 8 };
    const a = activity(minutes, { all: true, start: 0, end: Date.parse('2026-11-02T06:00Z') / 1000 });
    assert.deepEqual([...a.Day.values()], [4, 12, 8]);
    assert.deepEqual([...a.Week.values()], [16, 8]);
    assert.deepEqual([...a.Month.values()], [4, 20]);
    assert.equal(a.hours[1], 12);
    assert.equal(a.hours[23], 4);
    assert.deepEqual(a.weekdays, [8, 0, 0, 0, 0, 4, 12]);
    process.env.TZ = 'Asia/Kathmandu';
    const b = activity(minutes, { all: true, end: Date.parse('2026-11-02T06:00Z') / 1000 });
    assert.deepEqual([...b.Day.values()], [16, 8]);
    assert.equal(b.hours[9], 4);
    process.env.TZ = 'America/Santiago';
    const noon = new Date(2026, 8, 9, 12).getTime();
    const c = activity({ [noon / 60000]: 123 }, { start: new Date(2026, 8, 5).getTime() / 1000, end: noon / 1000 });
    assert.deepEqual([...c.Day.values()], [0, 0, 0, 0, 123]);
  } finally {
    if (tz === undefined) delete process.env.TZ;
    else process.env.TZ = tz;
  }
});
const data = { tokens: { ...row, models: { '<test>': row }, minutes: { 0: 500000 } },
  range: { start: 0, end: 40 * 86400 }, token_prices: { '<test>': rates } };

test('cached input is charged once and unknown cache uses the normal input rate', () => {
  assert.equal(cost(row, rates), 5.55);
  assert.equal(cost(row), null);
  const html = render(data);
  for (const text of ['&lt;test&gt;', '$5.55', 'Busiest day', 'Peak hour', 'Peak weekday', 'Cache reuse', 'estimated', 'hit rate']) assert.ok(html.includes(text), text);
  assert.ok(!html.includes('<test>'));
  assert.doesNotMatch(html, /Unknown cache|Cache unknown/);
  assert.match(render({ ...data, token_prices: { '<test>': { ...rates, cached: 0, input: 0, output: 0.001 } } }), /&lt;\$0.01/);
  assert.match(overview.render(data), /New input <b>≈749,000<.*Cached input <b>≈250,000<\/b> \(25%\).*Unclassified input <b>1,000<.*Output tokens/s);
});

test('input shows as new and cached, and unclassified input is never counted as new', () => {
  const real = { count: 364, input: 24683817, cached: 23452992, unknown: 0, output: 261016, missing: 0, estimated: 0, estimated_input: 0 };
  const page = (t) => ({ ...data, tokens: { ...t, models: { m: t }, minutes: { 0: t.output } } });
  const html = render(page(real));
  assert.match(html, /New input<\/span><span[^>]*>1,230,825<.*?3,381 per request/s);
  assert.match(html, /Cached input<\/span><span[^>]*>23,452,992<.*?95% of input/s);
  assert.match(html, /<td>24,683,817<\/td>\s*<td>1,230,825<\/td>\s*<td>23,452,992<\/td>/);
  assert.doesNotMatch(html + overview.render(page(real)), /≈|nclassified input|>Input tokens/);
  assert.match(render(data), /≈749,000<.*?1,000 more unclassified.*?25% of classified input/s);
  // Without any cache data the input stays whole.
  const blind = page({ ...real, cached: 0, unknown: real.input });
  assert.match(render(blind), /Input tokens<\/span><span[^>]*>24,683,817</);
  assert.match(render(blind), /<td>24,683,817<\/td>\s*<td>—<\/td>\s*<td>—<\/td>/);
  assert.match(overview.render(blind), /Input tokens <b>24,683,817</);
  assert.doesNotMatch(render(blind), /tile-label">(<i[^>]*><\/i>)?New input/);
});

test('partial data, no pricing and zero usage stay distinct', () => {
  const zero = { count: 1, input: 0, cached: 0, unknown: 0, output: 0, missing: 1 };
  const d = { ...data, tokens: { ...zero, models: { a: zero }, minutes: { 0: 0 } } };
  assert.match(render(d), /Set prices/);
  assert.match(render(d), /incomplete/);
  assert.doesNotMatch(render(d), /NaN|Infinity/);
  assert.match(render({ ...data, tokens: { ...row, models: { a: zero, '<test>': row }, minutes: { 1: 4, 2: 12 } } }), /1 of 2/);
  assert.match(render({ tokens: { count: 0 } }), /No finished requests/);
  assert.match(render({ ...data, tokens: { ...data.tokens, unknown: 0 }, token_prices: { '<test>': { ...rates, output: 0, cached: 0, input: 0 } } }), /\$0.00/);
});

test('saving sends only the edited model and reports failures', async () => {
  const note = {};
  const form = { dataset: { model: '__proto__' }, elements: { input: { value: '1' }, cached: { value: '0' }, output: { value: '2' } }, querySelector: () => note };
  let saved, refreshed = 0;
  const ctx = { refresh: () => refreshed++, save: async (v) => { saved = v; return { ok: true }; } };
  mount({ querySelectorAll: selector => selector.startsWith('form') ? [form] : [] }, data, ctx);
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

test('unclassified input does not set the scale and price assumptions stay visible', () => {
  const sparse = { ...row, unknown: 3000000000, input: 3001000000, estimated: 0, estimated_input: 0, rate_input: 0 };
  const html = render({ ...data, tokens: { ...data.tokens, ...sparse, models: { a: sparse } } });
  assert.match(html, /25%/);
  assert.match(html, /new input price/);
  assert.doesNotMatch(html, /width:99\.9|NaN|Infinity/);
});

test('activity granularity updates without fetching data and survives redraws', () => {
  const ui = {};
  const button = { dataset: { period: 'Month' } };
  let panel;
  const root = { querySelectorAll: selector => selector.startsWith('form') ? [] : [button] };
  mount(root, data, { ui, redraw: () => { panel = render(data, { ui }); } });
  button.onclick();
  assert.match(panel, /Jan 1970/);
  assert.match(render(data, { ui }), /data-period="Month" aria-pressed="true"/);
});

test('the average and the busiest figure follow the selected day, week or month', () => {
  const at = (month, day) => new Date(2026, month, day, 12).getTime() / 1000;
  const minutes = { [at(10, 30) / 60]: 50, [at(11, 1) / 60]: 40, [at(11, 8) / 60]: 60, [at(11, 9) / 60]: 45 };
  // Mon Nov 30 to Sun Dec 13: 14 days, 2 weeks, 2 months.
  const d = { ...data, range: { start: at(10, 30), end: at(11, 13) }, tokens: { ...data.tokens, output: 195, minutes } };
  const summary = (tokenPeriod) => render(d, { ui: { tokenPeriod } }).match(/<div class="output-summary">[\s\S]*?<\/div>/)[0];
  assert.match(summary('Day'), /Daily average <b>14<.*Busiest day <b>Dec 8, 2026 · 60</s);
  assert.match(summary('Week'), /Weekly average <b>98<.*Busiest week <b>Dec 7, 2026 · 105</s);
  assert.match(summary('Month'), /Monthly average <b>98<.*Busiest month <b>Dec 2026 · 145</s);
  const none = render({ ...d, tokens: { ...d.tokens, output: 0, minutes: {} } }, { ui: { tokenPeriod: 'Week' } });
  assert.match(none, /Weekly average <b>0<.*Busiest week <b>—</s);
});

test('daily squares page through three local calendar months at a time', () => {
  const start = new Date(2024, 0, 1).getTime() / 1000;
  const end = new Date(2024, 5, 30, 12).getTime() / 1000;
  const d = { ...data, range: { start, end }, tokens: { ...data.tokens, minutes: { [start / 60]: 20, [end / 60]: 80 } } };
  const ui = {};
  const html = render(d, { ui });
  assert.match(html, /Apr 2024.*Jun 2024/s);
  assert.equal((html.match(/class="heat-day"/g) || []).length, 91);
  const prev = { dataset: { months: '3' } };
  let panel;
  const root = { querySelectorAll: selector => selector.includes('months') ? [prev] : [] };
  mount(root, d, { ui, redraw: () => { panel = render(d, { ui }); } });
  prev.onclick();
  assert.match(panel, /Feb 29/);
  assert.equal((panel.match(/class="heat-day"/g) || []).length, 91);
  assert.match(panel, /20 output tokens/);
});
