import { SERIES_MAX, multiChartCard } from '../chart.js';
import { SENSOR_ORDER, esc, sensorMetric, timeText } from '../format.js';
import { card, chartGrid, details, kvTable, table } from '../ui.js';

const LINK_KEYS = ['lkUp', 'lkDn', 'lkAr'];

// A sensor with no reading shows as na, - or nothing.
const isBlank = (v) => v == null || ['', '-', 'na', 'n/a'].includes(String(v).trim().toLowerCase());

export function gpuSummary(d) {
  const found = d.gpus || [];
  const foundRows = found.map((g) => ({ name: g.name, unique_id: g.unique_id, pci_address: g.pci_address, driver: g.driver, vbios_version: g.vbios_version, name_source: g.name_source }));
  return card('GPUs', `
    ${table(foundRows, ['name', 'unique_id', 'pci_address', 'driver', 'vbios_version', 'name_source'], { empty: 'No AMD, Intel or NVIDIA GPUs found.' })}
    <p class="muted">Only PCI devices bound to the amdgpu, nvidia, i915 or xe driver count as GPUs, so a BMC display adapter is not listed.</p>
    ${found.map(({ gpu_id, ...g }) => details(`${g.name} · ${g.pci_address}`, kvTable(g, { raw: false }), 'gpu-' + g.pci_address)).join('')}`, { id: 'gpus' });
}

export function bmcCard(d) {
  const sensors = d.bmc?.sensors || {};
  const rows = Object.entries(sensors).map(([sensor, v]) => ({ sensor, value: v.value, unit: v.unit, status: v.status }))
    .filter((r) => !isBlank(r.value));
  const err = d.status?.bmc_error;
  return card('Board sensors (IPMI)', `<p class="muted">Last read ${esc(timeText(d.bmc?.ts))}${err ? ' · ' + esc(err) : ''}</p>${table(rows, ['sensor', 'value', 'unit', 'status'], { empty: 'No IPMI readings.' })}`, { id: 'bmc' });
}

const LINK_NOTE = '<p class="muted">Data rates the engine reports, summed over all cards, not per GPU. Up is host memory to the GPUs (expert and KV streaming), down is GPU to host, all-reduce is GPU to GPU. The engine does not document the units; they are read as bytes per second.</p>';

// One chart per sensor with a line per card, up to SERIES_MAX cards in a chart. More cards make more sets of charts.
export function sensorSets(d) {
  const cards = d.gpu_groups || [];
  const sets = [];
  for (let i = 0; i < cards.length; i += SERIES_MAX) {
    const members = cards.slice(i, i + SERIES_MAX);
    const metrics = [...new Set(members.flatMap((g) => g.keys.map(sensorMetric)))]
      .sort((a, b) => (SENSOR_ORDER.indexOf(a) + 1 || 99) - (SENSOR_ORDER.indexOf(b) + 1 || 99));
    const charts = metrics.map((m) => {
      const found = members.map((g) => [g, g.keys.find((k) => sensorMetric(k) === m)]).filter(([, k]) => k);
      return multiChartCard(found.map(([, k]) => k), found.map(([g]) => g.label || g.title), d.charts);
    });
    const title = cards.length <= SERIES_MAX ? 'GPUs' : members.length === 1 ? `GPU ${i + 1}` : `GPUs ${i + 1}–${i + members.length}`;
    sets.push(`<h2 class="group">${esc(title)}</h2><div class="grid">${charts.join('')}</div>`);
  }
  return sets.join('');
}

export function render(d) {
  const groups = sensorSets(d);
  const links = chartGrid(d, LINK_KEYS);
  return (groups || '<p class="empty">No GPU sensor readings in this period.</p>') +
    (links ? '<h2 class="group">Interconnect</h2>' + LINK_NOTE + links : '') +
    '<h2 class="group">CPU</h2><p class="muted">From RAPL energy counters, summed over all sockets. Package power includes the cores, so the two charts overlap. These charts ignore the workload and version filters.</p>' +
    chartGrid(d, ['cpu_package_w', 'cpu_core_w']) + gpuSummary(d) + bmcCard(d);
}
