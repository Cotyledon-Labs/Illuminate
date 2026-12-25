import { esc, fmt, display } from '../format.js';
import { card, chartGrid, collapsibleCard, kvTable } from '../ui.js';

const CHARTS = ['kvTokUsed', 'kvTokKept', 'kvTokCap', 'expHit', 'expIn', 'expOut', 'dropHit', 'dropHost', 'dropVram',
  'dropToHost', 'snapRet', 'snapTtl', 'snapFull', 'lkStream'];
export const TIER_COLORS = ['#2b5d80', '#f5b84d', '#e879f9', '#3ecf8e'];

export function residencyColor(pct) {
  return pct >= 95 ? '#3ecf8e' : pct >= 90 ? '#5aa9ff' : pct >= 85 ? '#f5b84d' : pct >= 80 ? '#fb923c' : '#f06a6a';
}

export function experts(e) {
  if (!e) return card('Expert residency', '<p class="empty">Not reported by the engine.</p>');
  const layers = e.layer_units || [];
  const resident = e.layer_resident || [];
  const total = layers.reduce((a, b) => a + b, 0);
  const n = resident.reduce((a, b) => a + b, 0);
  const tiers = (e.tiers || []).filter((t) => t.units || t.bytes).map((t) =>
    `<tr><td>${esc(t.name)}</td><td>${esc(fmt(t.units))} units</td><td>${esc(display('bytes', t.bytes))}</td></tr>`).join('');
  const cells = layers.map((units, i) => {
    const pct = (100 * (resident[i] || 0)) / Math.max(1, units);
    return `<div class="layer" title="Layer ${i}: ${esc(fmt(resident[i]))} / ${esc(fmt(units))}"><small>L${i} · ${esc(fmt(pct, 0))}%</small><div class="meter"><span style="width:${Math.min(100, pct)}%;background:${residencyColor(pct)}"></span></div></div>`;
  }).join('');
  let map = '';
  if (Array.isArray(e.tier) && e.n_layers * e.n_experts === e.tier.length) {
    const codes = [...new Set(e.tier)].sort((a, b) => a - b);
    map = `<h3>Expert tier map</h3><p class="muted">Raw tier codes from the engine. Rows are layers, columns are experts.</p>
      <div class="legend">${codes.map((v, i) => `<span><span class="sw" style="background:${TIER_COLORS[i % TIER_COLORS.length]}"></span>Tier ${esc(v)}</span>`).join(' ')}</div>
      <canvas id="tiermap" width="${e.n_experts}" height="${e.n_layers}"></canvas>`;
  }
  const counters = Object.fromEntries(Object.entries(e).filter(([, v]) => !Array.isArray(v)));
  return card('Expert residency', `<p><b>${esc(fmt(n))}</b> of ${esc(fmt(total))} units resident (${total ? esc(fmt((100 * n) / total, 1)) + '%' : '—'})</p>
    ${tiers ? `<table class="kv">${tiers}</table>` : ''}<h3>Residency by layer</h3><div class="layers">${cells}</div>${map}`) +
    collapsibleCard('Expert counters', kvTable(counters, { hideZero: true }), 'expert-counters');
}

export function render(d) {
  const l = d.latest || {};
  return chartGrid(d, CHARTS) +
    `<div class="grid">${card('KV drop reasons', kvTable(l.kv_dropped, { hideZero: true }))}${card('Checkpoints and snapshots', kvTable({ written: l.checkpoints_written, evictions: l.ckpt_evictions, refused: l.ckpt_refused, snapshots_dropped: l.snapshots_dropped, hit_cuts: l.hit_cuts }, { raw: false, hideZero: true }))}</div>` +
    experts(l.experts) + collapsibleCard('Link counters', kvTable(l.link), 'link-counters');
}

// Paint the expert tier map after the markup is in the page.
export function mount(root, d) {
  const e = d.latest?.experts;
  const canvas = root.querySelector('#tiermap');
  if (!canvas || !e) return;
  const ctx = canvas.getContext('2d');
  const codes = [...new Set(e.tier)].sort((a, b) => a - b);
  e.tier.forEach((v, i) => {
    ctx.fillStyle = TIER_COLORS[codes.indexOf(v) % TIER_COLORS.length];
    ctx.fillRect(i % e.n_experts, Math.floor(i / e.n_experts), 1, 1);
  });
  canvas.onmousemove = (ev) => {
    const r = canvas.getBoundingClientRect();
    const x = Math.min(canvas.width - 1, Math.floor(((ev.clientX - r.left) / r.width) * canvas.width));
    const y = Math.min(canvas.height - 1, Math.floor(((ev.clientY - r.top) / r.height) * canvas.height));
    canvas.title = `Layer ${y}, expert ${x}, tier ${e.tier[y * canvas.width + x]}`;
  };
}
