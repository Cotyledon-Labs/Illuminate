// Small HTML builders. Every value passes through esc().

import { display, esc, fmt, label, timeText } from './format.js';
import { chartCard } from './chart.js';

export function card(title, body, { id = '', cls = '' } = {}) {
  return `<section class="card ${cls}"${id ? ` id="${esc(id)}"` : ''}>${title ? `<h2>${esc(title)}</h2>` : ''}${body}</section>`;
}

// A card whose header opens and closes it. Closed unless main.js finds its data-id open in the page.
export function collapsibleCard(title, body, id) {
  return `<section class="card collapsible"><details data-id="${esc(id)}"><summary><h2>${esc(title)}</h2></summary>${body}</details></section>`;
}

// Concurrency table columns: the pure-workload group and the mixed group for each metric.
const CONCURRENCY = {
  decode: { title: 'Decode tok/s', pure: 'decode', pureLabel: 'Decode only', mixed: 'mixed_decode' },
  prefill: { title: 'Prefill tok/s', pure: 'prefill', pureLabel: 'Prefill only', mixed: 'mixed_prefill' },
};

// Engine throughput is the total over all running requests; the small line is each request's share.
function statCells(s, running) {
  return ['mean', 'p95', 'max'].map((k, i) => {
    const each = running > 1 && Number.isFinite(s?.[k]) ? `<small>${esc(fmt(s[k] / running, 0))} each</small>` : '';
    return `<td${i ? '' : ' class="group-start"'}>${esc(fmt(s?.[k], 0))}${each}</td>`;
  }).join('');
}

export function concurrencyTable(rows, metric) {
  const g = CONCURRENCY[metric];
  if (!rows.some((r) => r[g.pure]?.n || r[g.mixed]?.n)) return `<p class="empty">No ${esc(metric)} in this period.</p>`;
  const sub = '<th class="group-start">Mean</th><th>P95</th><th>Peak</th>';
  const body = rows.map((r) => `<tr><td class="level">${esc(r.running)}</td>${statCells(r[g.pure], r.running)}${statCells(r[g.mixed], r.running)}</tr>`).join('');
  return `<div class="table-wrap"><h3>${esc(g.title)}</h3><table class="concurrency"><thead>` +
    `<tr><th rowspan="2">Running</th><th colspan="3" class="group-start">${esc(g.pureLabel)}</th><th colspan="3" class="group-start">Mixed</th></tr><tr>${sub}${sub}</tr>` +
    `</thead><tbody>${body}</tbody></table></div>`;
}

export function concurrencyCard(d) {
  const rows = d.concurrency || [];
  if (!rows.length) return '';
  const long = d.range && d.range.end - d.range.start > 6 * 3600;
  const p95 = long ? ' P95 covers every second of the range; on ranges over 6 hours it comes from 1% wide histograms, so it is within 0.5%.' : ' P95 covers every second of the range.';
  return card('Throughput by running requests',
    `<div class="concurrency-tables">${concurrencyTable(rows, 'decode')}${concurrencyTable(rows, 'prefill')}</div>` +
    `<p class="muted">Each value is the engine's total over all running requests. The small line under it divides the total by the number of running requests. Each reading counts at its own number of running requests. Mixed means the engine decoded and prefilled in the same reading.${p95}</p>`,
    { id: 'concurrency' });
}

export const PAGE_SIZES = [10, 25, 50, 100];

// One page of `rows` for the paging state `ui` ({ page, pageSize }); an out-of-range page is pulled in.
export function paginate(rows, ui) {
  const size = ui.pageSize || PAGE_SIZES[0];
  const pages = Math.max(1, Math.ceil(rows.length / size));
  const page = Math.min(ui.page, pages - 1);
  return { rows: rows.slice(page * size, page * size + size), page, pages, total: rows.length };
}

// Previous / next buttons and the rows-per-page choice. `prefix` makes the element ids of one table unique.
export function pagerHtml(prefix, v, ui) {
  const size = ui.pageSize || PAGE_SIZES[0];
  return `<span class="pager"><button id="${prefix}Prev" ${v.page === 0 ? 'disabled' : ''}>Previous</button> Page ${v.page + 1} of ${v.pages} <button id="${prefix}Next" ${v.page >= v.pages - 1 ? 'disabled' : ''}>Next</button></span>
    <label>Rows per page <select id="${prefix}Size">${PAGE_SIZES.map((n) => `<option${n === size ? ' selected' : ''}>${n}</option>`).join('')}</select></label>`;
}

export function mountPager(root, prefix, ui, redraw) {
  root.querySelector(`#${prefix}Size`).onchange = (e) => { ui.pageSize = Number(e.target.value); ui.page = 0; redraw(); };
  root.querySelector(`#${prefix}Prev`).onclick = () => { ui.page = Math.max(0, ui.page - 1); redraw(); };
  root.querySelector(`#${prefix}Next`).onclick = () => { ui.page += 1; redraw(); };
}

export function details(summary, body, id) {
  return `<details data-id="${esc(id)}"><summary>${esc(summary)}</summary>${body}</details>`;
}

// `sortable` is true (every column) or the list of columns that can sort. `headers` replaces the header text of
// a key; `cls` is the table's class.
export function table(rows, keys, { sortable = false, sortKey = '', descending = true, empty = 'No records', cls = '', headers = {} } = {}) {
  if (!rows.length) return `<p class="empty">${esc(empty)}</p>`;
  const head = keys.map((k) => {
    const can = sortable === true || (Array.isArray(sortable) && sortable.includes(k));
    const arrow = can && k === sortKey ? (descending ? ' ↓' : ' ↑') : '';
    return `<th${can ? ` data-sort="${esc(k)}" class="sortable"` : ''}>${esc(headers[k] ?? label(k))}${arrow}</th>`;
  }).join('');
  const body = rows.map((r) => '<tr>' + keys.map((k) => `<td>${esc(display(k, r[k]))}</td>`).join('') + '</tr>').join('');
  return `<div class="table-wrap"><table${cls ? ` class="${esc(cls)}"` : ''}><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

// Flatten nested objects into label/value rows.
export function flatten(value, path = '', rows = []) {
  if (Array.isArray(value)) {
    if (value.length <= 16 && value.every((x) => x && typeof x === 'object')) {
      value.forEach((x, i) => flatten(x, path ? `${path} ${i}` : String(i), rows));
    } else rows.push([path, `${value.length} entries`]);
  } else if (value && typeof value === 'object') {
    for (const [k, v] of Object.entries(value)) flatten(v, path ? `${path} / ${k}` : k, rows);
  } else rows.push([path, display(path.split(' / ').at(-1), value)]);
  return rows;
}

// The value without zero numbers, and without objects that end up empty: counters that have not moved yet.
export function withoutZeros(value) {
  if (Array.isArray(value)) return value;
  if (value && typeof value === 'object') {
    const kept = Object.entries(value).map(([k, v]) => [k, withoutZeros(v)])
      .filter(([, v]) => v !== 0 && !(v && typeof v === 'object' && !Array.isArray(v) && !Object.keys(v).length));
    return Object.fromEntries(kept);
  }
  return value;
}

export function kvTable(value, { raw = true, empty = 'Not reported', hideZero = false } = {}) {
  const shown = hideZero && value && typeof value === 'object' ? withoutZeros(value) : value;
  if (shown == null || (typeof shown === 'object' && !Object.keys(shown).length)) return `<p class="empty">${esc(hideZero && value != null ? 'None yet' : empty)}</p>`;
  const rows = flatten(shown);
  return `<div class="table-wrap"><table class="kv">${rows.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join('')}</table></div>` +
    (raw ? details('Raw JSON', `<pre>${esc(JSON.stringify(value, null, 2))}</pre>`, 'raw-' + Object.keys(Object(value)).sort().join(',')) : '');
}

// Input tokens split into new and cached. `known` is the input with cache data: the rest is neither.
export function inputSplit(t) {
  const known = t.input - t.unknown;
  return { known, fresh: known - t.cached, reuse: known ? 100 * t.cached / known : 0, mark: t.estimated_input ? '≈' : '' };
}

export function tiles(items) {
  return `<div class="tiles">${items.map(({ label: l, value, unit = '', sub = '', tone = '', swatch = '' }) =>
    `<div class="tile ${esc(tone)}"><span class="tile-label">${swatch ? `<i class="sw ${esc(swatch)}"></i>` : ''}${esc(l)}</span><span class="tile-value" style="--chars:${String(value).length}">${esc(value)}<small>${esc(unit)}</small></span>${sub ? `<span class="tile-sub">${esc(sub)}</span>` : ''}</div>`).join('')}</div>`;
}

export function chartGrid(data, keys, overlayKeys = []) {
  const shown = keys.filter((k) => data.charts?.[k]);
  if (!shown.length) return '';
  return `<div class="grid">${shown.map((k) => chartCard(k, data.charts[k], { overlay: overlayKeys.includes(k) && data.running?.length, mode: data.mode })).join('')}</div>`;
}

// The rows come from live.js, which main.js runs from /api/live-stream. data-live: a reload leaves the card alone.
export function runningRequests() {
  const legend = '<span class="live-legend"><span><i class="seg-cached"></i>cached prompt</span><span><i class="seg-fresh"></i>new prompt</span><span><i class="seg-out"></i>output</span><span>Full bar = prompt + output limit</span></span>';
  // The columns of the lines that livetable.js patchRows writes into the tbody.
  const head = '<tr><th class="live-slot">Slot</th><th class="live-id">Request</th><th class="live-phase">State</th><th class="live-tokens">Tokens</th>' +
    '<th class="live-tps">Tok/s</th><th class="live-timer timer-wait">Wait</th><th class="live-timer timer-new">Prefill</th>' +
    '<th class="live-timer timer-out">Decode</th><th class="live-age">Total</th></tr>';
  return `<section class="card" id="running" data-live><div class="live-title"><h2>Running requests</h2>${legend}</div>
    <div class="table-wrap"><table id="running-table" class="live"><thead>${head}</thead><tbody id="running-rows"></tbody></table></div>
    <p id="running-empty" class="empty">No requests running</p></section>`;
}

export function statusText(data) {
  const s = data.status || {};
  const parts = [s.ok ? 'Collecting' : 'Server unavailable', s.last ? 'updated ' + timeText(s.last, false) : 'no data yet'];
  // The selected server's adapter type (main.js sets it), else the plain word.
  const version = data.latest?.version;
  const name = [data.engine || (version && 'engine'), version].filter(Boolean).join(' ');
  if (name) parts.push(name);
  return { text: parts.join(' · '), ok: !!s.ok, error: s.ok ? '' : s.error || '' };
}

export const watts = (v) => (v == null ? '—' : fmt(v, 0));
