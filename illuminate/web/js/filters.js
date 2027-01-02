// Filter bar markup. Settings has no filters; Hardware CPU charts ignore them.

import { comboHtml, mountCombo } from './combo.js';
import { esc, fmt, timeText } from './format.js';

// `settings` is '' or a JSON object {key: value as the server stores it (JSON text)}.
export const DEFAULT_FILTERS = { mode: 'active', version: '', epoch: '', concurrent: '', workload: '', model: '', settings: '' };
export const FILTER_TABS = ['Overview', 'Tokens', 'Requests', 'Performance', 'Memory', 'Hardware', 'Analysis'];

const opt = (value, text, current) => `<option value="${esc(value)}"${String(current) === String(value) ? ' selected' : ''}>${esc(text)}</option>`;

// A setting value as the user reads it: strings without quotes. null: the key was not reported.
export function valueText(value) {
  if (value == null) return 'not reported';
  return typeof value === 'string' ? value : JSON.stringify(value);
}

// The same for a value as the server stores it (JSON text).
export const settingText = (text) => valueText(text == null ? null : JSON.parse(text));

const chosenHtml = (chosen) => Object.entries(chosen).map(([key, value]) =>
  `<li>${esc(key)} = ${esc(settingText(value))} <button type="button" data-key="${esc(key)}">Remove</button></li>`).join('');

// The "Settings" section: the chosen key = value pairs, all of which must hold. Empty until a setting is logged.
// data-live: a reload leaves it alone, so choices that are not applied yet stay.
function settingsHtml(options, f) {
  const keys = Object.keys(options || {});
  if (!keys.length) return '';
  return `<div class="setting-filters" data-live><input type="hidden" id="fSettings" value="${esc(f.settings)}">
  <ul id="fSettingList">${chosenHtml(f.settings ? JSON.parse(f.settings) : {})}</ul>
  <div class="form-grid">${comboHtml('fSettingKey', 'Setting')}
  <label>Value<select id="fSettingValue" disabled></select></label><button type="button" id="fSettingAdd">Add setting</button></div></div>`;
}

// Wires the settings section. Choices live in the hidden #fSettings field until Apply.
export function mountFilters(root, data) {
  const hidden = root.querySelector('#fSettings');
  if (!hidden) return;
  const key = root.querySelector('#fSettingKey');
  const value = root.querySelector('#fSettingValue');
  const list = root.querySelector('#fSettingList');
  const chosen = () => (hidden.value ? JSON.parse(hidden.value) : {});
  const save = (c) => {
    hidden.value = Object.keys(c).length ? JSON.stringify(c) : '';
    list.innerHTML = chosenHtml(c);
  };
  mountCombo(root, 'fSettingKey', Object.keys(data.setting_options || {}), (name) => {
    const values = data.setting_options[name] || [];
    value.innerHTML = values.map((v) => opt(v, settingText(v), '')).join('');
    value.disabled = !values.length;
  });
  root.querySelector('#fSettingAdd').onclick = () => {
    if (key.value && value.value) save({ ...chosen(), [key.value]: value.value });
  };
  list.onclick = (ev) => {
    const name = ev.target.dataset.key;
    if (name === undefined) return;
    const c = chosen();
    delete c[name];
    save(c);
  };
}

export function activeCount(filters) {
  // The model has its own menu in the top bar, so it is not counted here.
  return Object.entries(filters).filter(([k, v]) => k !== 'model' && v !== DEFAULT_FILTERS[k]).length;
}

export function filtersHtml(data, f) {
  const versions = (data.versions || []).map((v) => opt(v, v, f.version)).join('');
  const a = data.activity;
  // The top bar chooses the model. Without a choice, one engine start is listed once, not once per model.
  const m = data.models || {};
  const merged = m.selected == null && (m.available || []).length > 1;
  const starts = new Set();
  const epochs = (data.epochs || []).filter((e) => {
    const start = merged ? String(e.epoch).split('@')[0] : e.epoch;
    return !starts.has(start) && starts.add(start);
  }).map((e) => opt(e.epoch, `${e.version} · ${timeText(e.ts)}`, f.epoch)).join('');
  const tokens = data.tab === 'Tokens';
  const sampleOnly = tokens ? ' hidden' : '';
  const shared = m.selected && (m.available || []).length > 1 && !tokens
    ? ` · Model ${esc(m.selected)} · another model worked in ${esc(fmt(m.shared_pct, 1))}% of the range` : '';
  return `<div class="form-grid">
  <label${sampleOnly}>Averaging<select id="fMode">${opt('active', 'Active only (skip idle zeros)', f.mode)}${opt('all', 'All samples', f.mode)}${opt('trimmed', 'Active, trim 5% outliers', f.mode)}</select></label>
  <label>Engine version<select id="fVersion">${opt('', 'All', f.version)}${versions}</select></label>
  <label>Engine start<select id="fEpoch">${opt('', 'All', f.epoch)}${epochs}</select></label>
  <label${sampleOnly}>Running requests<input id="fConcurrent" type="number" min="0" max="256" value="${esc(f.concurrent)}" placeholder="any"></label>
  <label${sampleOnly}>Workload<select id="fWorkload">${opt('', 'All', f.workload)}${opt('decode', 'Decode only', f.workload)}${opt('mixed', 'Decode + prefill', f.workload)}${opt('prefill', 'Prefill only', f.workload)}</select></label>
</div>
${settingsHtml(data.setting_options, f)}
<div class="actions"><button class="primary" id="fApply">Apply</button><button id="fReset">Reset</button>
<span class="muted">${a ? `Samples in range: active ${esc(fmt(a.active_pct, 1))}% · idle ${esc(fmt(a.idle_pct, 1))}% · unknown ${esc(fmt(a.unknown_pct, 1))}%` : ''}${shared}</span></div>
<p class="muted">${tokens ? 'Token totals follow model, engine version, engine start and setting filters.' : '"Active only" leaves out zero throughput samples, so decode and prefill means show speed while working. Queue, memory and hardware metrics always include every sample. Version, start and setting filters also apply to finished requests. Wall power and CPU power charts ignore the filters. To see wall power per setting value, use the comparison on the Analysis tab.'}</p>`;
}

export function readFilters(root, model = '') {
  const v = (id) => root.querySelector('#' + id).value;
  return { mode: v('fMode'), version: v('fVersion'), epoch: v('fEpoch'), concurrent: v('fConcurrent'), workload: v('fWorkload'),
    model, settings: root.querySelector('#fSettings')?.value ?? '' };
}
