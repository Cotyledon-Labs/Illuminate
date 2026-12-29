import { test } from 'node:test';
import assert from 'node:assert/strict';

import * as overview from '../../illuminate/web/js/tabs/overview.js';
import * as performance from '../../illuminate/web/js/tabs/performance.js';
import * as requests from '../../illuminate/web/js/tabs/requests.js';
import * as memory from '../../illuminate/web/js/tabs/memory.js';
import * as hardware from '../../illuminate/web/js/tabs/hardware.js';
import * as analysis from '../../illuminate/web/js/tabs/analysis.js';
import * as settings from '../../illuminate/web/js/tabs/settings.js';
import { FakeContext, FakeElement, count } from './fakes.mjs';

const chart = { points: [[0, 1, 1, 1]], stats: { n: 1, mean: 1, p95: 1, max: 1 } };
const estimate = {
  ts: 1, cpu_w: 50, ac_w: 440, dc_w: 400, board_w: 20, other_w: 24, efficiency_pct: 91,
  gpus: [{ device: '0000:03:00.0', name: 'ASRock R9700', watts: 150, info: { pci_address: '0000:03:00.0', vendor: '0x1002', device: '0x7551', subsystem_vendor: '0x1849', subsystem_device: '0x5413', gpu: 'Navi 48 <x>', vbios_version: '115' } },
    { device: '0000:04:00.0', watts: 150 }, { device: '0000:05:00.0', name: 'ASRock R9700', watts: 1 }],
  components: { ram: 10, nvme: 1, network: 4, fans: 3, adjustment_w: 0, missing: ['nvme'], issues: ['CPU <hot>'] },
};

test('overview tiles, power card and live patch', () => {
  const d = {
    latest: { decode_tps: 120, prefill_tps: 3000, running: 2, waiting: 1, kv_util: 0.95, uptime_s: 3600, version: '2.8' },
    charts: { decode: chart, estimate_ac_w: chart }, running: [[0, 2, 2, 2]], mode: 'active',
    estimate: { latest: estimate, kwh: 1.5, coverage_pct: 99, cost: 0.45, all_time: { kwh: 120.5, cost: 36.15, since: 1797000000 } },
    range: { start: 0, end: 86400 },
  };
  const html = overview.render(d);
  assert.match(html, /440/);
  assert.match(html, /tile warn/);
  assert.match(html, /CPU &lt;hot&gt;/);
  // Same model twice: the PCI bus tells them apart. The popover lists the card's IDs.
  assert.match(html, /ASRock R9700 · 03:00/);
  assert.match(html, /ASRock R9700 · 05:00/);
  assert.match(html, /<span class="sw"[^>]*><\/span>GPU <b>/);
  assert.match(html, /1002:7551/);
  assert.match(html, /1849:5413/);
  assert.match(html, /Navi 48 &lt;x&gt;/);
  assert.match(html, /class="pop"/);
  assert.match(html, /Last 1d <b>1.5 kWh · \$0.45<\/b>/);
  assert.match(html, /All time <b>120.5 kWh · \$36.15<\/b>/);
  assert.match(html, /since /);
  assert.match(html, /\(fallback\)/);
  assert.deepEqual(Object.keys(overview.live(d)), ['tiles', 'power']);
  assert.equal(overview.modelsCard(d), '');
  const listed = { ...d, latest: { ...d.latest, models: [{ id: 'q<', state: 'loaded', context: 4096, memory_bytes: 3 * 2 ** 30 }, { id: 'r', state: 'installed' }] } };
  assert.match(overview.modelsCard(listed), /q&lt;.*loaded.*4,096.*3 GiB/s);
  assert.match(overview.modelsCard(listed), /<td>—<\/td>/);
  assert.deepEqual(Object.keys(overview.live(listed)), ['tiles', 'models', 'power']);
  const bare = overview.render({ latest: {}, charts: {} });
  assert.match(bare, /No component data/);
  assert.match(bare, /All time <b>—<\/b>/);
  assert.match(bare, /unavailable/);
  assert.deepEqual(overview.powerParts(null), []);
  // With a whole-system meter the rest is measured, not modeled, and there is no PSU efficiency.
  const metered = { latest: {}, charts: {}, estimate: { latest: { ...estimate, dc_w: null, efficiency_pct: null, board_w: null,
    other_w: 90, components: { source: 'meter', issues: [] } } } };
  const measured = overview.render(metered);
  assert.match(measured, /Everything else <b>90 W/);
  assert.doesNotMatch(measured, /PSU efficiency|Motherboard|modeled|No component data/);
  assert.match(overview.liveTiles(metered), /Wall power<.*measured/s);
  assert.doesNotMatch(overview.liveTiles(metered), /\(est\.\)/);
  assert.deepEqual(overview.powerParts({ gpus: [], cpu_w: null, board_w: null, other_w: null }), []);
  assert.match(overview.liveTiles({ latest: {}, estimate: { latest: { ac_w: null } } }), /tile warn/);
});

test('performance renders charts or an empty note', () => {
  assert.match(performance.render({ charts: { decode: chart }, running: [] }), /Decode throughput/);
  assert.match(performance.render({ charts: {} }), /No engine samples/);
});

test('requests: the table shows the server page; plots and tables', () => {
  const rows = Array.from({ length: 120 }, (_, i) => ({ id: 'r' + i, at: i, ctx: i * 10, tps: 50 + (i % 7), ttft: (i % 40) / 2 }));
  rows.push({ id: 'x', at: 500, ctx: null, tps: null, ttft: null });
  Object.assign(rows[0], { concurrency_mean: 1.3, concurrency_peak: 2 });
  const ui = { page: 5, pageSize: 50, sortKey: 'at', descending: true, filter: '' };
  // The unit has its own column, so the metric names carry none; seconds show 2 decimals, tok/s 1 and tokens none.
  const stats = requests.statsTable({ tps: { mean: 5, p50: 4, p95: 9, max: 10 }, ttft_run: { mean: 2.5, p50: 1, p95: 6.294, max: 75.678 },
    ctx: { mean: 79411.87, p50: 75545, p95: 129574, max: 143358 } });
  assert.match(stats, /<td>Decode<\/td><td class="unit">tok\/s<\/td><td>5\.0<\/td><td>4\.0<\/td><td>9\.0<\/td><td>10\.0<\/td>/);
  assert.doesNotMatch(stats, /from arrival|from admission/);  // queue wait is its own row, so first token needs no qualifier
  assert.match(stats, /<td>First token<\/td><td class="unit">seconds<\/td><td>2\.50<\/td><td>1\.00<\/td><td>6\.29<\/td><td>75\.68<\/td>/);
  assert.match(stats, /<td>Context<\/td><td class="unit">tokens<\/td><td>79,412<\/td>/);
  assert.match(stats, /<th>Metric<\/th><th class="unit">Unit<\/th><th>Mean<\/th>/);
  assert.doesNotMatch(stats, /Decode tok\/s/);
  assert.match(requests.statsTable(undefined), /First token[\s\S]*<td>—<\/td>/);
  const scatter = requests.scatter(rows);
  assert.equal((scatter.match(/class="dot"/g) || []).length, 120);
  const wide = requests.scatter([{ ctx: 720000, tps: 1300 }, { ctx: 1000, tps: 50 }]);
  assert.equal((wide.match(/class="grid-line"/g) || []).length, 13 + 9);  // x: 10 ticks to 500k, then 600k..800k; y: 100..1500
  assert.match(wide, />800k</);
  assert.match(wide, />1500</);
  assert.match(wide, />100k</);
  assert.doesNotMatch(wide, />750k</);  // not a tick: the step is 100k past 500k
  assert.match(wide, /<circle class="dot" cx="292"/);  // 720k of an 800k axis
  const mixed = requests.scatter([{ ctx: 1, tps: 1, ttft: 40 }, { ctx: 2, tps: 2, ttft: 0.7 }, { ctx: 3, tps: 3, ttft: 0.05 }]);
  assert.ok(mixed.indexOf('#3ecf8e') < mixed.indexOf('#f06a6a'));  // the slowest request is painted last, on top
  assert.match(mixed, /<path class="dot"/);  // 0.7 s is the <1s bar: a triangle
  const hist = requests.histogram([1, 2, 3, 4, 5, 6, 7, 8, 9]);
  assert.equal((hist.match(/<path class="dot"/g) || []).length, 3);
  assert.match(hist, /30s\+/);
  assert.match(hist, /<title>9 requests 30s\+<\/title>/);
  // The shape marker sits beside its count, not in a row under the labels; the plots end at their labels and share a height.
  const tall = requests.histogram([10, 0, 0, 0, 0, 0, 0, 0, 0]);  // the first bar fills the height: top 20, count at y 15
  assert.match(tall, /<text x="[\d.]+" y="15" text-anchor="start">10<\/text><circle class="dot" cx="[\d.]+" cy="11.5" r="3"/);
  assert.doesNotMatch(tall, /cy="172"|y="172"/);
  assert.match(tall, /viewBox="0 0 340 166"/);
  assert.match(requests.scatter(rows), /viewBox="0 0 340 166"/);
  // Bars and dots share the first-token colors: green under 1 s, blue under 5 s, amber under 30 s, red beyond.
  const colored = requests.scatter([{ ctx: 10, tps: 5, ttft: 0.3 }, { ctx: 20, tps: 5, ttft: 3 }, { ctx: 30, tps: 5, ttft: 20 },
    { ctx: 40, tps: 5, ttft: 99 }, { ctx: 50, tps: 5, ttft: null }]);
  for (const c of ['#3ecf8e', '#5aa9ff', '#f5b84d', '#f06a6a']) assert.match(colored, new RegExp(`style="fill:${c}"`));
  assert.equal((colored.match(/style="fill:/g) || []).length, 4);  // no first token time: the default color
  assert.match(requests.histogram([0, 0, 0, 0, 0, 0, 0, 0, 1]), /style="fill:#f06a6a"/);
  const d = { requests: rows.slice(0, 50), request_stats: { count: 121 }, latest: { requests: [] },
    request_page: { page: 1, pages: 3, size: 50, total: 121 }, request_ttft_counts: [1, 0, 0, 0, 0, 0, 0, 0, 0],
    request_points: [[1000, 100, 0.3], [2000, 120, null]], request_plot: { max: 2000, version: '2.8.0', count: 2 } };
  const html = requests.render(d, { ui: { requests: ui }, query: 'tab=Requests&hours=1' });
  const all = requests.finishedTable({ ...d, models: { selected: 'model & 2' } }, ui, 'tab=Requests&all=true');
  assert.ok(all.includes('all=true&amp;model=model+%26+2'));
  assert.match(html, /href="\/export\?tab=Requests&amp;hours=1"/);
  assert.doesNotMatch(html, /Dot color/);  // the histogram beside the scatter already shows the colors
  assert.match(html, /Page 2 of 3/);
  assert.match(html, /51–100 of 121/);
  assert.equal(ui.page, 1);  // the server's page replaces a page past the end
  assert.match(html, /newest <select id="reqPlotMax">.*<option selected>2000<\/option>.*<\/select> requests of engine version 2\.8\.0 \(2 used\)/);
  assert.doesNotMatch(requests.render({ ...d, request_plot: undefined }, { ui: { requests: ui }, query: '' }), /reqPlotMax/);
  assert.match(requests.render({ ...d, request_plot: { max: 500, version: null, count: 0 } }, { ui: { requests: ui }, query: '' }), /requests \(0 used\)/);
  assert.equal((html.match(/class="dot"/g) || []).length, 2 + 9);  // 2 request_points (not the page rows) + 9 histogram markers
  assert.match(html, /th data-sort="ctx" class="sortable"/);
  // Queue wait and first token from admission add up to the time from arrival, so that column is gone.
  assert.doesNotMatch(html, /data-sort="ttft"|from arrival<\/th>|Aggregate decode/);
  assert.match(html, /<th data-sort="ttft_run" class="sortable">First token<\/th>/);
  // Mean and peak concurrency share one column.
  assert.match(html, /<th>Concurrent<\/th>/);
  assert.doesNotMatch(html, /Concurrent (mean|peak)/);
  assert.match(html, /<td>1\.3 \/ 2<\/td>/);
  // The explanation is a hover note on an (i) beside the title, and the download sits in the toolbar.
  assert.match(html, /<h2>Finished requests <span class="info" tabindex="0" data-tip="Queue wait: [^"\n]*\nFirst token: [^"\n]*\nConcurrent: [^"\n]*\nMixed %: [^"\n]*\n\n[^"]*Concurrent and Mixed % cannot sort\."/);  // one term per line
  assert.match(html, /class="info"[^>]*>\s*<svg[^>]*aria-hidden="true">/);  // an SVG icon, not a letter
  assert.doesNotMatch(html, /class="info"[^>]*>i</);
  assert.doesNotMatch(html, /<p class="muted">Concurrency and mixed/);
  assert.match(html, /class="table-tools">[\s\S]*<a class="button push" href="\/export\?tab=Requests&amp;hours=1" download>Download CSV for this range<\/a>/);
  assert.doesNotMatch(html, /data-sort="concurrency_mean"/);  // the context columns cannot sort
  assert.match(requests.render({}, { ui: { requests: { ...ui, page: 0 } }, query: '' }), /No requests/);
  assert.equal(requests.live, undefined);  // live.js updates the running card
});

test('requests mount asks the server for each change', async () => {
  const ui = { page: 3, pageSize: 10, sortKey: 'at', descending: true, filter: '' };
  const header = new FakeElement({ dataset: { sort: 'tps' } });
  const root = new FakeElement();
  const controls = { '#reqFilter': new FakeElement(), '#reqPrev': new FakeElement(), '#reqNext': new FakeElement(), '#reqSize': new FakeElement() };
  const plotMax = new FakeElement({ value: '10000' });
  Object.assign(root.children, controls, { '#reqPlotMax': plotMax });
  root.lists['#finished th[data-sort]'] = [header];
  let loads = 0;
  const saved = [];
  requests.mount(root, {}, { ui: { requests: ui }, refresh: () => { loads++; }, save: async (v) => { saved.push(v); return { ok: saved.length === 1 }; } });
  await plotMax.onchange();
  assert.deepEqual([saved, loads], [[{ request_plot_max: 10000 }], 1]);
  await plotMax.onchange();  // a refused save does not reload
  assert.equal(loads, 1);
  loads = 0;
  controls['#reqNext'].onclick();
  assert.deepEqual([ui.page, loads], [4, 1]);
  controls['#reqPrev'].onclick();
  controls['#reqSize'].onchange({ target: { value: '25' } });
  assert.deepEqual([ui.pageSize, ui.page, loads], [25, 0, 3]);
  ui.page = 2;
  controls['#reqFilter'].onchange({ target: { value: 'b' } });
  assert.deepEqual([ui.filter, ui.page, loads], ['b', 0, 4]);
  header.onclick();
  assert.deepEqual([ui.sortKey, ui.descending, loads], ['tps', true, 5]);
  header.onclick();
  assert.deepEqual([ui.descending, loads], [false, 6]);
  delete root.children['#reqPlotMax'];
  requests.mount(root, {}, { ui: { requests: ui }, refresh() {} });  // no plot size choice on the page: nothing to wire
});

test('memory: residency, tier map and mount', () => {
  const experts = { layer_units: [10, 10], layer_resident: [10, 7], tiers: [{ name: 'gpu', units: 17, bytes: 2 ** 30 }],
    tier: [0, 1, 2, 3], n_layers: 2, n_experts: 2, hits: 5 };
  const html = memory.render({ charts: { kvTokUsed: chart }, latest: { experts, kv_dropped: { full: 1 }, link: null } });
  assert.match(html, /17<\/b> of 20/);
  assert.match(html, /<section class="card collapsible"><details data-id="expert-counters"><summary><h2>Expert counters<\/h2>/);
  assert.match(html, /<details data-id="link-counters"><summary><h2>Link counters<\/h2>/);
  assert.doesNotMatch(html, /<details[^>]* open/);
  const quiet = memory.render({ charts: {}, latest: { kv_dropped: { full: 0 }, checkpoints_written: 0, hit_cuts: 3 } });
  assert.match(quiet, /None yet/);
  assert.match(quiet, /<td>hit_cuts<\/td><td>3<\/td>/);
  assert.doesNotMatch(quiet, /<td>written<\/td>/);
  assert.match(html, /tiermap/);
  assert.match(html, /1 GiB/);
  const tiered = memory.experts({ tiers: [{ name: 'vram', units: 5, bytes: 9 }, { name: 'ssd', units: 0, bytes: 0 }] });
  assert.match(tiered, /<td>vram<\/td>/);
  assert.doesNotMatch(tiered, /<td>ssd<\/td>/);
  assert.match(memory.render({ charts: {}, latest: {} }), /Not reported by the engine/);
  assert.match(memory.experts({ layer_units: [], tier: [1], n_layers: 2, n_experts: 2 }), /— units|of 0/);
  assert.equal(memory.residencyColor(99), '#3ecf8e');
  assert.equal(memory.residencyColor(91), '#5aa9ff');
  assert.equal(memory.residencyColor(86), '#f5b84d');
  assert.equal(memory.residencyColor(81), '#fb923c');
  assert.equal(memory.residencyColor(10), '#f06a6a');
  const ctx = new FakeContext();
  const canvas = new FakeElement({ width: 2, height: 2, getContext: () => ctx,
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 20, height: 20 }) });
  const root = new FakeElement();
  root.children['#tiermap'] = canvas;
  memory.mount(root, { latest: { experts } });
  assert.equal(count(ctx, 'fillRect'), 4);
  canvas.onmousemove({ clientX: 15, clientY: 15 });
  assert.equal(canvas.title, 'Layer 1, expert 1, tier 3');
  memory.mount(new FakeElement(), { latest: {} });
});

test('hardware groups, GPU tables and BMC', () => {
  const d = {
    charts: { power_0000_03_00_0: chart, edge_0000_03_00_0: chart, power_0000_04_00_0: chart, lkUp: chart, cpu_package_w: chart },
    gpu_groups: [{ index: '0000:03:00.0', title: 'GPU 0 · R9700 · 0000:03:00.0', label: 'R9700 · 03:00', keys: ['power_0000_03_00_0', 'edge_0000_03_00_0'] },
      { index: '0000:04:00.0', title: 'x', label: 'R9700 · 04:00', keys: ['power_0000_04_00_0'] }],
    gpus: [{ name: 'R9700', pci_address: '0000:03:00.0', driver: 'amdgpu' }],
    bmc: { ts: 1, sensors: { Temp: { value: 30, unit: 'C', status: 'ok' }, Fan9: { value: 'na', unit: 'RPM', status: 'ns' }, Fan8: { value: '-', unit: 'RPM', status: 'ns' } } }, status: { bmc_error: 'slow' },
  };
  const html = hardware.render(d);
  // One chart per sensor with a line per card: power has two lines, temperature one.
  assert.equal((html.match(/data-key="power_0000_03_00_0"/g) || []).length, 1);
  assert.match(html, /data-keys="\[&quot;power_0000_03_00_0&quot;,&quot;power_0000_04_00_0&quot;\]"/);
  assert.equal((html.match(/data-key="edge_0000_03_00_0"/g) || []).length, 1);
  assert.match(html, /R9700 · 04:00/);
  assert.doesNotMatch(html, />GPUs 1/);  // up to four cards: one set, no range in the heading
  assert.match(html, /Interconnect/);
  assert.doesNotMatch(html, /Engine GPUs/);
  assert.match(html, /slow/);
  assert.match(html, /Temp/);
  assert.doesNotMatch(html, /Fan9|Fan8/);
  // Five cards: a second set holds the fifth.
  const many = ['03', '04', '05', '06', '07'].map((b) => ({ index: b, title: b, label: 'C' + b, keys: [`power_0000_${b}_00_0`] }));
  const manyCharts = Object.fromEntries(many.map((g) => [g.keys[0], chart]));
  const sets = hardware.sensorSets({ gpu_groups: many, charts: manyCharts });
  assert.match(sets, /GPUs 1–4/);
  assert.match(sets, /GPU 5</);
  assert.equal((sets.match(/<figure/g) || []).length, 2);
  const empty = hardware.render({ charts: {} });
  assert.match(empty, /No GPU sensor readings/);
  assert.match(empty, /No AMD, Intel or NVIDIA GPUs found/);
  assert.match(empty, /No IPMI readings/);
});

test('analysis tables and events', () => {
  const events = [{ ts: 1, kind: 'first observed', version: '1', provenance: 'detected' },
    { ts: 2, kind: 'config', version: '1', provenance: 'detected', config_changes: { threads: { before: 1, after: 2 } } }];
  const html = analysis.render({ concurrency: [{ running: 1, decode: { n: 3, mean: 100, p95: 110, max: 120 }, prefill: { n: 0 }, mixed_decode: { n: 0 }, mixed_prefill: { n: 0 } }], activity: { active_pct: 50 },
    by_version: { '1': { decode: { mean: 100, p95: 120, n: 3 }, prefill: { mean: 900, p95: 1000 } } }, scheduler: { e: { steps_decode: 4 } }, events });
  assert.match(html, /threads: 1 → 2/);
  assert.match(html, /Config change/);
  assert.match(html, /tag first-observed/);
  assert.ok(html.indexOf('Config change') < html.indexOf('First seen'));
  assert.match(html, /Decode only/);
  assert.match(analysis.render({}), /No engine starts recorded/);
  assert.match(analysis.render({}), /No decode or prefill in this period/);
  assert.match(analysis.eventsTable([{ ts: 1, kind: 'odd', version: 'x', provenance: 'y' }]), /odd/);
});

const configData = () => ({
  config_files: [{ path: '/c/tp2.radiance.yaml', ts: 30, sha256: 'b' }, { path: '/t/gemma3.jinja', ts: 20, sha256: 't' },
    { path: '/c/tp2.radiance.yaml', ts: 10, sha256: 'a' }],
  config_diff: { path: '/c/tp2.radiance.yaml', before: 10, after: 30, lines: ['@@ -1 +1 @@', ' models:', '-  tp: 1', '+  tp: 2 <b>'] },
});

test('analysis configuration file card and difference view', () => {
  const html = analysis.render(configData());
  assert.match(html, /Engine configuration files/);
  assert.match(html, /<span class="del">-  tp: 1<\/span>/);
  assert.match(html, /<span class="add">\+  tp: 2 &lt;b&gt;<\/span>/);
  assert.match(html, /<span class="hunk">@@ -1 \+1 @@<\/span>/);
  assert.match(html, /<option value="\/t\/gemma3.jinja">/);
  assert.match(analysis.render({}), /No configuration file read yet/);
  assert.match(analysis.diffHtml({ path: '/c', before: null, after: 1, lines: ['+a'] }), /first version/);
  assert.match(analysis.diffHtml({ path: '/c', before: 1, after: 1, lines: [] }), /No difference/);
  assert.match(analysis.diffHtml({ path: '/c', before: 1, after: 2, lines: [], note: 'Too large to compare: 9 lines.' }), /Too large to compare/);
  const versions = analysis.versionOptions(configData().config_files, '/c/tp2.radiance.yaml', 10);
  assert.equal((versions.match(/<option/g) || []).length, 2);
  assert.match(versions, /<option value="10" selected>/);
});

test('analysis mount fetches the chosen difference', async () => {
  const d = configData();
  const root = new FakeElement();
  const path = new FakeElement({ value: '/c/tp2.radiance.yaml' });
  const after = new FakeElement({ value: '30' });
  const before = new FakeElement({ value: '' });
  const out = new FakeElement();
  Object.assign(root.children, { '#configPath': path, '#configAfter': after, '#configBefore': before, '#configDiff': out });
  const urls = [];
  const fetchImpl = async (url) => {
    urls.push(url);
    if (urls.length === 3) return { ok: false, status: 400, json: async () => ({ error: 'no version' }) };
    return { ok: true, json: async () => ({ path: '/x', before: null, after: 20, lines: ['+changed'] }) };
  };
  analysis.mount(root, d, { fetch: fetchImpl });
  await after.onchange();
  assert.equal(urls[0], '/api/config-diff?path=%2Fc%2Ftp2.radiance.yaml&after=30');
  assert.match(out.innerHTML, /\+changed/);
  path.value = '/t/gemma3.jinja';
  await path.onchange();
  assert.match(after.innerHTML, /<option value="20" selected>/);
  assert.equal(urls[1], '/api/config-diff?path=%2Ft%2Fgemma3.jinja&after=20');
  before.value = '10';
  await before.onchange();
  assert.match(out.innerHTML, /no version/);
  analysis.mount(new FakeElement(), {}, {}); // no configuration card: nothing to wire
});

test('the chosen difference stays across reloads while its versions exist', async () => {
  const d = configData();
  const root = new FakeElement();
  const field = (value) => new FakeElement({ value });
  const [path, after, before, out] = [field('/c/tp2.radiance.yaml'), field('30'), field('10'), new FakeElement()];
  Object.assign(root.children, { '#configPath': path, '#configAfter': after, '#configBefore': before, '#configDiff': out });
  const answers = [];
  const ctx = { ui: { requests: {}, config: null }, fetch: () => new Promise((resolve) => answers.push((line) =>
    resolve({ ok: true, json: async () => ({ path: '/c', before: 10, after: 30, lines: [line] }) }))) };
  analysis.mount(root, d, ctx);
  const first = after.onchange();
  const second = before.onchange();
  answers[1]('+second');
  await second;
  answers[0]('+first'); // the slower answer to an older choice
  await first;
  assert.match(out.innerHTML, /\+second/);
  const html = analysis.render(d, ctx);
  assert.match(html, /\+second/);
  assert.match(html, /id="configBefore"><option value="">.*<option value="10" selected>/);
  d.config_files.pop(); // the version it compares with is gone: back to the newest difference
  assert.match(analysis.render(d, ctx), /tp: 2/);
  assert.doesNotMatch(analysis.render(d, ctx), /\+second/);
});

test('analysis settings comparison and change list', () => {
  const speed = (mean) => ({ n: 10, mean, p95: mean + 5 });
  const d = {
    setting_options: { 'cpu.governor': ['"performance"', '"powersave"'], 'cpu.boost': ['1', '0'], 'cpu.fixed': ['1'] },
    compare_keys: ['cpu.boost', 'cpu.governor'],
    comparison: { key: 'cpu.governor', power_source: 'estimate', rows: [
      { value: '"powersave"', seconds: 150, working_seconds: 60, decode: speed(100), prefill: { n: 0 }, working_watts: 300, idle_watts: 90, kwh: 0.01, out_tokens: 10, tokens_per_joule: 0.25 },
      { value: null, seconds: 0, working_seconds: 0, decode: { n: 0 }, prefill: { n: 0 }, working_watts: null, idle_watts: null, kwh: null, out_tokens: 0, tokens_per_joule: null }] },
    settings_changes: { rows: [{ ts: 1, source: 'cpu', key: 'cpu.governor', value: 'powersave' },
      { ts: 2, source: 'gpu', key: 'gpu.x', value: { a: 1 } }, { ts: 3, source: 'cpu', key: 'cpu.boost', value: null }], next_offset: 200 },
  };
  const html = analysis.render(d);
  assert.match(html, /Compare one setting/);
  assert.match(html, /id="compareKey" type="search"[^>]*value="cpu.governor"/);
  assert.match(html, />powersave<\/span><\/td><td>2.5 min<\/td><td>60 s<\/td><td>100<\/td><td>105<\/td><td>—<\/td><td>—<\/td><td>300 W<\/td><td>90 W<\/td><td>10<\/td><td>0.25<\/td>/);
  assert.match(html, />not reported<\/span><\/td><td>0 s<\/td>/);
  assert.match(html, /<th>Working time<\/th>[\s\S]*<th>Working power<\/th><th>Idle power<\/th>/);
  assert.match(html, /while the engine worked/);
  assert.match(html, /Wall power from the estimate/);
  assert.match(html, /Settings changes/);
  assert.match(html, />cpu.governor<\/span><\/td><td><span class="clip value" tabindex="0">powersave<\/span>/);
  assert.match(html, />\{&quot;a&quot;:1\}<\/span>/);
  assert.match(html, />cpu.boost<\/span><\/td><td><span class="clip value" tabindex="0">not reported<\/span>/);
  assert.match(html, /The list holds the newest 200 changes/);
  assert.doesNotMatch(html, /Other model working/); // one model: no column
  const twoModels = analysis.render({ ...d, comparison: { ...d.comparison, rows: [{ ...d.comparison.rows[0], shared_pct: 40 }, d.comparison.rows[1]] } });
  assert.match(twoModels, /<th>Other model working<\/th>/);
  assert.match(twoModels, /<td>40%<\/td>/);
  assert.match(twoModels, /whole host's/);
  const sensor = analysis.render({ ...d, comparison: { ...d.comparison, power_source: 'meter' }, settings_changes: { rows: [] } });
  assert.match(sensor, /Wall power from the power meter\./);
  assert.doesNotMatch(html + sensor, /≈/); // one source for the whole table: nothing to tell apart
  const mixed = analysis.render({ ...d, comparison: { ...d.comparison, power_source: 'mixed', rows: [
    { ...d.comparison.rows[0], working_estimated: true, idle_estimated: false },
    { ...d.comparison.rows[0], working_estimated: false, idle_estimated: true }, d.comparison.rows[1]] } });
  assert.match(mixed, /<td>≈300 W<\/td><td>90 W<\/td><td>10<\/td><td>≈0.25<\/td>/);
  assert.match(mixed, /<td>300 W<\/td><td>≈90 W<\/td><td>10<\/td><td>0.25<\/td>/);
  assert.match(mixed, /Wall power from the power meter, or from the estimate for the time without a meter\. A "≈" marks/);
  assert.match(sensor, /No settings changes in this period/);
  const none = analysis.render({ setting_options: d.setting_options, compare_keys: d.compare_keys });
  assert.match(none, /Choose a setting to compare its values\. The list holds the settings that changed in this period/);
  const unchanged = analysis.render({ setting_options: d.setting_options, compare_keys: [] });
  assert.match(unchanged, /No setting changed in this period/);
  assert.doesNotMatch(unchanged, /id="compareKey"/);
  // A setting chosen in a longer range stays in the box, so the user can still clear it.
  assert.match(analysis.render({ ...d, compare_keys: [] }), /id="compareKey" type="search"[^>]*value="cpu.governor"/);
  assert.match(analysis.render({}), /No settings logged yet/);

  const root = new FakeElement();
  const pick = new FakeElement({ value: '' });
  const list = new FakeElement({ hidden: true });
  Object.assign(root.children, { '#compareKey': pick, '#compareKeyList': list });
  const chosen = [];
  analysis.mount(root, d, { compare: (key) => chosen.push(key) });
  pick.onfocus();
  assert.match(list.innerHTML, /cpu.boost[\s\S]*cpu.governor/);
  assert.doesNotMatch(list.innerHTML, /cpu.fixed/); // it held one value in the range
  pick.value = 'boost';
  pick.oninput();
  pick.onkeydown({ key: 'Enter', preventDefault() {} });
  assert.deepEqual(chosen, ['cpu.boost']);
});

const row = (ts, key, value, source = 'cpu') => ({ ts, source, key, value });
const box = (ids = {}, lists = {}) => {
  const b = new FakeElement();
  Object.assign(b.children, ids);
  Object.assign(b.lists, lists);
  const root = new FakeElement();
  root.children['#changes'] = b;
  return { root, box: b };
};

test('analysis settings changes: hidden rows show on demand, with unhide', async () => {
  const d = { settings_changes: { rows: [row(2, 'cpu.governor', 'x')], hidden: ['noise', 'elsewhere'], hidden_rows: [row(1, 'noise', '0/24')] } };
  const html = analysis.render(d);
  assert.match(html, /data-hide="cpu.governor"/);
  assert.match(html, /id="chgHidden"[^>]*>show hidden \(1\)</);
  assert.doesNotMatch(html, /0\/24|data-show/);
  const ui = { page: 0, pageSize: 10 };
  const toggle = new FakeElement();
  const hide = new FakeElement({ dataset: { hide: 'cpu.governor' } });
  const show = new FakeElement({ dataset: { show: 'noise' } });
  const page = box({ '#chgHidden': toggle }, { '[data-hide]': [hide], '[data-show]': [show] });
  const saved = [];
  let refreshed = 0;
  const ctx = { ui: { changes: ui }, save: async (v) => { saved.push(v); return { ok: saved.length !== 3 }; }, refresh: async () => { refreshed++; } };
  analysis.mount(page.root, d, ctx);
  toggle.onclick();
  assert.equal(ui.showHidden, true);
  assert.match(page.box.innerHTML, /hide hidden[\s\S]*cpu.governor[\s\S]*<tr class="is-hidden">[\s\S]*0\/24[\s\S]*data-show="noise"[^>]*>unhide</);
  await hide.onclick();
  await show.onclick();
  assert.deepEqual(saved, [{ hidden_setting_keys: ['noise', 'elsewhere', 'cpu.governor'] }, { hidden_setting_keys: ['elsewhere'] }]);
  assert.equal(refreshed, 2);
  await hide.onclick();  // a refused save does not refresh
  assert.equal(refreshed, 2);
  assert.doesNotMatch(analysis.render({ settings_changes: { rows: [], hidden: [] } }), /chgHidden/);
});

test('analysis settings changes: add a change of your own', async () => {
  const d = { range: { start: Date.parse('2000-01-01T00:00') / 1000, end: 2e9 },
    settings_changes: { rows: [], hidden: ['secret'], user_keys: ['agents.md', 'harness'] } };
  assert.match(analysis.render(d), /id="chgAdd"/);
  const ui = { page: 2, pageSize: 10 };
  const controls = Object.fromEntries(['#chgAdd', '#chgTime', '#chgKey', '#chgValue', '#chgSave', '#chgCancel'].map((id) => [id, new FakeElement()]));
  const page = box(controls);
  const sent = [];
  let reply = { ok: false, error: 'no <room>' };
  let refreshed = 0;
  const ctx = { ui: { changes: ui }, addChange: async (c) => { sent.push(c); return reply; }, refresh: async () => { refreshed++; } };
  analysis.mount(page.root, d, ctx);
  controls['#chgAdd'].onclick();
  const html = page.box.innerHTML;
  assert.match(html, /<tr class="draft" data-id="draft">[\s\S]*type="datetime-local"[\s\S]*<td>user<\/td>[\s\S]*list="chgKeys"[\s\S]*id="chgSave"/);
  assert.match(html, /<datalist id="chgKeys"><option value="agents.md"><\/option><option value="harness">/);
  assert.match(ui.draft.time, /^\d{4}-\d\d-\d\dT\d\d:\d\d$/);

  await controls['#chgSave'].onclick();  // nothing typed yet
  assert.equal(sent.length, 0);
  assert.match(page.box.innerHTML, /Enter a time, a key and a value/);

  const type = (id, value) => { controls[id].value = value; controls[id].oninput(); };
  type('#chgTime', '2026-12-22T10:00');
  type('#chgKey', ' harness ');
  type('#chgValue', 'pi "now"');
  assert.match(analysis.render(d, ctx), /value="pi &quot;now&quot;"/);  // a reload keeps what was typed
  await controls['#chgSave'].onclick();
  assert.deepEqual(sent[0], { ts: Date.parse('2026-12-22T10:00') / 1000, key: 'harness', value: 'pi "now"' });
  assert.match(page.box.innerHTML, /no &lt;room&gt;/);
  assert.equal(refreshed, 0);

  reply = { ok: true };
  let prevented = false;
  await controls['#chgValue'].onkeydown({ key: 'a' });
  await controls['#chgValue'].onkeydown({ key: 'Enter', preventDefault: () => { prevented = true; } });
  assert.equal(sent.length, 2);
  assert.ok(prevented);
  assert.equal(ui.draft, null);
  assert.equal(ui.page, 0);
  assert.equal(refreshed, 1);
  assert.equal(ui.note, '');

  for (const [time, key, note] of [['1999-01-01T00:00', 'k', /outside the range/], ['2020-01-01T00:00', 'secret', /key is hidden/]]) {
    controls['#chgAdd'].onclick();
    Object.assign(ui.draft, { time, key, value: 'v' });
    await controls['#chgSave'].onclick();
    assert.match(ui.note, note);
  }
  controls['#chgAdd'].onclick();
  controls['#chgCancel'].onclick();
  assert.equal(ui.draft, null);
});

test('analysis settings changes: edit and delete your own rows', async () => {
  const at = Date.parse('2026-12-22T10:00:30') / 1000;
  const d = { settings_changes: { rows: [row(at - 100, 'cpu.governor', 'x'), row(at, 'harness', 'pi', 'user')], hidden: [], user_keys: ['harness'] } };
  const html = analysis.render(d);
  assert.match(html, /data-hide="cpu.governor"/);
  assert.doesNotMatch(html, /data-hide="harness"/);
  assert.match(html, new RegExp(`data-edit="${at}" data-key="harness"[^>]*>edit<`));

  const ui = { page: 0, pageSize: 10 };
  const controls = Object.fromEntries(['#chgAdd', '#chgTime', '#chgKey', '#chgValue', '#chgSave', '#chgCancel', '#chgDelete'].map((id) => [id, new FakeElement()]));
  const edit = new FakeElement({ dataset: { edit: String(at), key: 'harness' } });
  const page = box(controls, { '[data-edit]': [edit] });
  const added = [];
  let reply = { ok: true };
  let sure = false;
  const asked = [];
  let refreshed = 0;
  const ctx = { ui: { changes: ui }, addChange: async (c) => { added.push(c); return reply; }, confirm: (text) => { asked.push(text); return sure; },
    refresh: async () => { refreshed++; } };
  analysis.mount(page.root, d, ctx);
  edit.onclick();
  assert.deepEqual(ui.draft, { time: '2026-12-22T10:00', key: 'harness', value: 'pi', old: { ts: at, key: 'harness' }, was: '2026-12-22T10:00' });
  const open = page.box.innerHTML;
  assert.match(open, /renames all your rows/);
  assert.match(open, /<tr class="draft" data-id="draft">[\s\S]*value="pi"[\s\S]*id="chgSave"[\s\S]*id="chgDelete"[^>]*aria-label="Delete this change"/);
  assert.doesNotMatch(open, /data-edit=/);  // the row is replaced, not repeated

  await controls['#chgSave'].onclick();  // the time was not touched: it keeps its seconds
  assert.deepEqual(added[0], { ts: at, key: 'harness', value: 'pi', old: { ts: at, key: 'harness' } });
  assert.equal(ui.draft, null);

  edit.onclick();
  controls['#chgTime'].value = '2026-12-22T09:00';
  controls['#chgTime'].oninput();
  await controls['#chgSave'].onclick();
  assert.equal(added[1].ts, Date.parse('2026-12-22T09:00') / 1000);

  edit.onclick();
  await controls['#chgDelete'].onclick();  // not confirmed
  assert.equal(added.length, 2);
  assert.match(asked[0], /harness: pi/);
  sure = true;
  reply = { ok: false, error: 'That change is not there any more.' };
  await controls['#chgDelete'].onclick();
  assert.match(page.box.innerHTML, /not there any more/);
  reply = { ok: true };
  await controls['#chgDelete'].onclick();
  assert.deepEqual(added.at(-1), { delete: { ts: at, key: 'harness' } });
  assert.equal(ui.draft, null);
  assert.equal(refreshed, 3);

  edit.onclick();
  controls['#chgAdd'].onclick();  // adding leaves the edit
  assert.equal(ui.draft.old, undefined);
  // An edited row that is no longer listed still shows its fields.
  Object.assign(ui.draft, { old: { ts: 1, key: 'gone' } });
  assert.match(analysis.render(d, ctx), /<tr class="draft" data-id="draft">/);
});

test('analysis long keys and values show in full on hover only when cut off', () => {
  const d = { settings_changes: { rows: [row(1, 'agents.md', 'did <x>', 'user')], hidden: [] } };
  assert.match(analysis.render(d), /<span class="clip value" tabindex="0">did &lt;x&gt;<\/span>/);
  const cut = new FakeElement({ textContent: 'long text', scrollWidth: 900, clientWidth: 300, getBoundingClientRect: () => ({ left: 990, bottom: 20 }) });
  const whole = new FakeElement({ textContent: 'short', scrollWidth: 10, clientWidth: 300 });
  const tip = new FakeElement({ hidden: true, offsetWidth: 400, style: {} });
  const root = new FakeElement();
  root.lists['.clip'] = [cut, whole];
  analysis.mount(root, d, { tooltip: tip, width: 1000 });
  whole.onmouseenter();
  assert.equal(tip.hidden, true);
  cut.onmouseenter();
  assert.equal(tip.hidden, false);
  assert.equal(tip.textContent, 'long text');
  assert.equal(tip.style.left, '588px');
  assert.equal(tip.style.top, '26px');
  cut.onmouseleave();
  assert.equal(tip.hidden, true);
  cut.onfocus();
  assert.equal(tip.hidden, false);
  cut.onblur();
  assert.equal(tip.hidden, true);
});

test('analysis settings changes are paged, newest first, ten at a time', () => {
  const rows = Array.from({ length: 25 }, (_, i) => ({ ts: i + 1, source: 'cpu', key: 'k' + i, value: i }));
  const d = { settings_changes: { rows, hidden: [] } };
  const ui = { page: 0, pageSize: 10 };
  const html = analysis.render(d, { ui: { changes: ui } });
  assert.match(html, /Page 1 of 3/);
  assert.match(html, />k24<\/span>/);
  assert.doesNotMatch(html, />k14<\/span>/);
  assert.match(html, /25 changes\./);
  assert.match(analysis.render(d), /Page 1 of 3/);  // no paging state given: ten per page
  const box = new FakeElement();
  const root = new FakeElement();
  root.children['#changes'] = box;
  const controls = { '#chgSize': new FakeElement(), '#chgPrev': new FakeElement(), '#chgNext': new FakeElement() };
  Object.assign(box.children, controls);
  analysis.mount(root, d, { ui: { changes: ui } });
  controls['#chgNext'].onclick();
  assert.equal(ui.page, 1);
  assert.match(box.innerHTML, /Page 2 of 3/);
  assert.match(box.innerHTML, />k14<\/span>/);
  controls['#chgSize'].onchange({ target: { value: '50' } });
  assert.deepEqual([ui.pageSize, ui.page], [50, 0]);
  assert.match(box.innerHTML, /Page 1 of 1/);
});

const settingsData = (overrides = {}) => ({
  version: '2.5.0', latest: { version: '2.8', started_at: 1, uptime_s: 30 },
  status: { ok: true, last: 1, powercap_error: 'Permission denied', powercap_domains: [], config_source: 'engine live response' },
  settings: { estimate_board_w: 20, estimate_other_w: 12.5, estimate_efficiency_mode: 'fixed',
    estimate_efficiency_pct: 90, cents_per_kwh: null, power_sensor: 'gone',
    chart_limits: { decode: [0, 500] }, historical_labels: { a: '1' } },
  sensors: [{ id: 's1', driver: 'psu', label: 'in', measurement: 'input', watts: 300 }],
  epochs: [{ epoch: 'e1', ts: 1, version: 'unknown', provenance: 'unknown' }],
  ...overrides,
});

test('settings version labels list only starts without a detected version', () => {
  const found = { epoch: 'e2', ts: 2, version: '2.8.0', provenance: 'detected' };
  const named = { epoch: 'e3', ts: 3, version: '2.4.1', provenance: 'user label' };
  const html = settings.labelForm({ epochs: [found, named] });
  assert.match(html, /value="e3"/);
  assert.doesNotMatch(html, /value="e2"/);
  assert.equal(settings.labelForm({ epochs: [found] }), '');
  assert.equal(settings.labelForm({}), '');
});

test('settings chart ranges take the full row when there is no version label card', () => {
  const found = { epoch: 'e2', ts: 2, version: '2.8.0', provenance: 'detected' };
  const alone = settings.render(settingsData({ epochs: [found] }));
  assert.match(alone, /class="form-grid quarters"/);
  assert.doesNotMatch(alone, /<div class="grid"><section class="card "><h2>Chart ranges/);
  const paired = settings.render(settingsData());
  assert.match(paired, /<div class="grid"><section class="card "><h2>Chart ranges/);
  assert.match(paired, /class="form-grid half"/);
});

test('settings render', () => {
  const html = settings.render(settingsData());
  assert.match(html, /setup\.sh/);
  assert.match(html, /Previously selected sensor \(unavailable\)/);
  assert.match(html, /<option value="fixed" selected>/);
  assert.doesNotMatch(html, /GPU assignments|Whole-system power sensor|Engine identity names/);
  // One save button for the page, off until something changes.
  assert.equal((html.match(/<button class="primary"/g) || []).length, 1);
  assert.match(html, /<button class="primary" id="save" disabled>/);
  // A meter replaces the modeled inputs.
  assert.match(html, /id="modeled" hidden/);
  assert.match(html, /class="form-grid half"/);
  assert.match(html, /value="500"/);
  assert.doesNotMatch(html, /GPU count|estimate_gpu_count/);
  const other = settings.render(settingsData({ status: { ok: false, error: 'down', bmc_last: 1, powercap_domains: ['package-0'], power_error: 'gone' },
    settings: { ...settingsData().settings, power_sensor: '', chart_limits: {} }, latest: {} }));
  assert.doesNotMatch(other, /id="modeled" hidden/);
  assert.match(other, /Unavailable: down/);
  assert.match(other, /Reading package-0/);
  assert.doesNotMatch(other, /setup\.sh/);
  assert.match(settings.statusCard({ status: { powercap_error: 'odd' } }), /odd/);
  assert.match(settings.statusCard({}), /No counters found/);
  assert.match(settings.statusCard({}), /Settings log<\/td><td>Not read yet/);
  assert.match(settings.statusCard({ status: { settings_last: 1 } }), /Settings log<\/td><td>Last read /);
  assert.match(settings.statusCard({ status: { settings_last: 1, settings_error: 'gpu 2f:00: Permission denied' } }),
    /Settings log<\/td><td>gpu 2f:00: Permission denied/);
});

function control(name, value, dataset = {}) {
  return new FakeElement({ value, dataset: { field: name, ...dataset } });
}

function formRoot(fields) {
  const root = new FakeElement();
  root.lists['[data-field]'] = fields;
  return root;
}

const limit = (key, end, value) => control('chart_limits', value, { limit: key, end });

test('settings collect posts only the changed fields', () => {
  const d = settingsData({ settings: { ...settingsData().settings, chart_limits: { decode: [0, 500], prefillRate: [1, 2] } } });
  const rate = control('cents_per_kwh', '15', { number: '' });
  const board = control('estimate_board_w', '', { number: '' });
  assert.deepEqual(settings.collect([rate], [rate], d), { cents_per_kwh: 15 });
  assert.deepEqual(settings.collect([board], [board], d), { estimate_board_w: null });
  const source = control('power_sensor', 's1');
  assert.deepEqual(settings.collect([source], [source], d), { power_sensor: 's1' });
  // A changed range keeps the other chart's saved range; an emptied one is removed.
  const lo = limit('decode', 'min', '');
  const hi = limit('decode', 'max', '400');
  assert.deepEqual(settings.collect([hi], [lo, hi], d), { chart_limits: { decode: [0, 400], prefillRate: [1, 2] } });
  const gone = limit('decode', 'max', '');
  assert.deepEqual(settings.collect([gone], [lo, gone], d), { chart_limits: { prefillRate: [1, 2] } });
  const epoch = control('label_epoch', '');
  const version = control('label_version', ' 2.4.1 ');
  assert.deepEqual(settings.collect([version], [epoch, version], d), { error: 'Select an engine start first.' });
  epoch.value = 'e1';
  assert.deepEqual(settings.collect([epoch, version], [epoch, version], d), { historical_labels: { a: '1', e1: '2.4.1' } });
  // An empty box used to save "unknown" silently; the placeholder looked like a typed value.
  version.value = ' ';
  assert.deepEqual(settings.collect([epoch], [epoch, version], d), { error: 'Type a version first.' });
});

test('settings mount enables save for changes, posts them and reports', async () => {
  const d = settingsData();
  const source = control('power_sensor', '');
  const rate = control('cents_per_kwh', '', { number: '' });
  const epoch = control('label_epoch', '');
  const version = control('label_version', '');
  const button = new FakeElement({ disabled: true });
  const status = new FakeElement();
  const modeled = new FakeElement({ hidden: false });
  const root = formRoot([source, rate, epoch, version]);
  Object.assign(root.children, { '#save': button, '#saveStatus': status, '#modeled': modeled });
  let refreshed = 0;
  const posted = [];
  const fresh = new FakeElement();
  const ctx = {
    save: async (b) => { posted.push(b); if (posted.length === 3) throw new Error('offline'); return posted.length === 1 ? { ok: true } : { ok: false, error: 'bad' }; },
    // The refresh redraws the page; the message goes to the new status element.
    refresh: async () => { refreshed++; root.children['#saveStatus'] = fresh; },
  };
  settings.mount(root, d, ctx);
  source.value = 's1';
  source.onchange();
  assert.deepEqual([button.disabled, modeled.hidden], [false, true]);
  source.value = '';
  source.onchange();
  assert.deepEqual([button.disabled, modeled.hidden], [true, false]);
  rate.value = '30';
  rate.oninput();
  await button.onclick();
  assert.deepEqual(posted[0], { cents_per_kwh: 30 });
  assert.deepEqual([fresh.textContent, fresh.className, refreshed], ['Saved', 'save-status ok', 1]);
  root.children['#saveStatus'] = status;
  await button.onclick();
  assert.deepEqual([status.className, status.textContent, button.disabled], ['save-status bad', 'bad', false]);
  await button.onclick();
  assert.deepEqual([status.textContent, button.disabled], ['offline', false]);
  version.value = '2.4.1';
  version.oninput();
  await button.onclick();
  assert.equal(status.textContent, 'Select an engine start first.');
  assert.equal(posted.length, 3);
  settings.mount(new FakeElement(), d, ctx); // nothing to wire before the page is drawn
});

// --- network power meter ---

const kinds = [
  { type: 'shelly', label: 'Shelly plug', defaults: { auth: 'none', user: 'admin', power_path: ['apower'], power_unit: 'W', energy_path: ['aenergy', 'total'], energy_unit: 'Wh' } },
  { type: 'http', label: 'Other', defaults: {} },
];
const meterData = (saved = null, sensor = settings.NETWORK_METER) => settingsData({ meter_kinds: kinds,
  settings: { ...settingsData().settings, power_sensor: sensor, power_meter: saved } });

test('settings shows the form of a network meter only when that source is chosen, and never a password', () => {
  const fresh = settings.powerForm(meterData());
  assert.match(fresh, /<div id="meter">/);
  assert.match(fresh, /<option value="meter:network" selected>/);
  assert.doesNotMatch(fresh, /Previously selected sensor|Estimate to compare/);
  assert.match(fresh, /id="modeled" hidden/);
  assert.match(fresh, /<option value="\[&quot;apower&quot;\]" selected>apower<\/option>/);
  assert.match(settings.powerForm(meterData(null, '')), /<div id="meter" hidden>/);
  const saved = settings.powerForm(meterData({ type: 'http', url: 'http://10.0.0.5/"x', auth: 'digest', user: 'admin', secret_set: true,
    power_path: ['a', 0], energy_path: [], power_unit: 'kW', energy_unit: 'kWh' }));
  assert.match(saved, /value="http:\/\/10\.0\.0\.5\/&quot;x"/);
  assert.match(saved, /placeholder="saved; type to replace"/);
  assert.match(saved, /selected>a › 0</);
});

test('the field choices show each number of the reply and keep the chosen field', () => {
  const found = [{ path: ['apower'], value: 81.5 }, { path: ['sw:0', '<b>'], value: 2 }];
  const html = settings.pathOptions(found, ['apower'], 'None');
  assert.match(html, /selected>apower = 81\.5</);
  assert.match(html, /sw:0 › &lt;b&gt; = 2/);
  assert.equal((html.match(/<option/g) || []).length, 3);
  assert.match(settings.pathOptions(found, ['gone'], 'None'), /selected>gone</);
  assert.match(settings.pathOptions(found, undefined, 'None'), /value="\[\]" selected>None/);
});

const meterControls = (values = {}) => Object.entries({ type: 'shelly', url: '10.0.0.5', auth: 'none', user: '', secret: '',
  power_path: '["apower"]', energy_path: '[]', power_unit: 'W', energy_unit: 'Wh', ...values })
  .map(([part, value]) => control('power_meter', value, { part }));

test('settings collect sends the whole meter, without an untouched password, and only while that source is chosen', () => {
  const source = control('power_sensor', settings.NETWORK_METER);
  const parts = meterControls();
  const meter = { type: 'shelly', url: '10.0.0.5', auth: 'none', user: '', power_path: ['apower'], energy_path: [], power_unit: 'W', energy_unit: 'Wh' };
  assert.deepEqual(settings.collect([source], [source, ...parts], meterData()), { power_sensor: settings.NETWORK_METER, power_meter: meter });
  assert.deepEqual(settings.collect([parts[1]], [source, ...parts], meterData()), { power_meter: meter });
  assert.equal(settings.meterOf(meterControls({ secret: 'pw' })).secret, 'pw');
  source.value = '';
  assert.deepEqual(settings.collect([source, parts[1]], [source, ...parts], meterData()), { power_sensor: '' });
});

test('the meter test shows the reply, fills the fields and reports a failure', async () => {
  const source = control('power_sensor', '');
  const parts = meterControls({ type: 'http' });
  const part = (name) => parts.find((f) => f.dataset.part === name);
  const root = formRoot([source, ...parts]);
  const nodes = { '#save': new FakeElement(), '#saveStatus': new FakeElement(), '#modeled': new FakeElement(), '#meter': new FakeElement({ hidden: true }),
    '#meterTest': new FakeElement(), '#meterStatus': new FakeElement(), '#meterReply': new FakeElement({ hidden: true }) };
  Object.assign(root.children, nodes);
  const answers = [{ reply: { apower: 5 }, fields: [{ path: ['apower'], value: 5 }] }, { reply: [], fields: [] }];
  const asked = [];
  settings.mount(root, meterData(null, ''), { testMeter: async (m) => { asked.push(m); if (!answers.length) throw new Error('Cannot reach the meter'); return answers.shift(); } });
  source.value = settings.NETWORK_METER;
  source.onchange();
  assert.deepEqual([nodes['#meter'].hidden, nodes['#modeled'].hidden, nodes['#save'].disabled], [false, true, false]);
  part('type').value = 'shelly';
  part('type').onchange();
  assert.deepEqual([part('user').value, part('energy_unit').value], ['admin', 'Wh']);
  assert.match(part('energy_path').innerHTML, /selected>aenergy › total</);
  // Back on the estimate, what was typed for the meter is nothing to save.
  source.value = '';
  source.onchange();
  assert.equal(nodes['#save'].disabled, true);
  source.value = settings.NETWORK_METER;
  source.onchange();
  await nodes['#meterTest'].onclick();
  assert.equal(asked[0].type, 'shelly');
  assert.match(nodes['#meterReply'].textContent, /"apower": 5/);
  assert.equal(nodes['#meterReply'].hidden, false);
  assert.match(part('power_path').innerHTML, /selected>apower = 5</);
  assert.match(nodes['#meterStatus'].textContent, /Connected\. Check/);
  await nodes['#meterTest'].onclick();
  assert.match(nodes['#meterStatus'].textContent, /holds no numbers/);
  await nodes['#meterTest'].onclick();
  assert.deepEqual([nodes['#meterStatus'].textContent, nodes['#meterStatus'].className, nodes['#meterTest'].disabled],
    ['Cannot reach the meter', 'save-status bad', false]);
});

test('the power card compares the meter counter with the readings only', () => {
  const check = { seconds: 7200, since: 1, counter_kwh: 2, measured_kwh: 2.01 };
  const html = overview.powerCard({ estimate: { latest: estimate, check } });
  assert.match(html, /Meter counter <b>2 kWh<\/b>/);
  assert.match(html, /Readings <b>2\.01 kWh<\/b> \(\+0\.5%\)/);
  assert.doesNotMatch(html, /Estimate <b>/);
  const small = overview.meterCheck({ ...check, counter_kwh: .004, measured_kwh: .001 });
  assert.doesNotMatch(small, /%/);
  assert.equal(overview.meterCheck(null), '');
});
