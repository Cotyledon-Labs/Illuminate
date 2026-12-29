import { duration, esc, fmt, rangeLabel, shortGpuId, timeText } from '../format.js';
import { card, chartGrid, concurrencyCard, details, inputSplit, runningRequests, table, tiles, watts } from '../ui.js';

const CHARTS = ['decode', 'prefillRate', 'waiting', 'estimate_ac_w'];
const OVERLAY = ['decode', 'prefillRate', 'waiting'];

export function liveTiles(d) {
  const l = d.latest || {};
  const e = d.estimate?.latest;
  const metered = e?.components?.source === 'meter';
  const kv = l.kv_util != null ? l.kv_util * 100 : null;
  return `<div id="tiles">${tiles([
    { label: 'Decode', value: fmt(l.decode_tps, 0), unit: ' tok/s' },
    { label: 'Prefill', value: fmt(l.prefill_tps, 0), unit: ' tok/s' },
    { label: 'Running', value: fmt(l.running), sub: `${fmt(l.waiting)} waiting`, tone: l.waiting > 0 ? 'warn' : '' },
    { label: 'KV cache', value: fmt(kv, 1), unit: '%', tone: kv > 90 ? 'warn' : '' },
    { label: metered ? 'Wall power' : 'Wall power (est.)', value: watts(e?.ac_w), unit: ' W', sub: metered && e.ac_w != null ? 'measured' : e?.dc_w != null ? `${watts(e.dc_w)} W DC` : 'unavailable', tone: e && e.ac_w == null ? 'warn' : '' },
    { label: 'Uptime', value: l.uptime_s != null ? duration(l.uptime_s) : '—', sub: l.version ? `${d.engine || 'engine'} ${l.version}` : '' },
  ])}</div>`;
}

const PART_COLORS = ['#5aa9ff', '#3ecf8e', '#34d3e6', '#b18cff', '#f5b84d', '#8fa1b5'];

// [label, value] rows of the hover card for one GPU.
const ids = (a, b) => (a && b ? `${a.replace(/^0x/, '')}:${b.replace(/^0x/, '')}` : null);
function gpuDetails(info) {
  return [['Unique ID', info.unique_id], ['PCI address', info.pci_address], ['Vendor:device ID', ids(info.vendor, info.device)],
    ['Subsystem ID', ids(info.subsystem_vendor, info.subsystem_device)], ['Board maker', info.manufacturer],
    ['Chip', info.gpu], ['Board', info.board], ['Driver', info.driver], ['DRM card', info.card], ['VBIOS', info.vbios_version]]
    .filter(([, v]) => v);
}

export function powerParts(r) {
  if (!r) return [];
  const parts = [];
  if (r.cpu_w != null) parts.push(['CPU', r.cpu_w]);
  const gpus = r.gpus || [];
  const names = gpus.map((g) => g.name || 'GPU');
  gpus.forEach((g, i) => {
    // Identical cards get the start of their ID, e.g. "· b767692a".
    const twin = names.filter((n) => n === names[i]).length > 1;
    const name = twin ? `${names[i]} · ${shortGpuId(String(g.device))}` : names[i];
    parts.push([name, g.watts, gpuDetails(g.info || {})]);
  });
  if (r.board_w != null) parts.push(['Motherboard (assumed)', r.board_w]);
  if (r.other_w != null) parts.push([r.components?.source === 'meter' ? 'Everything else' : 'RAM, storage, network, fans (modeled)', r.other_w]);
  return parts.filter(([, w]) => w != null);
}

function legendName(name, details) {
  if (!details?.length) return esc(name);
  const rows = details.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
  return `<span class="pop-host" tabindex="0">${esc(name)}<span class="pop" role="tooltip"><dl>${rows}</dl></span></span>`;
}

function breakdown(r) {
  const parts = powerParts(r);
  const total = parts.reduce((a, [, w]) => a + w, 0);
  if (!total) return '';
  const bar = parts.map(([name, w], i) =>
    `<span style="width:${(100 * w) / total}%;background:${PART_COLORS[i % PART_COLORS.length]}" title="${esc(name)}: ${esc(fmt(w, 1))} W"></span>`).join('');
  const legend = parts.map(([name, w, details], i) =>
    `<li><span class="sw" style="background:${PART_COLORS[i % PART_COLORS.length]}"></span>${legendName(name, details)} <b>${esc(fmt(w, 1))} W</b></li>`).join('');
  return `<div class="stack">${bar}</div><ul class="legend-list">${legend}</ul>`;
}

// The energy counter of a network meter beside what the readings add up to over the same time.
export function meterCheck(check) {
  if (!check) return '';
  const kwh = (v) => `${fmt(v, 3)} kWh`;
  // Under 10 Wh the counter's own steps would show as an error.
  const off = (v, counter) => (counter >= .01 ? ` (${v >= counter ? '+' : '−'}${fmt(100 * Math.abs(v / counter - 1), 1)}%)` : '');
  return `<div class="power-meta" id="meter-check" title="Same time for both: ${esc(duration(check.seconds))} since ${esc(timeText(check.since))}"><span>Meter counter <b>${esc(kwh(check.counter_kwh))}</b></span><span>Readings <b>${esc(kwh(check.measured_kwh))}</b>${esc(off(check.measured_kwh, check.counter_kwh))}</span></div>`;
}

export function powerCard(d) {
  const e = d.estimate || {};
  const r = e.latest;
  const c = r?.components;
  const issues = c?.issues || [];
  const total = (kwh, cost) => (kwh == null ? '—' : `${fmt(kwh, kwh < 10 ? 2 : 1)} kWh${cost == null ? '' : ' · $' + cost.toFixed(2)}`);
  const period = d.range && !d.range.custom && !d.range.all ? 'Last ' + rangeLabel(Math.round((d.range.end - d.range.start) / 60) / 60) : 'Range';
  const all = e.all_time;
  const metered = c?.source === 'meter';
  const model = c ? ['ram', 'nvme', 'network', 'fans'].map((k) =>
    `${k} ${fmt(c[k], 1)} W${c.missing?.includes(k) ? ' (fallback)' : ''}`).join(' · ') + ` · adjustment ${fmt(c.adjustment_w, 1)} W` : 'No component data';
  const body = `
  <div class="power-head">
    <div><span class="big">${esc(watts(r?.ac_w))}</span><span class="unit"> W at the wall</span></div>
    <div class="power-meta"><span>${esc(period)} <b>${esc(total(e.kwh, e.cost))}</b></span><span title="${all ? 'since ' + esc(timeText(all.since)) : ''}">All time <b>${esc(total(all?.kwh, all?.cost))}</b>${all ? `<small> since ${esc(timeText(all.since).split(',')[0])}</small>` : ''}</span><span>Coverage <b>${esc(fmt(e.coverage_pct, 0))}%</b></span>${metered ? '' : `<span>PSU efficiency <b>${esc(fmt(r?.efficiency_pct, 1))}%</b></span>`}</div>
  </div>
  ${issues.length ? `<ul class="issues">${issues.map((i) => `<li>${esc(i)}</li>`).join('')}</ul>` : ''}
  ${breakdown(r)}
  ${meterCheck(e.check)}
  ${metered
    ? details('How this is measured', '<p>The selected power meter gives the wall power. A network meter with an energy counter adds a check: the counter and the readings over the same time, from the day you added the meter. CPU and GPU power are sensor readings. Everything else is the meter reading less those two. Energy and cost cover the selected range and all stored history. Both costs use the current electricity price.</p>', 'power-help')
    : details('How this is estimated', `<p>CPU and GPU power are sensor readings. The motherboard is a fixed allowance. RAM, NVMe, network and fan power are modeled from activity: ${esc(model)}. PSU losses come from the configured efficiency curve. Energy and cost cover the selected range and all stored history. Both costs use the current electricity price.</p>`, 'power-help')}`;
  return card('System power', body, { id: 'power' });
}

// The models that a server other than Radiance lists, with the memory each holds.
export function modelsCard(d) {
  const models = d.latest?.models;
  if (!models?.length) return '';
  const rows = models.map((m) => ({ model: m.id, state: m.state, context: m.context, memory: m.memory_bytes != null ? `${fmt(m.memory_bytes / 2 ** 30, 1)} GiB` : '—' }));
  return card('Models', table(rows, ['model', 'state', 'context', 'memory']), { id: 'models' });
}

function inputLine(t) {
  const { known, fresh, reuse, mark } = inputSplit(t);
  if (!known) return `<span>Input tokens <b>${fmt(t.input)}</b></span>`;
  return `<span><i class="sw blue"></i>New input <b>${mark}${fmt(fresh)}</b></span>
    <span><i class="sw amber"></i>Cached input <b>${mark}${fmt(t.cached)}</b> (${fmt(reuse, 1)}%)</span>
    ${t.unknown ? `<span>Unclassified input <b>${fmt(t.unknown)}</b></span>` : ''}`;
}

export function render(d) {
  const t = d.tokens;
  const usage = t ? `<section class="card power-meta">${inputLine(t)}
    <span>Output tokens <b>${fmt(t.output)}</b></span><span>Total <b>${fmt(t.input + t.output)}</b></span>
    <span>${fmt(t.count)} finished requests in range${t.missing ? ' · incomplete counts' : ''}</span>
    <span>${esc(t.model || 'All models')}</span></section>` : '';
  return liveTiles(d) + usage + modelsCard(d) + runningRequests(d) + concurrencyCard(d) + chartGrid(d, CHARTS, OVERLAY) + powerCard(d);
}

export function live(d) {
  const models = modelsCard(d); // patchLive replaces a card by its id, so an empty card is not sent
  return { tiles: liveTiles(d), ...(models && { models }), power: powerCard(d) };
}
