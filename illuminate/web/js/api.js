// JSON helpers for the dashboard API.

import { TABS } from './format.js';

export async function getJSON(url, fetchImpl = fetch) {
  const response = await fetchImpl(url, { cache: 'no-store' });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || `HTTP ${response.status}`);
  return body;
}

async function post(url, values, fetchImpl) {
  const response = await fetchImpl(url, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(values),
  });
  if (response.ok) return { ok: true };
  const body = await response.json().catch(() => ({}));
  return { ok: false, error: body.error || `Save failed (HTTP ${response.status})` };
}

export const saveSettings = (values, fetchImpl = fetch) => post('/api/settings', values, fetchImpl);

// Ask a power meter once with settings that are not saved: {reply, fields}. Throws an Error with the reason.
export async function testMeter(meter, fetchImpl = fetch) {
  const response = await fetchImpl('/api/power-meter/test', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(meter),
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `Test failed (HTTP ${response.status})`);
  return body;
}

// A change that the user adds to the settings log of `server`.
export const addChange = (server, change, fetchImpl = fetch) =>
  post('/api/settings-log?server=' + encodeURIComponent(server), change, fetchImpl);

// Query string for the dashboard from UI state.
export function dashboardQuery(state) {
  const f = state.filters;
  const params = new URLSearchParams({ tab: state.tab, ...state.range, mode: f.mode });
  if (state.server) params.set('server', state.server);
  for (const key of ['version', 'epoch', 'concurrent', 'workload', 'model', 'settings']) if (f[key]) params.set(key, f[key]);
  if (state.tab === 'Analysis' && state.compare) params.set('compare', state.compare);
  const rq = state.ui?.requests;  // the Requests table is paged, sorted and filtered by the server
  if (state.tab === 'Requests' && rq) {
    params.set('rq_page', String(rq.page));
    params.set('rq_size', String(rq.pageSize));
    params.set('rq_sort', rq.sortKey);
    params.set('rq_dir', rq.descending ? 'desc' : 'asc');
    if (rq.filter) params.set('rq_id', rq.filter);
  }
  return params.toString();
}

// Full reloads follow the bucket width (min 5 s, max 60 s); live values refresh on every event.
export function reloadInterval(data) {
  const bucket = data?.range?.bucket_s || 5;
  return Math.min(60, Math.max(5, bucket)) * 1000;
}

// Recent dashboard responses by query: a tab or range seen before draws at once while it reloads.
export class ResponseCache {
  constructor(limit = 24) {
    this.limit = limit;
    this.entries = new Map();
  }

  get(key) {
    const value = this.entries.get(key);
    if (value !== undefined) this.set(key, value);
    return value;
  }

  set(key, value) {
    this.entries.delete(key);
    this.entries.set(key, value);
    if (this.entries.size > this.limit) this.entries.delete(this.entries.keys().next().value);
  }
}

// Queries for the other tabs with the same range and filters, loaded in the background.
// Settings is left out: it holds a form that must never show stale values.
export function prefetchQueries(state, tabs = TABS) {
  const { all, start, end } = state.range;
  if (all || (end ?? Date.now() / 1000) - start > 31 * 86400) return [];
  // A comparison is heavy, so only the Analysis tab's own load asks for it.
  return tabs.filter((tab) => tab !== state.tab && tab !== 'Settings').map((tab) => dashboardQuery({ ...state, tab, compare: '' }));
}
