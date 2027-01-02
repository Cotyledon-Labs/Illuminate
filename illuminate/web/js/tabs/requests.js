import { CONTEXT_STEPS, SPEED_STEPS, compact, steppedTicks } from '../chart.js';
import { esc, fmt, label } from '../format.js';
import { card, mountPager, pagerHtml, runningRequests, table } from '../ui.js';

// Queue wait and first token (counted from admission) add up to the time from arrival, so that one is not a column.
export const KEYS = ['id', 'at', 'prompt', 'out', 'ctx', 'wait', 'ttft_run', 'pf', 'tps', 'concurrent', 'mixed_pct'];
const HEADERS = { concurrent: 'Concurrent' };
// The bars' upper edges: the server counts the requests into them (query.TTFT_EDGES).
const TTFT_BINS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 30, Infinity];
// The columns the server can sort by; the context columns come from per-request queries.
const SORTABLE = ['id', 'at', 'prompt', 'out', 'ctx', 'wait', 'ttft_run', 'pf', 'tps'];
// Time to first token by speed: under 1 s green, under 5 s blue, under 30 s amber, slower red. The histogram bars and
// the dots of the speed plot use the same colors.
const TTFT_COLORS = ['#3ecf8e', '#3ecf8e', '#3ecf8e', '#3ecf8e', '#5aa9ff', '#5aa9ff', '#f5b84d', '#f5b84d', '#f06a6a'];
const ttftBin = (ttft) => (Number.isFinite(ttft) ? TTFT_BINS.findIndex((b) => ttft < b) : -1);
// The upper bar of each color pair (<1s, <5s, <30s) is a triangle: the dots and the bars use the same shape.
const isTriangle = (bin) => bin === 3 || bin === 5 || bin === 7;
const marker = (cx, cy, r, bin, attrs = '') => (isTriangle(bin)
  ? `<path class="dot" d="M${cx} ${cy - r - 0.5}L${cx + r + 0.5} ${cy + r - 0.5}H${cx - r - 0.5}Z"${attrs}>`
  : `<circle class="dot" cx="${cx}" cy="${cy}" r="${r}"${attrs}>`);
const markerEnd = (bin) => (isTriangle(bin) ? '</path>' : '</circle>');

// key, name, unit, decimals. The unit has its own column, so the names carry none.
const STAT_ROWS = [['wait', label('wait'), 'seconds', 2], ['ttft_run', label('ttft_run'), 'seconds', 2],
  ['tps', 'Decode', 'tok/s', 1], ['pf', 'Prefill', 'tok/s', 1], ['ctx', label('ctx'), 'tokens', 0], ['out', label('out'), 'tokens', 0]];

// Fixed decimals per unit keep the numbers in a column the same width.
export function statsTable(stats) {
  const body = STAT_ROWS.map(([key, name, unit, digits]) => `<tr><td>${esc(name)}</td><td class="unit">${esc(unit)}</td>` +
    ['mean', 'p50', 'p95', 'max'].map((k) => `<td>${esc(fmt(stats?.[key]?.[k], digits, true))}</td>`).join('') + '</tr>').join('');
  return `<div class="table-wrap"><table class="stats"><thead><tr><th>Metric</th><th class="unit">Unit</th><th>Mean</th><th>P50</th><th>P95</th><th>Max</th></tr></thead><tbody>${body}</tbody></table></div>`;
}

// Plot area in viewBox units; the right margin leaves room for the last x label.
const PLOT = { left: 40, right: 320, top: 10, bottom: 150 };
// The labels sit on y 164; the plots end 2 units below, so the space under them is the card's own padding, as above the title.
const PLOT_HEIGHT = 166;

// Labels from the top tick down, skipping any closer than `gap` to the last one drawn.
function labelled(ticks, position, gap) {
  const shown = new Set();
  let last = Infinity;
  for (let i = ticks.length - 1; i >= 0; i--) {
    const p = position(ticks[i]);
    if (Math.abs(last - p) >= gap) { shown.add(ticks[i]); last = p; }
  }
  return shown;
}

export function scatter(rows) {
  const points = rows.filter((r) => Number.isFinite(r.ctx) && Number.isFinite(r.tps));
  const xTicks = steppedTicks(Math.max(0, ...points.map((r) => r.ctx)), CONTEXT_STEPS);
  const yTicks = steppedTicks(Math.max(0, ...points.map((r) => r.tps)), SPEED_STEPS);
  const x = (v) => Number((PLOT.left + ((PLOT.right - PLOT.left) * v) / xTicks.at(-1)).toFixed(1));
  const y = (v) => Number((PLOT.bottom - ((PLOT.bottom - PLOT.top) * v) / yTicks.at(-1)).toFixed(1));
  const xLabels = labelled(xTicks, x, 32);
  const yLabels = labelled(yTicks, y, 12);
  const grid = xTicks.slice(1).map((t) => `<path d="M${x(t)} ${PLOT.top}V${PLOT.bottom}" class="grid-line"/>`).join('') +
    yTicks.slice(1).map((t) => `<path d="M${PLOT.left} ${y(t)}H${PLOT.right}" class="grid-line"/>`).join('');
  const labels = xTicks.filter((t) => xLabels.has(t)).map((t) => `<text x="${x(t)}" y="164" text-anchor="middle">${compact(t)}</text>`).join('') +
    yTicks.filter((t) => yLabels.has(t)).map((t) => `<text x="36" y="${y(t) + 3}" text-anchor="end">${t}</text>`).join('');
  // Slowest last, so they sit on top (SVG paints in document order).
  const dots = points.map((r) => ({ r, bin: ttftBin(r.ttft) })).sort((a, b) => a.bin - b.bin).map(({ r, bin }) => {
    const style = bin >= 0 ? ` style="fill:${TTFT_COLORS[bin]}"` : '';
    const title = `<title>${esc(fmt(r.ctx))} tokens · ${esc(fmt(r.tps))} tok/s${bin >= 0 ? ` · first token ${esc(fmt(r.ttft))} s` : ''}</title>`;
    return marker(x(r.ctx), y(r.tps), 2.5, bin, style) + title + markerEnd(bin);
  }).join('');
  return `<svg viewBox="0 0 340 ${PLOT_HEIGHT}" class="plot">${grid}<path d="M${PLOT.left} ${PLOT.top}V${PLOT.bottom}H${PLOT.right}" class="axis"/>${labels}${dots}</svg>`;
}

// `counts`: the number of requests in each bar, from the server (every request in the range). The bars stand on the
// scatter's axis line, the labels on its label line, and the shape marker sits after the count above each bar.
export function histogram(counts) {
  const max = Math.max(1, ...counts);
  const round = (v) => Number(v.toFixed(1));
  const bars = counts.map((n, i) => {
    const h = (130 * n) / max;
    const top = PLOT.bottom - h;
    const center = 24 + i * 36;
    const digits = String(n).length * 5.6;  // the 10px count text; the marker is 7 wide, 3 away from it
    const start = center - (digits + 10) / 2;
    const name = i === TTFT_BINS.length - 1 ? '30s+' : '<' + TTFT_BINS[i] + 's';
    return `<rect x="${10 + i * 36}" y="${round(top)}" width="28" height="${round(h)}" style="fill:${TTFT_COLORS[i]}"><title>${n} requests ${name}</title></rect>` +
      `<text x="${round(start)}" y="${round(top - 5)}" text-anchor="start">${n}</text>` +
      `${marker(round(start + digits + 6.5), round(top - 8.5), 3, i, ` style="fill:${TTFT_COLORS[i]}"`)}${markerEnd(i)}` +
      `<text x="${center}" y="164" text-anchor="middle">${name}</text>`;
  }).join('');
  return `<svg viewBox="0 0 340 ${PLOT_HEIGHT}" class="plot">${bars}</svg>`;
}

// One page of the table, as the server sent it (d.request_page). The server sorts, filters and pages.
export function finishedTable(d, ui, query = '') {
  const download = new URLSearchParams(query);
  // The most-used model can change with the range. Export the one on screen.
  const several = (d.models?.available?.length ?? 0) > 1;
  if (d.models?.selected || several) download.set('model', d.models.selected || '*');
  const v = d.request_page || { page: 0, pages: 1, size: ui.pageSize, total: 0 };
  ui.page = v.page;  // the server pulls a page past the end back in
  const from = v.total ? v.page * v.size + 1 : 0;
  const rows = (d.requests || []).map((r) => ({ ...r,
    concurrent: r.concurrency_mean == null ? null : `${fmt(r.concurrency_mean, 1, true)} / ${fmt(r.concurrency_peak, 0)}` }));
  return `<div class="table-tools"><label>Filter by ID <input id="reqFilter" value="${esc(ui.filter)}"></label>
    ${pagerHtml('req', v, ui)}
    <span class="muted">${v.total ? `${from}–${from + rows.length - 1} of ${fmt(v.total)}` : 'No requests'}</span>
    <a class="button push" href="/export?${esc(download)}" download>Download CSV for this range</a></div>
    ${table(rows, KEYS, { sortable: SORTABLE, sortKey: ui.sortKey, descending: ui.descending, cls: 'finished', headers: HEADERS })}`;
}

// The (i): a ring, a dot and a stem in the text color (currentColor), so hover recolors it.
const INFO_ICON = '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><circle cx="8" cy="8" r="7" fill="none" stroke="currentColor" stroke-width="1.3"/>' +
  '<circle cx="8" cy="4.7" r="1" fill="currentColor"/><path d="M8 7.3v4.4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>';

// What the (i) beside the title of the finished requests says.
// One term per line (the tooltip CSS keeps the line breaks), then a blank line and the notes.
const FINISHED_NOTE = [
  'Queue wait: the time before the engine started the request.',
  'First token: the time after that until the first token.',
  'Concurrent: the mean / peak number of requests running while this one ran, itself included. 1.0 / 1 means it ran alone.',
  'Mixed %: the share of seconds in which two or more requests ran and the engine both prefilled and decoded. A request running alone is never mixed.',
  '',
  'Concurrent and mixed values are estimated from 1-second engine samples taken from the start of the request to its finish, so queue time is left out. ' +
  'A second in which prefill ended and decode started counts as mixed. Concurrent and Mixed % cannot sort.',
].join('\n');

const plotPoints = (d) => (d.request_points || []).map(([ctx, tps, ttft]) => ({ ctx, tps, ttft }));

export const PLOT_CHOICES = [500, 1000, 2000, 5000, 10000, 20000];  // settings.REQUEST_PLOT_CHOICES

// The statistics and plots read the newest requests of one engine version, not the whole range.
function plotScope(d) {
  const p = d.request_plot;
  if (!p) return '';
  const choices = PLOT_CHOICES.map((n) => `<option${n === p.max ? ' selected' : ''}>${n}</option>`).join('');
  const of = p.version ? ` of engine version ${esc(p.version)}` : '';
  return `<p class="muted">Statistics and plots use the newest <select id="reqPlotMax">${choices}</select> requests${of} (${fmt(p.count)} used).</p>`;
}

export function render(d, ctx) {
  const s = d.request_stats || {};
  return runningRequests(d) +
    `<div class="grid">${card('Decode speed by context length', scatter(plotPoints(d)))}${card('Time from admission to first token', histogram(d.request_ttft_counts || TTFT_BINS.map(() => 0)))}</div>` +
    card(`Finished requests: ${fmt(s.count ?? 0)} in range`, plotScope(d) + statsTable(s)) +
    `<section class="card"><h2>Finished requests <span class="info" tabindex="0" data-tip="${esc(FINISHED_NOTE)}">${INFO_ICON}</span></h2>` +
    `<div id="finished">${finishedTable(d, ctx.ui.requests, ctx.query)}</div></section>`;
}

// Each choice changes the table state and asks the server for the new page.
export function mount(root, d, ctx) {
  const ui = ctx.ui.requests;
  const reload = () => ctx.refresh();
  const plotMax = root.querySelector('#reqPlotMax');
  if (plotMax) plotMax.onchange = async () => { if ((await ctx.save({ request_plot_max: Number(plotMax.value) })).ok) await reload(); };
  root.querySelector('#reqFilter').onchange = (e) => { ui.filter = e.target.value; ui.page = 0; reload(); };
  mountPager(root, 'req', ui, reload);
  for (const th of root.querySelectorAll('#finished th[data-sort]')) {
    th.onclick = () => {
      const key = th.dataset.sort;
      ui.descending = key === ui.sortKey ? !ui.descending : true;
      ui.sortKey = key;
      ui.page = 0;
      reload();
    };
  }
}
