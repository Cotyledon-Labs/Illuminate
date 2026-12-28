// Time-series charts on <canvas>: min-max band, mean line, optional running-requests overlay,
// event markers and a hover tooltip. Data come from the server as [ts, mean, min, max] points
// with null where the line must break.

import { COUNT_KEYS, EVENT_LABEL, esc, fmt, metric, timeText } from './format.js';

export const COLORS = {
  grid: '#223044', axis: '#8fa1b5', line: '#5aa9ff', band: 'rgba(90,169,255,0.16)', overlay: '#f5b84d',
  upgrade: '#fb923c', config: '#34d3e6', restart: '#b18cff', 'first observed': '#b18cff',
};
// Colors of the lines when one chart overlays several series (the cards of one metric): at most SERIES_MAX.
export const SERIES = ['#5aa9ff', '#f5b84d', '#3ecf8e', '#e879f9'];
export const SERIES_MAX = SERIES.length;
const PAD = { left: 56, right: 16, top: 12, bottom: 26 };
const OVERLAY_PAD = 40;
const MARKER_HIT = 6;  // pixels from a marker within which the tooltip names it
const MARKERS_SHOWN = 3;
const CHANGES_SHOWN = 4;

// Round axis bounds and a step of 1, 2, 2.5 or 5 x 10^n.
// [upper limit, step] pairs: the tick step widens once the axis passes each limit.
export const CONTEXT_STEPS = [[500e3, 50e3], [1e6, 100e3], [Infinity, 250e3]];
export const SPEED_STEPS = [[500, 100], [1000, 200], [10e3, 500], [Infinity, 1000]];

// Ticks from 0 up to the first tick at or above `max`. Each tick is a multiple of its step.
export function steppedTicks(max, steps) {
  const ticks = [0];
  while (ticks.length < 2 || ticks.at(-1) < max) {
    const last = ticks.at(-1);
    const step = steps.find(([limit]) => last < limit)[1];
    ticks.push((Math.floor(last / step) + 1) * step);
  }
  return ticks;
}

export function compact(value) {
  if (value >= 1e6) return Number((value / 1e6).toPrecision(4)) + 'M';
  if (value >= 1e3) return Number((value / 1e3).toPrecision(4)) + 'k';
  return String(value);
}

export function niceScale(lo, hi, count = 5, integer = false) {
  if (!(hi > lo)) hi = lo + (integer ? count : 1);
  const raw = (hi - lo) / count;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= raw && (!integer || Number.isInteger(s)))
    ?? Math.ceil(raw);
  const min = Math.floor(lo / step) * step;
  const max = Math.ceil(hi / step) * step;
  const ticks = [];
  for (let v = min; v <= max + step / 2; v += step) ticks.push(Number(v.toPrecision(12)));
  return { min, max, step, ticks };
}

// Split points into runs between null breaks, scaled by `scale`.
export function segments(points, scale = 1) {
  const runs = [];
  let run = null;
  for (const p of points || []) {
    if (p == null) { run = null; continue; }
    if (!run) runs.push(run = []);
    run.push({ ts: p[0], mean: p[1] * scale, min: p[2] * scale, max: p[3] * scale });
  }
  return runs;
}

export function valueRange(runs, limits, isCount) {
  if (limits) return { lo: limits[0], hi: limits[1] };
  let lo = 0;
  let hi = 0;
  for (const run of runs) for (const p of run) { lo = Math.min(lo, p.min); hi = Math.max(hi, p.max); }
  if (isCount) hi = Math.max(hi, 4);
  return { lo, hi };
}

// Everything needed to draw and to map the mouse back to data.
// `series` (a list of point lists) overlays several lines on one scale; `points` is the one-line case.
export function layout({ width, height, points, series, labels = [], overlay, start, end, limits, key }) {
  const { scale } = metric(key);
  const isCount = COUNT_KEYS.has(key);
  const lines = (series || [points]).map((p) => segments(p, scale));
  const runs = lines.flat();
  const y = niceScale(...Object.values(valueRange(runs, limits, isCount)), 5, isCount);
  const overlayRuns = segments(overlay);
  const right = width - PAD.right - (overlay ? OVERLAY_PAD : 0);
  const peak = Math.max(4, ...overlayRuns.flat().map((p) => p.max));
  const o = overlay ? niceScale(0, peak, 5, true) : null;
  const plot = { left: PAD.left, right, top: PAD.top, bottom: height - PAD.bottom };
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const span = Math.max(1, end - start);
  return {
    runs, lines, labels, overlayRuns, y, o, plot, start, end, width, height,
    X: (ts) => plot.left + ((ts - start) / span) * (plot.right - plot.left),
    Y: (v) => plot.bottom - ((clamp(v, y.min, y.max) - y.min) / (y.max - y.min)) * (plot.bottom - plot.top),
    R: (v) => plot.bottom - (v / o.max) * (plot.bottom - plot.top),
    T: (px) => start + ((px - plot.left) / (plot.right - plot.left)) * span,
  };
}

// The most time labels, up to five, that fit side by side. `measure` gives the width of a text.
function axisTimeLabels(L, measure) {
  const sameDay = L.end - L.start < 86400;
  for (let count = 4; ; count--) {
    const labels = [];
    let edge = -Infinity;
    let fits = true;
    for (let i = 0; i <= count; i++) {
      const ts = L.start + ((L.end - L.start) * i) / count;
      const d = new Date(ts * 1000);
      const x = L.X(ts);
      const text = sameDay ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
        : d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + ' ' + d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
      const align = i === 0 ? 'left' : i === count ? 'right' : 'center';
      const width = measure(text);
      const left = align === 'left' ? x : align === 'right' ? x - width : x - width / 2;
      if (left < edge + 8) fits = false;
      edge = left + width;
      labels.push({ x, text, align });
    }
    if (fits || count === 1) return labels;
  }
}

// The left margin fits "100,000". A scale that reaches a million uses k and M, and a small step gets its decimals.
function tickText(tick, { max, step }) {
  return max >= 1e6 ? compact(tick) : fmt(tick, Math.max(2, Math.ceil(-Math.log10(step))));
}

const inRange = (L, e) => e.ts >= L.start && e.ts <= L.end;
const eventColor = (e) => COLORS[e.kind] || COLORS.restart;

export function draw(ctx, L, events = []) {
  const { plot } = L;
  ctx.clearRect(0, 0, L.width, L.height);
  ctx.font = '11px system-ui, sans-serif';
  ctx.lineWidth = 1;
  ctx.textBaseline = 'middle';
  for (const tick of L.y.ticks) {
    const y = L.Y(tick);
    ctx.strokeStyle = COLORS.grid;
    ctx.beginPath(); ctx.moveTo(plot.left, y); ctx.lineTo(plot.right, y); ctx.stroke();
    ctx.fillStyle = COLORS.axis; ctx.textAlign = 'right';
    ctx.fillText(tickText(tick, L.y), plot.left - 8, y);
  }
  if (L.o) {
    ctx.fillStyle = COLORS.overlay; ctx.textAlign = 'left';
    for (const tick of L.o.ticks) ctx.fillText(String(tick), plot.right + 8, L.R(tick));
  }
  ctx.fillStyle = COLORS.axis; ctx.textBaseline = 'top';
  for (const t of axisTimeLabels(L, (text) => ctx.measureText(text).width)) { ctx.textAlign = t.align; ctx.fillText(t.text, t.x, plot.bottom + 8); }

  const several = L.lines.length > 1;
  L.lines.forEach((runs, n) => {
    const color = SERIES[n % SERIES_MAX];
    for (const run of runs) {
      if (run.length === 1) {
        const p = run[0];
        ctx.strokeStyle = color;
        ctx.beginPath(); ctx.moveTo(L.X(p.ts), L.Y(p.min)); ctx.lineTo(L.X(p.ts), L.Y(p.max)); ctx.stroke();
        ctx.fillStyle = color; ctx.fillRect(L.X(p.ts) - 2, L.Y(p.mean) - 2, 4, 4);
        continue;
      }
      if (!several) {  // the min-max band of overlaid lines would hide each other
        ctx.fillStyle = COLORS.band;
        ctx.beginPath();
        run.forEach((p, i) => (i ? ctx.lineTo(L.X(p.ts), L.Y(p.max)) : ctx.moveTo(L.X(p.ts), L.Y(p.max))));
        for (let i = run.length - 1; i >= 0; i--) ctx.lineTo(L.X(run[i].ts), L.Y(run[i].min));
        ctx.closePath(); ctx.fill();
      }
      ctx.strokeStyle = color; ctx.lineWidth = 1.75;
      ctx.beginPath();
      run.forEach((p, i) => (i ? ctx.lineTo(L.X(p.ts), L.Y(p.mean)) : ctx.moveTo(L.X(p.ts), L.Y(p.mean))));
      ctx.stroke(); ctx.lineWidth = 1;
    }
  });
  if (L.o) {
    ctx.strokeStyle = COLORS.overlay; ctx.lineWidth = 1.25;
    for (const run of L.overlayRuns) {
      ctx.beginPath();
      run.forEach((p, i) => (i ? ctx.lineTo(L.X(p.ts), L.R(p.mean)) : ctx.moveTo(L.X(p.ts), L.R(p.mean))));
      ctx.stroke();
    }
    ctx.lineWidth = 1;
  }
  ctx.setLineDash([4, 4]);
  for (const e of events) {
    if (!inRange(L, e)) continue;
    ctx.strokeStyle = eventColor(e);
    ctx.beginPath(); ctx.moveTo(L.X(e.ts), plot.top); ctx.lineTo(L.X(e.ts), plot.bottom); ctx.stroke();
  }
  ctx.setLineDash([]);
}

// Point nearest to time `ts` across all runs, or null.
export function nearest(runs, ts) {
  let best = null;
  for (const run of runs) for (const p of run) if (!best || Math.abs(p.ts - ts) < Math.abs(best.ts - ts)) best = p;
  return best;
}

// The markers within MARKER_HIT pixels of time `ts`. `events` is every engine start in order,
// so the one before an upgrade gives the old version. A crash loop puts dozens of starts there,
// so only the nearest MARKERS_SHOWN are described.
function markerRows(L, ts, events) {
  const away = (e) => Math.abs(L.X(e.ts) - L.X(ts));
  const hits = events.map((e, i) => [e, i]).filter(([e]) => inRange(L, e) && away(e) <= MARKER_HIT);
  const shown = [...hits].sort(([a], [b]) => away(a) - away(b)).slice(0, MARKERS_SHOWN).sort(([, i], [, j]) => i - j);
  const blocks = shown.map(([e, i]) => {
    const from = e.kind === 'upgrade' && events[i - 1];
    const changes = Object.entries(e.config_changes || {});
    const rows = [
      `<span class="sw" style="background:${eventColor(e)}"></span>${esc(EVENT_LABEL[e.kind] || e.kind)} · ${esc(timeText(e.ts))}`,
      `Version ${from ? esc(from.version) + ' → ' : ''}${esc(e.version)}`,
      ...changes.slice(0, CHANGES_SHOWN).map(([name, c]) => `${esc(name)}: ${esc(JSON.stringify(c.before))} → ${esc(JSON.stringify(c.after))}`),
    ];
    if (changes.length > CHANGES_SHOWN) rows.push(`and ${changes.length - CHANGES_SHOWN} more`);
    return rows.join('<br>');
  });
  const rest = hits.length - shown.length;
  if (rest) blocks.push(`and ${rest} more event${rest === 1 ? '' : 's'}`);
  return blocks.join('<br>');
}

export function tooltipHtml(L, key, ts, events = []) {
  const readings = readingRows(L, key, ts);
  const markers = markerRows(L, ts, events);
  return [readings, markers].filter(Boolean).join('<br>') || null;
}

function readingRows(L, key, ts) {
  const p = nearest(L.runs, ts);
  if (!p) return null;
  const { unit } = metric(key);
  const u = unit ? ' ' + unit : '';
  if (L.lines.length > 1) {
    const rows = L.lines.map((runs, n) => {
      const q = nearest(runs, p.ts);
      return `<br><span class="sw" style="background:${SERIES[n % SERIES_MAX]}"></span>${esc(L.labels[n] ?? n + 1)}: ${q ? esc(fmt(q.mean)) + u : '—'}`;
    }).join('');
    return `<b>${esc(timeText(p.ts))}</b>${rows}`;
  }
  const run = nearest(L.overlayRuns, p.ts);
  return `<b>${esc(timeText(p.ts))}</b><br>Mean ${esc(fmt(p.mean))}${u}` +
    `<br>Range ${esc(fmt(p.min))} – ${esc(fmt(p.max))}${u}` +
    (run && Math.abs(run.ts - p.ts) < 1e-6 ? `<br><span class="amber">Running ${esc(fmt(run.mean, 1))}</span>` : '');
}

// Card markup; main.js draws into the canvas after insertion.
export function chartCard(key, chart, { overlay = false, approximate = false, mode = 'active' } = {}) {
  const { label, unit, scale } = metric(key);
  const s = chart?.stats || {};
  const u = unit ? ' ' + unit : '';
  const val = (v) => (v == null ? '—' : esc(fmt(v * scale)) + u);
  const gated = mode !== 'all' && ['decode', 'prefill', 'prefillRate', 'step', 'stepBest', 'tokStep', 'accept'].includes(key);
  const empty = !chart || !chart.points?.length;
  return `<figure class="card chart" data-key="${esc(key)}">
  <figcaption><span class="title">${esc(label)}</span><span class="unit">${esc(unit)}</span></figcaption>
  <div class="stats">${COUNT_KEYS.has(key) ? `<span>Median <b>${val(s.p50)}</b></span>` : `<span>${gated ? 'Active mean' : 'Mean'} <b>${val(s.mean)}</b></span>`}<span>P95 <b>${val(s.p95)}</b></span><span>Peak <b>${val(s.max)}</b></span>${s.approximate || approximate ? '<span class="muted" title="Percentiles come from averaged rows, not single readings">≈</span>' : ''}</div>
  ${empty ? '<p class="empty">No readings in this period.</p>' : '<canvas></canvas>'}
  ${overlay && !empty ? '<div class="legend"><span><span class="sw blue"></span>Mean, band min–max</span><span><span class="sw amber"></span>Running requests (right axis)</span></div>' : ''}
</figure>`;
}


// One chart with a line per key (the same sensor of up to SERIES_MAX cards). `labels` name the lines.
// main.js reads data-keys and data-labels to draw it.
export function multiChartCard(keys, labels, charts) {
  const { label, unit, scale } = metric(keys[0]);
  const val = (v) => (v == null ? '—' : esc(fmt(v * scale)) + (unit ? ' ' + unit : ''));
  const empty = !keys.some((k) => charts[k]?.points?.length);
  const rows = keys.map((k, i) => {
    const s = charts[k]?.stats || {};
    return `<div class="stats"><span><span class="sw" style="background:${SERIES[i % SERIES_MAX]}"></span><b>${esc(labels[i])}</b></span>` +
      `<span>Mean <b>${val(s.mean)}</b></span><span>P95 <b>${val(s.p95)}</b></span><span>Peak <b>${val(s.max)}</b></span></div>`;
  }).join('');
  return `<figure class="card chart" data-key="${esc(keys[0])}" data-keys="${esc(JSON.stringify(keys))}" data-labels="${esc(JSON.stringify(labels))}">
  <figcaption><span class="title">${esc(label)}</span><span class="unit">${esc(unit)}</span></figcaption>
  ${rows}
  ${empty ? '<p class="empty">No readings in this period.</p>' : '<canvas></canvas>'}
</figure>`;
}
