import { duration, esc, fmt, timeText } from '../format.js';
import { card, details } from '../ui.js';

const option = (value, text, selected) => `<option value="${esc(value)}"${selected ? ' selected' : ''}>${esc(text)}</option>`;
const input = (name, value, attrs = '') => `<input data-field="${name}" value="${esc(value ?? '')}" ${attrs}>`;
const field = (text, control) => `<label>${esc(text)}${control}</label>`;
const saveBar = '<div class="save-bar"><span class="save-status" id="saveStatus" role="status"></span><button class="primary" id="save" disabled>Save</button></div>';
const number = (value) => (value === '' ? null : Number(value));

export function statusCard(d) {
  const s = d.status || {};
  const denied = (s.powercap_error || '').toLowerCase().includes('permission');
  const rows = [
    ['Engine', s.ok ? 'Connected' : 'Unavailable' + (s.error ? ': ' + s.error : '')],
    ['Last engine sample', timeText(s.last)],
    ['CPU power (RAPL)', denied ? 'Permission denied' : s.powercap_error || (s.powercap_domains?.length ? 'Reading ' + s.powercap_domains.join(', ') : 'No counters found')],
    ['Board sensors (IPMI)', s.bmc_error || (s.bmc_last ? 'Last read ' + timeText(s.bmc_last) : 'Not read yet')],
    ['Power meter', s.power_error || 'OK'],
    ['Engine configuration', s.config_source || 'Not available'],
    ['Settings log', s.settings_error || (s.settings_last ? 'Last read ' + timeText(s.settings_last) : 'Not read yet')],
  ];
  const fix = denied ? `<div class="hint"><p>Illuminate cannot read the CPU energy counters, so the wall power estimate is unavailable. Run <code>./setup.sh</code> again in the project folder. It sets the container options that the counters need. If you start Compose by hand, the service needs <code>user: root</code> and <code>security_opt: systempaths=unconfined</code>, and on a host with AppArmor also <code>apparmor=unconfined</code>.</p><p class="muted">Readable energy counters allow a power side channel (CVE-2020-8694).</p></div>` : '';
  return card('Collector status', `<table class="kv">${rows.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join('')}</table>${fix}`);
}

export const NETWORK_METER = 'meter:network';
const AUTHS = [['none', 'None'], ['basic', 'User and password (basic)'], ['digest', 'User and password (digest)'], ['bearer', 'Token (bearer)']];
const POWER_UNITS = [['W', 'W'], ['kW', 'kW'], ['mW', 'mW']];
const ENERGY_UNITS = [['kWh', 'kWh'], ['Wh', 'Wh'], ['Wmin', 'Watt-minutes']];

// The choices of a field of the meter's reply. The value is the field's path as JSON.
export function pathOptions(fields, selected, none) {
  const chosen = JSON.stringify(selected || []);
  const known = fields.some((f) => JSON.stringify(f.path) === chosen);
  const rows = known || chosen === '[]' ? fields : [{ path: selected }, ...fields];
  return option('[]', none, chosen === '[]') + rows.map((f) =>
    option(JSON.stringify(f.path), f.path.join(' › ') + (f.value === undefined ? '' : ` = ${f.value}`), JSON.stringify(f.path) === chosen)).join('');
}

function meterForm(d) {
  const kinds = d.meter_kinds || [];
  const saved = d.settings.power_meter;
  const m = saved || { type: kinds[0]?.type, ...kinds[0]?.defaults };
  const part = (name) => `data-field="power_meter" data-part="${name}"`;
  const choice = (name, rows) => `<select ${part(name)}>${rows.map(([v, text]) => option(v, text, v === m[name])).join('')}</select>`;
  const text = (name, attrs = '') => `<input ${part(name)} value="${esc(m[name] ?? '')}" autocomplete="off" ${attrs}>`;
  return `<div id="meter"${d.settings.power_sensor === NETWORK_METER ? '' : ' hidden'}>
  <div class="form-grid">
    ${field('Meter', choice('type', kinds.map((k) => [k.type, k.label])))}
    ${field('Address', text('url', 'placeholder="192.168.1.50"'))}
    ${field('Login', choice('auth', AUTHS))}
    ${field('User', text('user'))}
    ${field('Password or token', `<input ${part('secret')} type="password" autocomplete="new-password" placeholder="${saved?.secret_set ? 'saved; type to replace' : ''}">`)}
  </div>
  <div class="actions"><button type="button" id="meterTest">Test connection</button><span class="save-status" id="meterStatus" role="status"></span></div>
  <pre id="meterReply" hidden></pre>
  <div class="form-grid">
    ${field('Current power field', `<select ${part('power_path')}>${pathOptions([], m.power_path, 'Select a field')}</select>`)}
    ${field('Power unit', choice('power_unit', POWER_UNITS))}
    ${field('Total energy field', `<select ${part('energy_path')}>${pathOptions([], m.energy_path, 'None: no energy check')}</select>`)}
    ${field('Energy unit', choice('energy_unit', ENERGY_UNITS))}
  </div>
  <h3>Estimate to compare with</h3></div>`;
}

// The meter settings in the form. An untouched password is left out: the server keeps the one it has.
export function meterOf(fields) {
  const meter = {};
  for (const f of fields) {
    const { field: name, part } = f.dataset;
    if (name !== 'power_meter' || (part === 'secret' && !f.value)) continue;
    meter[part] = part.endsWith('_path') ? JSON.parse(f.value) : f.value;
  }
  return meter;
}

export function powerForm(d) {
  const s = d.settings;
  const sensors = d.sensors || [];
  const known = s.power_sensor === NETWORK_METER || sensors.some((x) => x.id === s.power_sensor);
  const sources = option('', 'Estimate from CPU, GPU and modeled parts', !s.power_sensor) + sensors.map((x) =>
    option(x.id, `Meter: ${x.driver} / ${x.label} / ${x.measurement} · ${fmt(x.watts)} W`, x.id === s.power_sensor)).join('') +
    option(NETWORK_METER, 'Meter on the network (smart plug)', s.power_sensor === NETWORK_METER) +
    (s.power_sensor && !known ? option(s.power_sensor, 'Previously selected sensor (unavailable)', true) : '');
  const numeric = 'type=number data-number min=0';
  return card('System power', `<div class="form-grid">
    ${field('Wall power source', `<select data-field="power_sensor">${sources}</select>`)}
    ${field('Electricity price (cents/kWh)', input('cents_per_kwh', s.cents_per_kwh, `${numeric} step=0.01`))}
  </div>
  ${meterForm(d)}
  <div class="form-grid" id="modeled"${s.power_sensor && s.power_sensor !== NETWORK_METER ? ' hidden' : ''}>
    ${field('Motherboard allowance (W)', input('estimate_board_w', s.estimate_board_w, `${numeric} max=1000 step=1`))}
    ${field('Other components baseline (W)', input('estimate_other_w', s.estimate_other_w, `${numeric} max=1000 step=0.1`))}
    ${field('PSU efficiency', `<select data-field="estimate_efficiency_mode">${option('rm1000x_115v', 'Corsair RM1000x curve, 115 V', s.estimate_efficiency_mode === 'rm1000x_115v')}${option('fixed', 'Fixed percentage', s.estimate_efficiency_mode === 'fixed')}${option('none', 'No wall estimate', s.estimate_efficiency_mode === 'none')}</select>`)}
    ${field('Fixed efficiency (%)', input('estimate_efficiency_pct', s.estimate_efficiency_pct, 'type=number data-number min=1 max=100 step=0.1'))}
  </div>
  ${details('How wall power works', `<p>Pick a meter only if it measures the whole system, for example a smart PSU or a smart plug. Its reading is then the wall power, and "everything else" is that reading less the measured CPU and GPU power.</p><p>Illuminate asks a network meter every second. If you pick a total energy field, the Overview compares that counter with the readings and with the estimate, from the day you add the meter. Older history does not change. Illuminate stores the password or token without encryption in its database and never sends it to this page.</p><p>The estimate adds measured CPU package power (RAPL, all sockets) and measured GPU board power (AMD and Intel cards through hwmon, NVIDIA cards through nvidia-smi) to modeled values for everything else. The motherboard allowance is fixed and includes a small BMC load. RAM follows memory occupancy, NVMe follows disk busy time, ixgbe/i40e network ports follow traffic, and motherboard fans follow PWM duty. Missing inputs use idle values that add up to 12.5 W; the baseline setting shifts the total by its difference from 12.5 W.</p><p>The PSU curve interpolates <a href="https://www.cybenetics.com/evaluations/psus/2396/cert/" target="_blank" rel="noopener">Cybenetics measurements</a> of the RM1000x ATX 3.1 at 115 V, from 20 to 999 W DC. Outside that range there is no wall estimate. The estimate needs the CPU reading. It adds every AMD, Intel or NVIDIA GPU on the PCI bus that reports power, and the Overview names each card that does not. Intel integrated graphics are not counted because the CPU package power includes them. Changes apply to new samples only.</p>`, 'power-help')}`);
}

export function chartForm(d, wide = false) {
  const limits = d.settings.chart_limits || {};
  const bound = (key, end, text) => field(text, `<input data-field="chart_limits" data-limit="${key}" data-end="${end}" value="${esc(limits[key]?.[end === 'min' ? 0 : 1] ?? '')}" type=number min=0>`);
  const pair = (key, name) => bound(key, 'min', `${name} minimum`) + bound(key, 'max', `${name} maximum`);
  return card('Chart ranges', `<p class="muted">Leave blank to scale to the data. Values outside a fixed range are drawn at the edge; the peak above each chart stays exact.</p>
    <div class="form-grid ${wide ? 'quarters' : 'half'}">${pair('decode', 'Decode')}${pair('prefillRate', 'Prefill')}</div>`);
}

export function labelForm(d) {
  // A detected version wins over a label, so only the other starts can take one.
  const unnamed = (d.epochs || []).filter((e) => e.provenance !== 'detected');
  if (!unnamed.length) return '';
  const options = option('', 'Select an engine start', true) + unnamed.map((e) =>
    option(e.epoch, `${timeText(e.ts)} · ${e.version} (${e.provenance})`, false)).join('');
  return card('Historical version labels', `<p class="muted">Name the engine version for an old engine start that did not report one. A detected version always takes precedence.</p>
    <div class="form-grid">${field('Engine start', `<select data-field="label_epoch">${options}</select>`)}${field('Version', input('label_version', '', 'placeholder="for example 2.4.1"'))}</div>`);
}

export function render(d) {
  const l = d.latest || {};
  const labels = labelForm(d);
  const engine = `<table class="kv"><tr><td>Version</td><td>${esc(l.version)}</td></tr><tr><td>Started</td><td>${esc(timeText(l.started_at))}</td></tr><tr><td>Uptime</td><td>${esc(l.uptime_s != null ? duration(l.uptime_s) : '—')}</td></tr><tr><td>Illuminate</td><td>${esc(d.version)}</td></tr></table>`;
  return `<div class="grid">${statusCard(d)}${card('Engine', engine + '<p class="muted">Raw samples are kept 30 days; finished requests are kept indefinitely. Expose the dashboard only on a trusted network: its optional login is not real security.</p>')}</div>` +
    powerForm(d) + (labels ? `<div class="grid">${chartForm(d)}${labels}</div>` : chartForm(d, true)) + saveBar;
}

// The POST body for the changed fields only. `fields` is every field, for settings that span more than one.
export function collect(changed, fields, d) {
  const body = {};
  const valueOf = (name) => fields.find((f) => f.dataset.field === name).value.trim();
  for (const control of changed) {
    const { field: name, limit } = control.dataset;
    if (name === 'chart_limits') {
      body.chart_limits ??= { ...d.settings.chart_limits };
      const [lo, hi] = ['min', 'max'].map((end) => number(fields.find((f) => f.dataset.limit === limit && f.dataset.end === end).value));
      if (lo == null && hi == null) delete body.chart_limits[limit];
      else body.chart_limits[limit] = [lo ?? 0, hi];
    } else if (name === 'label_epoch' || name === 'label_version') {
      const epoch = valueOf('label_epoch');
      const version = valueOf('label_version');
      if (!epoch) return { error: 'Select an engine start first.' };
      if (!version) return { error: 'Type a version first.' };
      body.historical_labels = { ...d.settings.historical_labels, [epoch]: version };
    } else if (name !== 'power_meter') {
      body[name] = control.dataset.number !== undefined ? number(control.value) : control.value;
    }
  }
  // The meter goes as a whole, and only while it is the source: a form that is hidden again can be half filled in.
  const networked = fields.some((f) => f.dataset.field === 'power_sensor' && f.value === NETWORK_METER);
  if (networked && changed.some((f) => ['power_sensor', 'power_meter'].includes(f.dataset.field))) body.power_meter = meterOf(fields);
  return body;
}

function mountMeter(root, fields, d, ctx, update) {
  const button = root.querySelector('#meterTest');
  if (!button) return;
  const part = (name) => fields.find((f) => f.dataset.part === name);
  const status = root.querySelector('#meterStatus');
  const reply = root.querySelector('#meterReply');
  const report = (text, ok) => { status.textContent = text; status.className = 'save-status ' + (ok ? 'ok' : 'bad'); };
  const setPaths = (found, paths) => {
    part('power_path').innerHTML = pathOptions(found, paths.power_path, 'Select a field');
    part('energy_path').innerHTML = pathOptions(found, paths.energy_path, 'None: no energy check');
  };
  part('type').onchange = () => {
    const { power_path, energy_path, ...simple } = d.meter_kinds.find((k) => k.type === part('type').value).defaults;
    for (const [name, value] of Object.entries(simple)) part(name).value = value;
    setPaths([], { power_path, energy_path });
    update();
  };
  button.onclick = async () => {
    button.disabled = true;
    reply.hidden = true;
    report('Asking the meter…', true);
    try {
      const meter = meterOf(fields);
      const result = await ctx.testMeter(meter);
      reply.textContent = JSON.stringify(result.reply, null, 2);
      reply.hidden = false;
      setPaths(result.fields, meter);
      report(result.fields.length ? 'Connected. Check the two fields below, then save.' : 'Connected, but the reply holds no numbers.', result.fields.length > 0);
    } catch (error) {
      report(String(error.message || error), false);
    } finally {
      button.disabled = false;
    }
  };
}

export function mount(root, d, ctx) {
  const button = root.querySelector('#save');
  if (!button) return;
  const fields = [...root.querySelectorAll('[data-field]')];
  const initial = new Map(fields.map((f) => [f, f.value]));
  const changed = () => fields.filter((f) => f.value !== initial.get(f));
  const report = (text, ok) => {
    const status = root.querySelector('#saveStatus');
    status.textContent = text;
    status.className = 'save-status ' + (ok ? 'ok' : 'bad');
  };
  const update = () => {
    const source = fields.find((f) => f.dataset.field === 'power_sensor');
    const modeled = root.querySelector('#modeled');
    if (source && modeled) modeled.hidden = source.value !== '' && source.value !== NETWORK_METER;
    const meter = root.querySelector('#meter');
    if (source && meter) meter.hidden = source.value !== NETWORK_METER;
    button.disabled = !Object.keys(collect(changed(), fields, d)).length;
    report('', true);
  };
  for (const f of fields) f.oninput = f.onchange = update;
  mountMeter(root, fields, d, ctx, update);
  button.onclick = async () => {
    const body = collect(changed(), fields, d);
    if (body.error) return report(body.error, false);
    const failed = (text) => { button.disabled = false; report(text, false); };
    button.disabled = true;
    report('Saving…', true);
    try {
      const result = await ctx.save(body);
      if (!result.ok) return failed(result.error);
      await ctx.refresh();
      report('Saved', true); // after the refresh, so the redrawn page keeps the message
    } catch (error) {
      failed(String(error.message || error));
    }
  };
}
