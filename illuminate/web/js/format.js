// Number formatting, HTML escaping and metric labels shared by every view.

export const TABS = ['Overview', 'Tokens', 'Requests', 'Performance', 'Memory', 'Hardware', 'Analysis', 'Settings'];
export const RANGES = [1 / 60, 5 / 60, 0.25, 1, 6, 24, 168, 720];
// Names of the engine events (query/scope.py load_epochs).
export const EVENT_LABEL = { upgrade: 'Upgrade', restart: 'Restart', config: 'Config change', 'first observed': 'First seen' };

export function rangeLabel(hours) {
  if (hours < 1) return Math.round(hours * 60) + 'm';
  if (hours < 24) return hours + 'h';
  return hours / 24 + 'd';
}

// Settings has no time range, so its title names none.
export function pageTitle(tab, range) {
  return `Illuminate - ${tab}` + (tab === 'Settings' ? '' : ` - ${range}`);
}

// `fixed` always shows `digits` decimals, for values that update in place (3.0, not 3).
export function fmt(value, digits = 2, fixed = false) {
  if (value == null || value === '') return '—';
  if (typeof value !== 'number') return String(value);
  if (!Number.isFinite(value)) return '—';
  return value.toLocaleString(undefined, { minimumFractionDigits: fixed ? digits : 0, maximumFractionDigits: digits });
}

const ENTITIES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
export const esc = (value) => String(value ?? '—').replace(/[&<>"']/g, (c) => ENTITIES[c]);

// key -> [label, unit, scale]. Ratios stored as 0..1 are shown as percentages (scale 100).
const METRICS = {
  decode: ['Decode throughput', 'tok/s'],
  prefill: ['Prefill (scheduled)', 'tok/s'],
  prefillRate: ['Prefill throughput', 'tok/s'],
  step: ['Decode step', 'ms'],
  stepBest: ['Best decode step', 'ms'],
  tokStep: ['Tokens per step', ''],
  accept: ['Draft acceptance', '%', 100],
  running: ['Running requests', ''],
  waiting: ['Waiting requests', ''],
  preempted: ['Preempted requests', ''],
  kvTokKept: ['Retained KV tokens', ''],
  kvTokCap: ['KV token capacity', ''],
  kvTokUsed: ['KV tokens used', ''],
  expHit: ['Expert hit rate', '%', 100],
  expIn: ['Expert promotions', ''],
  expOut: ['Expert evictions', ''],
  dropHit: ['KV drops (prefix hit)', ''],
  dropHost: ['KV drops (host)', ''],
  dropVram: ['KV drops (VRAM)', ''],
  dropToHost: ['KV moved to host', ''],
  snapRet: ['Snapshots retained', ''],
  snapTtl: ['Snapshot TTL expiries', ''],
  snapFull: ['Snapshots dropped (full)', ''],
  // The engine reports these in bytes per second; MB/s keeps the axis readable.
  lkStream: ['Link streaming', 'MB/s', 1e-6],
  lkUp: ['Link up (host to GPU)', 'MB/s', 1e-6],
  lkDn: ['Link down (GPU to host)', 'MB/s', 1e-6],
  lkAr: ['Link all-reduce (GPU to GPU)', 'MB/s', 1e-6],
  cpu_package_w: ['CPU package power', 'W'],
  cpu_core_w: ['CPU core power', 'W'],
  estimate_ac_w: ['Wall power', 'W'],
};
const GPU_METRICS = {
  power: ['Board power', 'W'],
  temp: ['Edge temperature', '°C'],
  tmem: ['Memory temperature', '°C'],
  sclk: ['Core clock', 'MHz'],
  mclk: ['Memory clock', 'MHz'],
  busy: ['Utilization', '%'],
  fan: ['Fan', ''],
};
// Per-card sensor columns (sensors.py) are named <metric>_<GPU ID>, or <metric>_<PCI address with _ for : and .> for a card without an ID.
const SENSOR_METRICS = {
  power: ['Board power', 'W'],
  edge: ['Edge temperature', '°C'],
  junction: ['Junction temperature', '°C'],
  tmem: ['Memory temperature', '°C'],
  sclk: ['Core clock', 'MHz'],
  mclk: ['Memory clock', 'MHz'],
  volt: ['Core voltage', 'mV'],
  fan: ['Fan speed', 'RPM'],
  fanpct: ['Fan speed', '%'],
  busy: ['GPU utilization', '%'],
  membusy: ['Memory utilization', '%'],
  vram: ['VRAM used', 'MiB'],
};
// Counts are drawn on integer axes.
export const COUNT_KEYS = new Set(['running', 'waiting', 'preempted']);

// The metric of a per-card sensor column (`power_b767692a3e2d8901` -> `power`), or null.
export const sensorMetric = (key) => /^([a-z]+)_(?:[0-9a-f]{16}|[0-9a-f]{32}|[0-9a-f]{4}_[0-9a-f]{2}_[0-9a-f]{2}_[0-7])$/.exec(key)?.[1] ?? null;
// What tells equal cards apart in a label: the start of the GPU ID, or the PCI bus and device (gpus.short_id).
export const shortGpuId = (id) => (id.includes(':') ? id.slice(5, 10) : id.slice(0, 8));
export const SENSOR_ORDER = Object.keys(SENSOR_METRICS);

export function metric(key) {
  const gpu = /^([a-z]+)(\d+)$/.exec(key);
  const sensor = sensorMetric(key);
  const found = METRICS[key] || (gpu && GPU_METRICS[gpu[1]]) || SENSOR_METRICS[sensor];
  const [label, unit = '', scale = 1] = found || [humanize(key), ''];
  return { label, unit, scale };
}

const LABELS = {
  id: 'Request', at: 'Finished', prompt: 'Prompt tokens', out: 'Generated', output: 'Generated', ctx: 'Context',
  ttft: 'First token (from arrival)', ttft_run: 'First token', wait: 'Queue wait', ttft_s: 'First token', pf: 'Prefill tok/s', tps: 'Decode tok/s', cached: 'Cached',
  computed: 'Computed', state: 'State', concurrency_mean: 'Concurrent mean', concurrency_peak: 'Concurrent peak',
  mixed_pct: 'Mixed %',
  decode_mean: 'Decode mean', decode_peak: 'Decode peak', prefill_mean: 'Prefill mean',
  prefill_samples: 'Prefill samples', samples: 'Samples', running: 'Running',
};

export function humanize(key) {
  return String(key).replaceAll('_', ' ').replace(/^./, (c) => c.toUpperCase());
}

export const label = (key) => LABELS[key] || (METRICS[key] ? METRICS[key][0] : humanize(key));

const PERCENT_RATIO = /hit_rate$|^expHit$|^accept$|^draft_accept$|^kv_util$/;

export function duration(seconds) {
  if (seconds < 1) return Math.round(seconds * 1000) + ' ms';
  if (seconds < 120) return fmt(seconds, 1) + ' s';
  if (seconds < 7200) return fmt(seconds / 60, 1) + ' min';
  if (seconds < 172800) return fmt(seconds / 3600, 1) + ' h';
  return fmt(seconds / 86400, 1) + ' d';
}

export function timeText(ts, withDate = true) {
  if (ts == null) return '—';
  const date = new Date(ts > 1e12 ? ts : ts * 1000);
  return withDate ? date.toLocaleString() : date.toLocaleTimeString();
}

// Format a value for a table cell, by field name.
export function display(key, value) {
  if (value == null) return '—';
  if (typeof value !== 'number') return fmt(value);
  if (key === 'at' || key === 'started_at' || key === 'ts') return timeText(value);
  if (['ttft', 'ttft_run', 'wait', 'ttft_s', 'age_s', 'prefill_s', 'uptime_s'].includes(key)) return duration(value);
  if (/bytes/.test(key)) return fmt(value / 1073741824) + ' GiB';
  if (PERCENT_RATIO.test(key)) return fmt(value * 100, 1) + '%';
  if (/_pct$/.test(key)) return fmt(value, 1) + '%';
  if (/_w$/.test(key)) return fmt(value, 1) + ' W';
  return fmt(value);
}
