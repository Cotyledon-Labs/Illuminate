import { EVENT_LABEL, duration, esc, fmt, timeText } from '../format.js';
import { getJSON } from '../api.js';
import { comboHtml, mountCombo } from '../combo.js';
import { settingText } from '../filters.js';
import { card, concurrencyCard, details, kvTable, table } from '../ui.js';
import { DEFAULT_PAGING, changesCard, clip, mountChanges, mountClips } from './changes.js';

export function eventsTable(events) {
  if (!events?.length) return '<p class="empty">No engine starts recorded.</p>';
  const rows = [...events].reverse().map((e) => {
    const changes = e.config_changes ? Object.entries(e.config_changes).map(([k, v]) => `${k}: ${JSON.stringify(v.before)} → ${JSON.stringify(v.after)}`).join('; ') : '';
    return `<tr><td>${esc(timeText(e.ts))}</td><td><span class="tag ${esc(e.kind.replace(' ', '-'))}">${esc(EVENT_LABEL[e.kind] || e.kind)}</span></td><td>${esc(e.version)}</td><td>${esc(e.provenance)}</td><td class="wrap">${esc(changes || '—')}</td></tr>`;
  }).join('');
  return `<div class="table-wrap"><table><thead><tr><th>Time</th><th>Event</th><th>Version</th><th>Version source</th><th>Config changes</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

export function versionTable(byVersion) {
  const rows = Object.entries(byVersion || {}).map(([version, v]) => ({
    version, decode_mean: v.decode.mean, decode_p95: v.decode.p95, prefill_mean: v.prefill.mean, prefill_p95: v.prefill.p95, samples: v.decode.n,
  }));
  return table(rows, ['version', 'decode_mean', 'decode_p95', 'prefill_mean', 'prefill_p95', 'samples']);
}

const option = (value, text, selected) => `<option value="${esc(value)}"${selected ? ' selected' : ''}>${esc(text)}</option>`;
const DIFF_CLASS = { '+': 'add', '-': 'del', '@': 'hunk' };

// One kept configuration or template file version as a unified diff against an older version.
export function diffHtml(diff) {
  const from = diff.before == null ? 'first version' : timeText(diff.before);
  const head = `<p class="muted">${esc(diff.path)}: ${esc(from)} → ${esc(timeText(diff.after))}</p>`;
  if (!diff.lines?.length) return head + `<p class="empty">${esc(diff.note || 'No difference.')}</p>`;
  const lines = diff.lines.map((l) => `<span class="${DIFF_CLASS[l[0]] || 'same'}">${esc(l)}</span>`).join('\n');
  return `${head}<pre class="diff">${lines}</pre>`;
}

export function versionOptions(versions, path, selected) {
  return versions.filter((v) => v.path === path).map((v) => option(v.ts, timeText(v.ts), v.ts === selected)).join('');
}

// `chosen` is the difference that the user picked: { path, after, before, html }. It stays while the file still has
// both versions; else the card shows the newest difference.
function configCard(d, chosen) {
  const versions = d.config_files || [];
  if (!versions.length || !d.config_diff) {
    return card('Engine configuration files', '<p class="empty">No configuration file read yet.</p>');
  }
  const has = (ts) => versions.some((v) => v.path === chosen.path && v.ts === ts);
  const kept = chosen && has(chosen.after) && (chosen.before == null || has(chosen.before));
  const { path, after, before, html } = kept ? chosen : { ...d.config_diff, before: null, html: diffHtml(d.config_diff) };
  const paths = [...new Set(versions.map((v) => v.path))];
  return card('Engine configuration files', `<p class="muted">Each version of the engine configuration and the template files it names. Secret-looking values are stored as a short hash.</p>
    <div class="form-grid"><label>File<select id="configPath">${paths.map((p) => option(p, p, p === path)).join('')}</select></label>
    <label>Version<select id="configAfter">${versionOptions(versions, path, after)}</select></label>
    <label>Compare with<select id="configBefore">${option('', 'Previous version', before == null)}${versionOptions(versions, path, before)}</select></label></div>
    <div id="configDiff">${html}</div>`);
}

const cell = (text) => `<td>${esc(text)}</td>`;
const stat = (s, key) => (s?.n ? fmt(s[key]) : '—');

// One row per value of the chosen setting: time covered, throughput, wall power (working and idle) and output tokens
// per joule.
function compareCard(d) {
  if (!Object.keys(d.setting_options || {}).length) return card('Compare one setting', '<p class="empty">No settings logged yet.</p>');
  const c = d.comparison;
  if (!c && !d.compare_keys?.length) return card('Compare one setting', '<p class="empty">No setting changed in this period. Choose a longer range.</p>');
  const pick = comboHtml('compareKey', 'Setting', c?.key, { bare: true, placeholder: 'Search settings' });
  if (!c) return card('Compare one setting', pick + '<p class="empty">Choose a setting to compare its values. The list holds the settings that changed in this period.</p>');
  // With other models, wall power is shared: a column shows how much of each row's working time another model worked.
  const shared = c.rows.some((r) => r.shared_pct != null);
  const head = ['Value', 'Time', 'Working time', 'Decode mean', 'Decode P95', 'Prefill mean', 'Prefill P95', 'Working power', 'Idle power', 'Output tokens', 'Tokens per joule',
    ...(shared ? ['Other model working'] : [])];
  // Only a table with both sources marks the estimates: else the note under it says where all the values come from.
  const about = (text, estimated) => (c.power_source === 'mixed' && estimated && text !== '—' ? `≈${text}` : text);
  const watts = (w, estimated) => about(w == null ? '—' : `${fmt(w, 0)} W`, estimated);
  const time = (s) => (s ? duration(s) : '0 s');
  const rows = c.rows.map((r) => `<tr><td>${clip(settingText(r.value), 'value')}</td>` + [time(r.seconds), time(r.working_seconds), stat(r.decode, 'mean'), stat(r.decode, 'p95'),
    stat(r.prefill, 'mean'), stat(r.prefill, 'p95'), watts(r.working_watts, r.working_estimated), watts(r.idle_watts, r.idle_estimated), fmt(r.out_tokens, 0),
    about(fmt(r.tokens_per_joule), r.working_estimated), ...(shared ? [r.shared_pct == null ? '—' : `${fmt(r.shared_pct, 1)}%`] : [])].map(cell).join('') + '</tr>').join('');
  const source = { meter: 'the power meter.', estimate: 'the estimate.',
    mixed: 'the power meter, or from the estimate for the time without a meter. A "≈" marks each value that uses the estimate.' }[c.power_source];
  const note = shared ? ' Wall power and energy are the whole host\'s, so working time shared with another model lowers tokens per joule.' : '';
  return card('Compare one setting', `${pick}<div class="table-wrap"><table><thead><tr>${head.map((h) => `<th>${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div>
    <p class="muted">Each row covers the time in this range when the setting had that value, inside the other filters. Wall power from ${source} Tokens per joule: generated tokens of the requests that finished in that time, divided by the wall energy used while the engine worked. Idle time does not count. A concurrency or workload filter leaves tokens per joule empty, because one request can run through several of them.${note}</p>`);
}

// The difference view loads other versions on demand; `ctx.fetch` replaces fetch in tests.
export function mount(root, d, ctx) {
  mountCombo(root, 'compareKey', d.compare_keys || [], (key) => ctx.compare(key));
  mountClips(root, ctx);
  mountChanges(root, d, ctx);
  const path = root.querySelector('#configPath');
  if (!path) return;
  const after = root.querySelector('#configAfter');
  const before = root.querySelector('#configBefore');
  const out = root.querySelector('#configDiff');
  const ui = ctx.ui ?? {};
  const show = async () => {
    const choice = { path: path.value, after: Number(after.value), before: before.value ? Number(before.value) : null, html: out.innerHTML };
    ui.config = choice;
    const params = new URLSearchParams({ path: path.value, after: after.value });
    if (before.value) params.set('before', before.value);
    try {
      choice.html = diffHtml(await getJSON('/api/config-diff?' + params, ctx.fetch));
    } catch (error) {
      choice.html = `<p class="empty">${esc(error.message || error)}</p>`;
    }
    if (ui.config === choice) out.innerHTML = choice.html; // else the user has picked another one since
  };
  path.onchange = () => {
    const newest = d.config_files.find((v) => v.path === path.value).ts;
    after.innerHTML = versionOptions(d.config_files, path.value, newest);
    after.value = String(newest);
    before.innerHTML = option('', 'Previous version', true) + versionOptions(d.config_files, path.value, null);
    before.value = '';
    return show();
  };
  after.onchange = show;
  before.onchange = show;
}

export function render(d, ctx) {
  const a = d.activity || {};
  return (concurrencyCard(d) || card('Throughput by running requests', '<p class="empty">No decode or prefill in this period.</p>')) +
    `<div class="grid">${card('Engine activity', `<p>Engine active ${esc(fmt(a.active_pct, 1))}% · idle ${esc(fmt(a.idle_pct, 1))}% · unknown ${esc(fmt(a.unknown_pct, 1))}% of readings.</p>`)}` +
    `${card('Throughput by engine version', versionTable(d.by_version))}</div>` +
    card('Scheduler step counts by engine start', kvTable(d.scheduler, { empty: 'No scheduler counters in this period.' })) +
    compareCard(d) +
    card('Engine history', eventsTable(d.events) + details('Raw events', `<pre>${esc(JSON.stringify(d.events, null, 2))}</pre>`, 'events-raw')) +
    changesCard(d, ctx?.ui?.changes ?? DEFAULT_PAGING) + configCard(d, ctx?.ui?.config);
}
