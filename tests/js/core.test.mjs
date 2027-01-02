import { test } from 'node:test';
import assert from 'node:assert/strict';

import { display, duration, esc, fmt, humanize, label, metric, rangeLabel, shortGpuId, timeText } from '../../illuminate/web/js/format.js';
import { COLORS, CONTEXT_STEPS, SPEED_STEPS, SERIES, compact, draw, layout, multiChartCard, nearest, niceScale, segments, steppedTicks, tooltipHtml, valueRange, chartCard } from '../../illuminate/web/js/chart.js';
import { card, chartGrid, concurrencyCard, concurrencyTable, details, flatten, kvTable, runningRequests, statusText, table, tiles, watts } from '../../illuminate/web/js/ui.js';
import { ResponseCache, addChange, dashboardQuery, getJSON, prefetchQueries, reloadInterval, saveSettings, testMeter } from '../../illuminate/web/js/api.js';
import { DEFAULT_FILTERS, activeCount, filtersHtml, mountFilters, readFilters, settingText } from '../../illuminate/web/js/filters.js';
import { FakeContext, FakeElement, count } from './fakes.mjs';

test('format helpers', () => {
  assert.equal(rangeLabel(5 / 60), '5m');
  assert.equal(rangeLabel(6), '6h');
  assert.equal(rangeLabel(168), '7d');
  assert.equal(fmt(null), '—');
  assert.equal(fmt('x'), 'x');
  assert.equal(fmt(NaN), '—');
  assert.equal(fmt(1.234567), (1.23).toLocaleString());
  assert.equal(fmt(3, 1, true), (3).toLocaleString(undefined, { minimumFractionDigits: 1 }));
  assert.equal(esc('<a href="x">&\'</a>'), '&lt;a href=&quot;x&quot;&gt;&amp;&#39;&lt;/a&gt;');
  assert.equal(esc(null), '—');
  assert.deepEqual(metric('power1'), { label: 'Board power', unit: 'W', scale: 1 });
  assert.deepEqual(metric('lkUp'), { label: 'Link up (host to GPU)', unit: 'MB/s', scale: 1e-6 });
  assert.deepEqual(metric('accept'), { label: 'Draft acceptance', unit: '%', scale: 100 });
  assert.deepEqual(metric('junction_0000_2f_00_0'), { label: 'Junction temperature', unit: '°C', scale: 1 });
  for (const id of ['b767692a3e2d8901', '5a1b2c3d00112233445566778899aabb']) {
    assert.deepEqual(metric('power_' + id), { label: 'Board power', unit: 'W', scale: 1 });
  }
  assert.deepEqual(['b767692a3e2d8901', '0000:2f:00.0'].map(shortGpuId), ['b767692a', '2f:00']);
  assert.deepEqual(metric('mystery_0000_2f_00_0'), { label: 'Mystery 0000 2f 00 0', unit: '', scale: 1 });
  assert.deepEqual(metric('mystery_key'), { label: 'Mystery key', unit: '', scale: 1 });
  assert.equal(label('ttft'), 'First token (from arrival)');
  assert.equal(label('ttft_run'), 'First token');
  assert.equal(label('decode'), 'Decode throughput');
  assert.equal(humanize('decode_p95'), 'Decode p95');
  assert.equal(duration(0.25), '250 ms');
  assert.equal(duration(30), '30 s');
  assert.match(duration(600), /min$/);
  assert.match(duration(7200 * 2), / h$/);
  assert.match(duration(86400 * 3), / d$/);
  assert.equal(timeText(null), '—');
  assert.equal(timeText(1e9), new Date(1e12).toLocaleString());
  assert.equal(timeText(1e12, false), new Date(1e12).toLocaleTimeString());
  assert.equal(display('x', null), '—');
  assert.equal(display('state', 'run'), 'run');
  assert.equal(display('ttft', 0.5), '500 ms');
  assert.equal(display('kv_bytes_used', 1073741824), '1 GiB');
  assert.equal(display('kv_util', 0.5), '50%');
  assert.equal(display('coverage_pct', 50), '50%');
  assert.equal(display('cpu_w', 12), '12 W');
  assert.equal(display('n', 3), '3');
  assert.equal(display('at', 1e9), new Date(1e12).toLocaleString());
});

test('steppedTicks widens the step at each breakpoint and ends at the first tick past the data', () => {
  const k = 1000;
  assert.deepEqual(steppedTicks(120 * k, CONTEXT_STEPS), [0, 50 * k, 100 * k, 150 * k]);
  const wide = steppedTicks(720 * k, CONTEXT_STEPS);
  assert.deepEqual(wide.slice(9), [450 * k, 500 * k, 600 * k, 700 * k, 800 * k]);
  assert.deepEqual(steppedTicks(1.1e6, CONTEXT_STEPS).slice(-3), [900 * k, 1e6, 1.25e6]);
  assert.deepEqual(steppedTicks(500 * k, CONTEXT_STEPS).at(-1), 500 * k);
  assert.deepEqual(steppedTicks(0, SPEED_STEPS), [0, 100]);
  assert.deepEqual(steppedTicks(1300, SPEED_STEPS), [0, 100, 200, 300, 400, 500, 600, 800, 1000, 1500]);
  assert.deepEqual(steppedTicks(10200, SPEED_STEPS).slice(-3), [9500, 10000, 11000]);
});

test('compact labels use k and M', () => {
  assert.deepEqual([0, 950, 50000, 1250000, 1e6].map(compact), ['0', '950', '50k', '1.25M', '1M']);
});

test('niceScale picks round steps and integer axes for counts', () => {
  assert.deepEqual(niceScale(0, 97), { min: 0, max: 100, step: 20, ticks: [0, 20, 40, 60, 80, 100] });
  assert.equal(niceScale(0, 0).max, 1);
  assert.equal(niceScale(0, 3, 5, true).step, 1);
  assert.ok(niceScale(0, 0.37).ticks.every((t) => Number.isFinite(t)));
});

test('segments split at nulls and scale values', () => {
  const runs = segments([[0, 0.5, 0.1, 0.9], null, [5, 1, 1, 1], [6, 1, 1, 1]], 100);
  assert.equal(runs.length, 2);
  assert.deepEqual(runs[0][0], { ts: 0, mean: 50, min: 10, max: 90 });
  assert.deepEqual(segments(null), []);
  assert.deepEqual(valueRange(runs, [5, 6], false), { lo: 5, hi: 6 });
  assert.deepEqual(valueRange([], null, true), { lo: 0, hi: 4 });
});

test('layout maps time and values, clamps to fixed limits', () => {
  const L = layout({ width: 600, height: 200, key: 'decode', start: 0, end: 100, limits: [0, 100],
    points: [[0, 50, 40, 200], [100, 60, 50, 70]], overlay: [[0, 2, 2, 2]] });
  assert.equal(L.X(0), L.plot.left);
  assert.equal(L.X(100), L.plot.right);
  assert.equal(L.Y(500), L.Y(100));
  assert.equal(Math.round(L.T(L.X(42))), 42);
  assert.equal(L.R(0), L.plot.bottom);
  assert.equal(L.o.max, 4);
  const plain = layout({ width: 300, height: 200, key: 'waiting', start: 0, end: 0, points: [] });
  assert.equal(plain.o, null);
  assert.equal(plain.y.max, 4);
});

test('draw renders bands, single points, overlay and events', () => {
  const ctx = new FakeContext();
  const L = layout({ width: 600, height: 200, key: 'decode', start: 0, end: 100,
    points: [[0, 50, 40, 60], [10, 55, 45, 65], null, [50, 30, 30, 30]], overlay: [[0, 1, 1, 1], [10, 2, 2, 2]] });
  draw(ctx, L, [{ ts: 20, kind: 'upgrade' }, { ts: 500, kind: 'restart' }, { ts: 30, kind: 'unknown' }]);
  assert.equal(count(ctx, 'fillRect'), 1);
  assert.equal(count(ctx, 'fill'), 1);
  assert.equal(count(ctx, 'stroke'), 10); // 5 grid lines, mean line, single point, overlay, 2 visible events
  const ctx2 = new FakeContext();
  draw(ctx2, layout({ width: 300, height: 200, key: 'decode', start: 0, end: 200000, points: [] }));
  assert.ok(count(ctx2, 'fillText') > 3);
});

const drawnTexts = (options) => {
  const ctx = new FakeContext();
  const L = layout({ height: 200, key: 'kvTokCap', start: 0, end: 100, ...options });
  draw(ctx, L);
  return { L, texts: ctx.calls.filter((c) => c[0] === 'fillText').map(([, text, x, y]) => ({ text, x, y })) };
};

test('axis values stay inside the left margin and apart from each other', () => {
  const ticks = (max) => {
    const { L, texts } = drawnTexts({ width: 600, points: [[0, max, 0, max], [50, max, 0, max]] });
    return texts.filter((t) => t.x < L.plot.left).map((t) => t.text);
  };
  assert.deepEqual(ticks(12582912), ['0', '5M', '10M', '15M']);
  assert.deepEqual(ticks(1204224), ['0', '250k', '500k', '750k', '1M', '1.25M']);
  assert.deepEqual(ticks(97000), ['0', '20,000', '40,000', '60,000', '80,000', '100,000']);
  assert.deepEqual(ticks(0.004), ['0', '0.001', '0.002', '0.003', '0.004']);
});

test('time labels never overlap: a narrow chart shows fewer of them', () => {
  const shown = [];
  for (const width of [240, 317, 435, 655, 1400]) {
    for (const overlay of [null, [[0, 1, 1, 1]]]) {
      const { L, texts } = drawnTexts({ width, overlay, end: 18 * 86400, points: [] });
      const times = texts.filter((t) => t.y > L.plot.bottom);
      const boxes = times.map(({ text, x }, i) => {
        const w = 6 * text.length;
        const left = i === 0 ? x : i === times.length - 1 ? x - w : x - w / 2;
        return [left, left + w];
      });
      for (let i = 1; i < boxes.length; i++) assert.ok(boxes[i][0] >= boxes[i - 1][1] + 8 || boxes.length === 2, `${width}: ${times.map((t) => t.text)}`);
      shown.push(times.length);
    }
  }
  assert.equal(shown.at(-1), 5);
  assert.ok(shown[0] < 5);
});

test('tooltip and nearest point', () => {
  const L = layout({ width: 600, height: 200, key: 'power0', start: 0, end: 100,
    points: [[0, 50, 40, 60], [10, 55, 45, 65]], overlay: [[10, 3, 3, 3]] });
  assert.equal(nearest(L.runs, 8).ts, 10);
  assert.equal(nearest([], 8), null);
  const html = tooltipHtml(L, 'power0', 9);
  assert.match(html, /Mean 55 W/);
  assert.match(html, /Running 3/);
  assert.doesNotMatch(tooltipHtml(L, 'power0', 0), /Running/);
  assert.equal(tooltipHtml(layout({ width: 300, height: 200, key: 'x', start: 0, end: 1, points: [] }), 'x', 0), null);
});

test('several series share one scale, color and tooltip', () => {
  const key = 'power_0000_03_00_0';
  const L = layout({ width: 600, height: 200, key, start: 0, end: 100, labels: ['A', 'B'],
    series: [[[0, 100, 90, 110], [10, 120, 100, 130]], [[0, 300, 280, 320], null, [10, 310, 300, 330]]] });
  assert.equal(L.lines.length, 2);
  assert.ok(L.y.max >= 330);  // the scale holds both lines
  const ctx = new FakeContext();
  draw(ctx, L);
  assert.equal(count(ctx, 'fill'), 0);  // no min-max bands when lines overlap
  const html = tooltipHtml(L, key, 10);
  assert.match(html, /A: 120 W/);
  assert.match(html, new RegExp(`${SERIES[1]}[^>]*></span>B: 310 W`));
  assert.match(tooltipHtml({ ...L, lines: [L.lines[0], []] }, key, 10), /B: —/);
  const one = layout({ width: 600, height: 200, key, start: 0, end: 100, points: [[0, 1, 1, 1], [5, 2, 2, 2]] });
  const single = new FakeContext();
  draw(single, one);
  assert.equal(count(single, 'fill'), 1);  // one line keeps its band
});

test('multi chart card lists each line with its stats', () => {
  const keys = ['power_0000_03_00_0', 'power_0000_04_00_0'];
  const stats = (mean) => ({ mean, p95: mean + 1, max: mean + 2 });
  const html = multiChartCard(keys, ['A', 'B <x>'], { [keys[0]]: { points: [[0, 1, 1, 1]], stats: stats(100) }, [keys[1]]: { points: [], stats: stats(200) } });
  assert.match(html, /<canvas>/);
  assert.match(html, /<b>A<\/b>[\s\S]*Mean <b>100 W/);
  assert.match(html, /B &lt;x&gt;/);
  assert.match(html, /data-labels=/);
  assert.match(multiChartCard(keys, ['A', 'B'], {}), /No readings/);
});

test('chart card shows stats, empty state, overlay legend', () => {
  const html = chartCard('decode', { points: [[0, 1, 1, 1]], stats: { mean: 10, p95: 20, max: 30, approximate: true } }, { overlay: true });
  assert.match(html, /Active mean <b>10 tok\/s/);
  assert.match(html, /≈/);
  assert.match(html, /<span><span class="sw amber"><\/span>Running requests/); // a color stays with its name when the line wraps
  assert.match(chartCard('waiting', null, { mode: 'all' }), /No readings/);
  assert.match(chartCard('decode', { points: [], stats: {} }, { mode: 'all' }), /Mean <b>—/);
  // Request counts show a whole-number median, never a fractional mean.
  const waiting = chartCard('waiting', { points: [[0, 2, 1, 3]], stats: { mean: 1.4, p50: 1, p95: 3, max: 3 } });
  assert.match(waiting, /Median <b>1/);
  assert.doesNotMatch(waiting, /Mean/);
});

test('concurrency tables expand to every level and split pure from mixed', () => {
  const s = (mean) => ({ n: 2, mean, p95: mean + 10, max: mean + 20 });
  const rows = [{ running: 1, decode: s(100), prefill: { n: 0 }, mixed_decode: { n: 0 }, mixed_prefill: { n: 0 } },
    { running: 2, decode: { n: 0 }, prefill: { n: 0 }, mixed_decode: s(80), mixed_prefill: s(2000) }];
  const decode = concurrencyTable(rows, 'decode');
  assert.equal(decode.split('<tr><td class="level">').length - 1, 2);
  // One request: the total is the per-request rate, so no second line.
  assert.match(decode, /<td class="level">1<\/td><td class="group-start">100<\/td><td>110<\/td><td>120<\/td><td class="group-start">—<\/td>/);
  // Two requests: each cell adds the per-request share of the total.
  assert.match(decode, /<td class="group-start">80<small>40 each<\/small><\/td><td>90<small>45 each<\/small><\/td><td>100<small>50 each<\/small><\/td>/);
  assert.match(concurrencyTable(rows, 'prefill'), /Prefill only.*2,000/s);
  assert.match(concurrencyTable([{ running: 1, decode: { n: 0 } }], 'decode'), /No decode in this period/);
  assert.equal(concurrencyCard({}), '');
  assert.match(concurrencyCard({ concurrency: rows, range: { start: 0, end: 7 * 86400 } }), /within 0.5%/);
  assert.doesNotMatch(concurrencyCard({ concurrency: rows, range: { start: 0, end: 3600 } }), /histograms/);
});

test('ui builders escape values', () => {
  assert.match(card('T<', 'b', { id: 'x', cls: 'c' }), /id="x".*T&lt;/);
  assert.doesNotMatch(card('', 'b'), /h2/);
  assert.match(details('S', 'B', 'id1'), /data-id="id1"/);
  assert.match(table([], ['id']), /No records/);
  const t = table([{ id: '<x>', ttft: 0.5 }], ['id', 'ttft'], { sortable: true, sortKey: 'id', descending: false });
  assert.match(t, /&lt;x&gt;/);
  assert.match(t, /↑/);
  assert.match(table([{ id: 1 }], ['id'], { sortable: true, sortKey: 'id' }), /↓/);
  // A table can take a class of its own and its own header text for a key.
  const own = table([{ id: 1, ttft_run: 0.5 }], ['id', 'ttft_run'], { cls: 'finished', headers: { ttft_run: 'First token' } });
  assert.match(own, /<table class="finished">/);
  assert.match(own, /<th>First token<\/th>/);
  assert.deepEqual(flatten({ a: { b: 1 }, list: [{ x: 1 }], long: [1, 2, 3] }), [['a / b', '1'], ['list 0 / x', '1'], ['long', '3 entries']]);
  assert.match(kvTable(null), /Not reported/);
  assert.match(kvTable({}, { empty: 'none' }), /none/);
  assert.match(kvTable({ a: 1 }), /Raw JSON/);
  const zeros = kvTable({ a: 0, b: 2, c: { d: 0 } }, { hideZero: true });
  assert.match(zeros, /<td>b<\/td>/);
  assert.doesNotMatch(zeros, /<td>a<\/td>|<td>c/);
  assert.match(kvTable({ a: 0, c: { d: 0 } }, { hideZero: true }), /None yet/);
  assert.match(kvTable(null, { hideZero: true }), /Not reported/);
  assert.doesNotMatch(kvTable({ a: 1 }, { raw: false }), /Raw JSON/);
  // The open/closed state of "Raw JSON" survives reloads, so the id must follow the content keys, not the row count.
  const rawId = (html) => html.match(/data-id="([^"]*)"/)[1];
  assert.notEqual(rawId(kvTable({ a: 1 })), rawId(kvTable({ b: 1 })));
  assert.equal(rawId(kvTable({ a: 1, b: 2 })), rawId(kvTable({ b: 9, a: 3 })));
  assert.match(tiles([{ label: 'L', value: '1', unit: 'W', sub: 's', tone: 'warn' }, { label: 'M', value: '2' }]), /tile warn/);
  assert.match(tiles([{ label: 'L', value: '449,462,426' }]), /class="tile-value" style="--chars:11"/); // the CSS fits the number to the tile
  assert.equal(chartGrid({ charts: {} }, ['decode']), '');
  assert.match(chartGrid({ charts: { decode: { points: [[0, 1, 1, 1]], stats: {} } }, running: [[0, 1, 1, 1]] }, ['decode'], ['decode']), /legend/);
  assert.match(runningRequests(), /id="running-rows"/);
  assert.match(runningRequests(), /No requests running/);
  // One header row: the bar legend over the bars, then the unit or phase of each number column.
  // The legend shares the title line; the table header names each column in the order live.js writes the cells.
  assert.match(runningRequests(), /<h2>Running requests<\/h2><span class="live-legend">.*Full bar = prompt \+ output limit/);
  assert.match(runningRequests(), /<thead><tr>.*>Slot<.*>Request<.*>State<.*>Tokens<.*>Tok\/s<.*timer-wait">Wait<.*timer-new">Prefill<.*timer-out">Decode<.*>Total<\/th><\/tr><\/thead><tbody id="running-rows">/);
  assert.deepEqual(statusText({ status: { ok: false, error: 'down' }, latest: {} }), { text: 'Server unavailable · no data yet', ok: false, error: 'down' });
  assert.match(statusText({ status: { ok: true, last: 1e9 }, latest: { version: '2.8' } }).text, /engine 2.8/);
  assert.equal(statusText({}).ok, false);
  assert.match(statusText({ engine: 'radiance', latest: { version: '2.8' } }).text, /radiance 2\.8$/);
  assert.match(statusText({ engine: 'ollama' }).text, /ollama$/);
  assert.equal(watts(null), '—');
  assert.equal(watts(12.6), '13');
});

test('api helpers', async () => {
  const ok = async () => ({ ok: true, status: 200, json: async () => ({ a: 1 }) });
  const bad = async () => ({ ok: false, status: 400, json: async () => ({ error: 'nope' }) });
  const worse = async () => ({ ok: false, status: 500, json: async () => { throw new Error('html'); } });
  assert.deepEqual(await getJSON('/x', ok), { a: 1 });
  await assert.rejects(getJSON('/x', bad), /nope/);
  await assert.rejects(getJSON('/x', async () => ({ ok: false, status: 502, json: async () => ({}) })), /HTTP 502/);
  assert.deepEqual(await saveSettings({}, ok), { ok: true });
  const calls = [];
  await addChange('a b', { ts: 1 }, async (url, options) => { calls.push([url, options.method, options.body]); return { ok: true }; });
  assert.deepEqual(calls, [['/api/settings-log?server=a%20b', 'POST', '{"ts":1}']]);
  assert.deepEqual(await saveSettings({}, bad), { ok: false, error: 'nope' });
  assert.deepEqual(await saveSettings({}, worse), { ok: false, error: 'Save failed (HTTP 500)' });
  const q = new URLSearchParams(dashboardQuery({ tab: 'Hardware', range: { start: Date.parse('2026-01-01T00:00') / 1000, end: Date.parse('2026-01-02T00:00') / 1000 }, filters: { ...DEFAULT_FILTERS, version: '2.8' } }));
  assert.equal(q.get('tab'), 'Hardware');
  assert.equal(q.get('version'), '2.8');
  assert.equal(q.get('start'), String(Date.parse('2026-01-01T00:00') / 1000));
  assert.ok(q.get('end'));
  assert.equal(q.get('epoch'), null);
  assert.equal(reloadInterval(null), 5000);
  assert.equal(reloadInterval({ range: { bucket_s: 3600 } }), 60000);
});

test('testMeter returns the reply of the meter or throws its error', async () => {
  let sent;
  const good = await testMeter({ url: 'a' }, async (url, options) => { sent = [url, options.method, options.body]; return { ok: true, json: async () => ({ reply: 1, fields: [] }) }; });
  assert.deepEqual(sent, ['/api/power-meter/test', 'POST', '{"url":"a"}']);
  assert.deepEqual(good, { reply: 1, fields: [] });
  await assert.rejects(testMeter({}, async () => ({ ok: false, status: 502, json: async () => ({ error: 'Cannot reach the meter' }) })), /Cannot reach/);
  await assert.rejects(testMeter({}, async () => ({ ok: false, status: 500, json: async () => { throw new Error('x'); } })), /HTTP 500/);
});

test('response cache keeps the most recently used entries', () => {
  const cache = new ResponseCache(2);
  cache.set('a', 1);
  cache.set('b', 2);
  assert.equal(cache.get('a'), 1); // a is now newer than b
  cache.set('c', 3);
  assert.equal(cache.get('b'), undefined);
  assert.deepEqual([cache.get('a'), cache.get('c')], [1, 3]);
  cache.set('a', 4);
  assert.equal(cache.get('a'), 4);
});

test('prefetch covers the other data tabs with the same range and filters', () => {
  const state = { tab: 'Overview', range: { hours: 168 }, filters: { ...DEFAULT_FILTERS } };
  const queries = prefetchQueries(state);
  assert.deepEqual(queries.map((q) => new URLSearchParams(q).get('tab')), ['Tokens', 'Requests', 'Performance', 'Memory', 'Hardware', 'Analysis']);
  assert.ok(queries.every((q) => new URLSearchParams(q).get('hours') === '168'));
  assert.ok(prefetchQueries({ ...state, compare: 'cpu.boost' }).every((q) => !q.includes('compare')));
  // Only the tabs that the selected server shows.
  assert.deepEqual(prefetchQueries({ ...state, tab: 'Server' }, ['Server', 'Hardware']).map((q) => new URLSearchParams(q).get('tab')), ['Hardware']);
});

test('filters', () => {
  assert.equal(activeCount(DEFAULT_FILTERS), 0);
  assert.equal(activeCount({ ...DEFAULT_FILTERS, mode: 'all', epoch: 'e' }), 2);
  const html = filtersHtml({ versions: ['2.8'], epochs: [{ epoch: 'e1', version: '2.8', ts: 1 }], activity: { active_pct: 50, idle_pct: 50, unknown_pct: 0 } },
    { ...DEFAULT_FILTERS, version: '2.8' });
  assert.match(html, /<option value="2.8" selected>/);
  assert.match(html, /active 50%/);
  assert.doesNotMatch(filtersHtml({}, DEFAULT_FILTERS), /Samples in range/);
  const root = new FakeElement();
  for (const [id, value] of Object.entries({ fMode: 'all', fVersion: 'v', fEpoch: 'e', fConcurrent: '2', fWorkload: 'decode' })) {
    root.children['#' + id] = { value };
  }
  assert.deepEqual(readFilters(root), { mode: 'all', version: 'v', epoch: 'e', concurrent: '2', workload: 'decode', model: '', settings: '' });
  assert.doesNotMatch(html, /fModel/);  // one model: no choice
});

test('the filter panel leaves the model choice to the top bar and says which model the charts show', () => {
  const data = { models: { available: ['flashnext', 'other'], selected: 'other', shared_pct: 12.5 } };
  const html = filtersHtml(data, DEFAULT_FILTERS);
  assert.doesNotMatch(html, /fModel/);
  assert.match(html, /Model other · another model worked in 12.5% of the range/);
  assert.doesNotMatch(filtersHtml({ models: { ...data.models, selected: null } }, DEFAULT_FILTERS), /another model worked/);
  const tokens = filtersHtml({ ...data, tab: 'Tokens' }, DEFAULT_FILTERS);
  assert.match(tokens, /<label hidden>Averaging/);
  assert.doesNotMatch(tokens, /another model worked|fFrom/);
  const root = new FakeElement();
  for (const id of ['fMode', 'fVersion', 'fEpoch', 'fConcurrent', 'fWorkload']) root.children['#' + id] = { value: '' };
  assert.equal(readFilters(root, 'flashnext').model, 'flashnext');
  assert.equal(activeCount({ ...DEFAULT_FILTERS, model: 'other' }), 0);
  const q = new URLSearchParams(dashboardQuery({ tab: 'Overview', range: { hours: 1 }, filters: { ...DEFAULT_FILTERS, model: 'other' } }));
  assert.equal(q.get('model'), 'other');
});

test('each engine start is listed once when every model is shown', () => {
  const epochs = [{ epoch: 'e1', version: '3', ts: 1 }, { epoch: 'e1@other', version: '3', ts: 2 }];
  const html = filtersHtml({ epochs, models: { available: ['a', 'other'], selected: null } }, DEFAULT_FILTERS);
  assert.equal([...html.matchAll(/value="e1/g)].length, 1);
});

test('the query names the server, and leaves it out when there is none', () => {
  const state = { tab: 'Overview', range: { hours: 1 }, filters: DEFAULT_FILTERS };
  assert.equal(new URLSearchParams(dashboardQuery({ ...state, server: 'llama' })).get('server'), 'llama');
  assert.equal(new URLSearchParams(dashboardQuery({ ...state, server: '' })).has('server'), false);
  const paged = new URLSearchParams(dashboardQuery({ tab: 'Requests', range: { hours: 1 }, filters: DEFAULT_FILTERS,
    ui: { requests: { page: 2, pageSize: 25, sortKey: 'ttft', descending: false, filter: 'ab' } } }));
  assert.deepEqual(['rq_page', 'rq_size', 'rq_sort', 'rq_dir', 'rq_id'].map((k) => paged.get(k)), ['2', '25', 'ttft', 'asc', 'ab']);
  const plain = new URLSearchParams(dashboardQuery({ tab: 'Requests', range: { hours: 1 }, filters: DEFAULT_FILTERS, ui: { requests: { page: 0, pageSize: 10, sortKey: 'at', descending: true, filter: '' } } }));
  assert.equal(plain.has('rq_id'), false);
  assert.equal(new URLSearchParams(dashboardQuery({ tab: 'Overview', range: { hours: 1 }, filters: DEFAULT_FILTERS, ui: { requests: { page: 2 } } })).has('rq_page'), false);
});

test('settings filters: choose, list, remove and send', () => {
  const data = { setting_options: { 'cpu.governor': ['"performance"', '"powersave"'], 'gpu.2f:00.power_cap_w': ['300'] } };
  const chosen = JSON.stringify({ 'cpu.governor': '"powersave"' });
  const html = filtersHtml(data, { ...DEFAULT_FILTERS, settings: chosen });
  assert.match(html, /id="fSettingKey" type="search"/);
  assert.match(html, /<select id="fSettingValue" disabled>/); // no setting picked yet, so no values
  assert.match(html, /cpu.governor = powersave <button type="button" data-key="cpu.governor"/);
  assert.equal(activeCount({ ...DEFAULT_FILTERS, settings: chosen }), 1);
  assert.doesNotMatch(filtersHtml({}, DEFAULT_FILTERS), /fSettingKey/); // nothing logged: no section
  assert.equal(settingText('"powersave"'), 'powersave');
  assert.equal(settingText('{"a":1}'), '{"a":1}');
  assert.equal(settingText(null), 'not reported');

  const root = new FakeElement();
  const hidden = new FakeElement({ value: '' });
  const key = new FakeElement({ value: '' });
  const value = new FakeElement({ value: '' });
  const add = new FakeElement();
  const list = new FakeElement();
  const keyList = new FakeElement({ hidden: true });
  Object.assign(root.children, { '#fSettingKeyList': keyList, '#fSettings': hidden, '#fSettingKey': key, '#fSettingValue': value, '#fSettingAdd': add, '#fSettingList': list });
  mountFilters(root, data);
  add.onclick(); // no key chosen: nothing changes
  assert.equal(hidden.value, '');
  key.onfocus();
  key.value = 'governor';
  key.oninput();
  key.onkeydown({ key: 'Enter', preventDefault() {} });
  assert.equal(key.value, 'cpu.governor');
  assert.match(value.innerHTML, /<option value="&quot;performance&quot;">performance<\/option>/);
  assert.equal(value.disabled, false);
  value.value = '"powersave"';
  add.onclick();
  key.onfocus();
  key.value = 'power cap';
  key.oninput();
  key.onkeydown({ key: 'Enter', preventDefault() {} });
  value.value = '300';
  add.onclick();
  assert.deepEqual(JSON.parse(hidden.value), { 'cpu.governor': '"powersave"', 'gpu.2f:00.power_cap_w': '300' });
  assert.match(list.innerHTML, /gpu.2f:00.power_cap_w = 300/);
  key.value = '';
  key.onblur(); // an emptied field leaves no values to choose from
  assert.equal(value.innerHTML, '');
  assert.equal(value.disabled, true);
  list.onclick({ target: { dataset: {} } }); // a click beside the buttons
  list.onclick({ target: { dataset: { key: 'cpu.governor' } } });
  list.onclick({ target: { dataset: { key: 'gpu.2f:00.power_cap_w' } } });
  assert.equal(hidden.value, '');
  mountFilters(new FakeElement(), data); // no settings section: nothing to wire

  for (const id of ['fMode', 'fVersion', 'fEpoch', 'fConcurrent', 'fWorkload']) root.children['#' + id] = { value: '' };
  hidden.value = chosen;
  assert.equal(readFilters(root).settings, chosen);
  const q = new URLSearchParams(dashboardQuery({ tab: 'Analysis', range: { hours: 1 }, compare: 'cpu.boost', filters: { ...DEFAULT_FILTERS, settings: chosen } }));
  assert.equal(q.get('settings'), chosen);
  assert.equal(q.get('compare'), 'cpu.boost');
  // The comparison belongs to the Analysis tab only, so other tabs keep their cache keys.
  assert.equal(new URLSearchParams(dashboardQuery({ tab: 'Overview', range: { hours: 1 }, compare: 'cpu.boost', filters: DEFAULT_FILTERS })).get('compare'), null);
});

// A plot 528 px wide over 10,000 s: one pixel is about 19 s, so hits are a matter of pixels, not seconds.
const markerChart = (points = [[0, 1, 1, 1], [100, 1, 1, 1]]) =>
  layout({ width: 600, height: 200, key: 'decode', start: 0, end: 10000, points });
const EVENTS = [
  { ts: 1000, kind: 'first observed', version: '2.4.0' },
  { ts: 3000, kind: 'restart', version: '2.4.0' },
  { ts: 5000, kind: 'upgrade', version: '2.5.0' },
  { ts: 7000, kind: 'config', version: '2.5.0', config_changes: { max_num_seqs: { before: 4, after: 8 } } },
];
const hover = (L, ts, events = EVENTS, offset = 0) => tooltipHtml(L, 'decode', L.T(L.X(ts) + offset), events);

test('tooltip names the marker under the pointer, in its color', () => {
  const L = markerChart();
  const marker = (color, name, ts) => new RegExp(`background:${color}"></span>${name} · ${timeText(ts)}`);
  assert.match(hover(L, 1000), marker(COLORS['first observed'], 'First seen', 1000));
  assert.match(hover(L, 1000), /Version 2\.4\.0/);
  assert.match(hover(L, 3000), marker(COLORS.restart, 'Restart', 3000));
  assert.match(hover(L, 3000), /Version 2\.4\.0/);
  assert.match(hover(L, 5000), marker(COLORS.upgrade, 'Upgrade', 5000));
  assert.match(hover(L, 5000), /Version 2\.4\.0 → 2\.5\.0/);
  assert.match(hover(L, 7000), marker(COLORS.config, 'Config change', 7000));
  assert.match(hover(L, 7000), /max_num_seqs: 4 → 8/);
  assert.match(hover(L, 7000), /Mean 1 tok\/s/);  // the readings stay
});

test('tooltip hit distance is in pixels and leaves the rest unchanged', () => {
  const L = markerChart();
  const plain = tooltipHtml(L, 'decode', 5000);
  assert.match(hover(L, 5000, EVENTS, 5), /Upgrade/);
  assert.match(hover(L, 5000, EVENTS, -5), /Upgrade/);
  assert.equal(hover(L, 5000, EVENTS, 9), plain);
  assert.equal(tooltipHtml(L, 'decode', 5000, []), plain);
  // A marker outside the range is not drawn, so it is not named either.
  assert.doesNotMatch(tooltipHtml(L, 'decode', 10000, [{ ts: 10050, kind: 'restart', version: '1' }]), /Restart/);
});

test('tooltip names every marker near the pointer', () => {
  const L = markerChart();
  const html = hover(L, 3000, [EVENTS[1], { ts: 3080, kind: 'upgrade', version: '2.5.0' }]);
  assert.match(html, /Restart/);
  assert.match(html, /Upgrade[\s\S]*2\.4\.0 → 2\.5\.0/);
});

test('tooltip escapes event values, caps long change lists and accepts an unknown kind', () => {
  const L = markerChart();
  const changes = Object.fromEntries(['<k>', 'b', 'c', 'd', 'e', 'f'].map((k) => [k, { before: null, after: '<i>' }]));
  const html = hover(L, 5000, [{ ts: 1, kind: 'restart', version: '<a>' },
    { ts: 5000, kind: 'upgrade', version: '<b>', config_changes: changes }]);
  assert.match(html, /&lt;a&gt; → &lt;b&gt;/);
  assert.match(html, /&lt;k&gt;: null → &quot;&lt;i&gt;&quot;/);
  assert.match(html, /d: null[^<]*&quot;<br>and 2 more/);
  assert.doesNotMatch(html, /<i>|<a>|<k>|e: null/);
  assert.match(hover(L, 5000, [{ ts: 5000, kind: '<odd>', version: '1' }]), new RegExp(`${COLORS.restart}"></span>&lt;odd&gt;`));
});

test('tooltip shows a marker where there are no readings', () => {
  const html = hover(markerChart([null]), 3000);
  assert.match(html, /^<span class="sw"[^>]*><\/span>Restart/);
  assert.equal(hover(markerChart([null]), 4000), null);
});

test('tooltip shows the three markers nearest the pointer and counts the rest', () => {
  const L = markerChart();
  // Versions number the starts; they are 1 px apart, from 3 px left of 5000 s to 3 px right.
  const starts = (n) => Array.from({ length: n }, (_, i) => ({ ts: L.T(L.X(5000) - 3 + i), kind: 'restart', version: `v${i}` }));
  const shown = (html) => html.match(/v\d/g);
  const many = hover(L, 5000, starts(7), 1.2);
  assert.deepEqual(shown(many), ['v3', 'v4', 'v5']);  // nearest the pointer, in time order
  assert.match(many, /v5<br>and 4 more events$/);
  assert.match(hover(L, 5000, starts(4)), /<br>and 1 more event$/);
  assert.doesNotMatch(hover(L, 5000, starts(3)), /more event/);
});
