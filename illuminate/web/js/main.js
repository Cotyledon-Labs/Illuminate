// Page wiring: state, navigation, loading, live updates and chart drawing.
// Views in tabs/*.js turn data into HTML; this file owns the DOM.

import { ResponseCache, addChange, dashboardQuery, getJSON, prefetchQueries, reloadInterval, saveSettings, testMeter } from './api.js';
import { draw, layout, tooltipHtml } from './chart.js';
import { DEFAULT_FILTERS, FILTER_TABS, activeCount, filtersHtml, mountFilters, readFilters } from './filters.js';
import { TABS, esc, pageTitle } from './format.js';
import { mountRange, rangeText, readRange } from './range.js';
import { LiveRequests, onlyModel } from './live.js';
import { patchRows } from './livetable.js';
import { morph } from './morph.js';
import { statusText } from './ui.js';
import * as serverView from './server.js';
import { whileVisible } from './streams.js';
import * as analysis from './tabs/analysis.js';
import * as hardware from './tabs/hardware.js';
import * as memory from './tabs/memory.js';
import * as overview from './tabs/overview.js';
import * as performance from './tabs/performance.js';
import * as requests from './tabs/requests.js';
import * as settings from './tabs/settings.js';
import * as tokens from './tabs/tokens.js';

const VIEWS = { Overview: overview, Tokens: tokens, Requests: requests, Performance: performance, Memory: memory, Hardware: hardware, Analysis: analysis, Settings: settings };
const $ = (id) => document.getElementById(id);
const cache = new ResponseCache();
let running = new LiveRequests();
const clock = () => globalThis.performance.now(); // `performance` here is the Performance tab module

// One animation frame per display refresh while requests run; none while the engine is idle.
let frame = 0;
function drawRunning() {
  frame = 0;
  const container = $('running-rows');
  if (container) {
    const [rows, slots] = onlyModel(running.rows(clock()), running.slots, state.filters.model);
    patchRows({ container, empty: $('running-empty'), table: $('running-table') }, rows, slots);
  }
  if (running.active) frame = requestAnimationFrame(drawRunning);
}
const startRunning = () => { if (!frame) frame = requestAnimationFrame(drawRunning); };

const state = {
  server: '', servers: [], tab: 'Overview', range: { hours: 1 }, filters: { ...DEFAULT_FILTERS }, compare: '', data: null, loadedAt: 0, seq: 0, showFilters: false,
  ui: { requests: { page: 0, pageSize: 10, sortKey: 'at', descending: true, filter: '' }, changes: { page: 0, pageSize: 10, showHidden: false, draft: null, note: '' }, config: null },
};

// The selected server. Every server gets the tabs that its readings can fill.
const current = () => state.servers.find((s) => s.id === state.server);
const currentTabs = () => serverView.tabsFor(TABS, current());
const fixTab = () => { if (!currentTabs().includes(state.tab)) state.tab = currentTabs()[0]; };

function readHash() {
  const p = new URLSearchParams(location.hash.slice(1));
  state.server = p.get('server') || '';
  if (TABS.includes(p.get('tab'))) state.tab = p.get('tab');
  state.range = readRange(p);
}

function writeHash() {
  const params = new URLSearchParams({ tab: state.tab, ...state.range });
  if (state.server) params.set('server', state.server);
  history.replaceState(null, '', '#' + params);
}

// Make the content of `node` match `html`. Only what differs changes.
function update(node, html) {
  const fresh = node.cloneNode(false);
  fresh.innerHTML = html;
  morph(node, fresh);
}

const setAttribute = (node, name, value) => { if (node.getAttribute(name) !== value) node.setAttribute(name, value); };

// The tab strip can scroll sideways. Bring the open tab into view when it changes, not on each reload,
// so a strip that the user scrolled stays put.
let revealed = '';
const revealTab = () => $('tabs').querySelector('.on')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });

// Below 1240 px (style.css) the tabs are the last row. Keyboard focus follows the page's order, so they move there too.
function placeTabs(oneLine) {
  const nav = $('tabs').parentElement;
  if (oneLine) document.querySelector('.brand').after(nav);
  else document.querySelector('.topbar').append(nav);
}

function renderNav() {
  const label = rangeText(state.range);
  document.title = pageTitle(state.tab, label);
  update($('tabs'), currentTabs().map((t) => `<button role="tab" class="${t === state.tab ? 'on' : ''}" data-tab="${t}">${t}</button>`).join(''));
  $('rangeLabel').textContent = label;
  setAttribute($('ranges'), 'title', `Time range: ${label}`);
  $('ranges').classList.toggle('long', label.length > 'All time'.length);
  const n = activeCount(state.filters);
  const toggle = $('filterToggle');
  update(toggle, `${n ? `Filters (${n})` : 'Filters'}<span class="chevron" aria-hidden="true"></span>`);
  toggle.classList.toggle('open', state.showFilters);
  setAttribute(toggle, 'aria-expanded', String(state.showFilters));
  toggle.hidden = !FILTER_TABS.includes(state.tab);
  $('ranges').hidden = state.tab === 'Settings';
  if (state.tab !== revealed) {
    revealed = state.tab;
    revealTab();
  }
}

// The tooltip holds the whole text: a narrow bar shows only the dot.
function setStatus(ok, text, title) {
  update($('status'), `<span class="dot ${ok ? 'ok' : 'bad'}"></span><span class="status-text">${esc(text)}</span>`);
  setAttribute($('status'), 'title', title);
}

function renderStatus() {
  const s = statusText(state.data);
  setStatus(s.ok, s.text, s.error ? `${s.text} · ${s.error}` : s.text);
  update($('version'), esc('v' + state.data.version));
}

// The panel is drawn anew only when the applied filters change. A reload keeps the choices that are not applied yet.
let drawnFilters = '';
const filtersKey = () => JSON.stringify([state.server, state.filters]);
function renderFilters() {
  const box = $('filters');
  box.hidden = !state.showFilters || !FILTER_TABS.includes(state.tab);
  if (box.hidden) return;
  const html = filtersHtml(state.data, state.filters);
  if (drawnFilters !== filtersKey()) box.innerHTML = html;
  else update(box, html);
  drawnFilters = filtersKey();
  $('fApply').onclick = () => { state.filters = readFilters(box, state.filters.model); drawnFilters = filtersKey(); load(); };
  $('fReset').onclick = () => { state.filters = { ...DEFAULT_FILTERS, model: state.filters.model }; drawnFilters = ''; load(); };
  mountFilters(box, state.data);
}

function mountCharts(root, data = state.data) {
  const tooltip = $('tooltip');
  for (const fig of root.querySelectorAll('figure.chart')) {
    const canvas = fig.querySelector('canvas');
    if (!canvas) continue;
    const key = fig.dataset.key;
    const width = Math.max(240, canvas.clientWidth);
    const height = 200;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    const ctx = canvas.getContext('2d');
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    const keys = fig.dataset.keys ? JSON.parse(fig.dataset.keys) : null;
    const L = layout({ width, height, key, points: data.charts[key].points, start: data.range.start, end: data.range.end,
      series: keys && keys.map((k) => data.charts[k]?.points), labels: keys && JSON.parse(fig.dataset.labels),
      overlay: fig.querySelector('.legend') ? data.running : null, limits: data.chart_limits?.[key] });
    draw(ctx, L, data.events);
    canvas.onmousemove = (ev) => {
      const rect = canvas.getBoundingClientRect();
      const html = tooltipHtml(L, key, L.T(((ev.clientX - rect.left) / rect.width) * width), data.events);
      tooltip.hidden = !html;
      if (!html) return;
      tooltip.innerHTML = html;
      tooltip.style.left = Math.min(window.innerWidth - tooltip.offsetWidth - 12, ev.clientX + 14) + 'px';
      tooltip.style.top = ev.clientY + 14 + 'px';
    };
    canvas.onmouseleave = () => { tooltip.hidden = true; };
  }
}

const context = () => ({
  ui: state.ui, query: dashboardQuery(state), save: saveSettings, testMeter, refresh: () => load(), redraw: renderMain,
  compare: (key) => { state.compare = key; load(); },
  addChange: (change) => addChange(state.server, change),
});

// A reload of the view on screen changes only what differs. Settings is a form that reloads after a save: it is
// drawn anew, so its fields show what the server stored.
let drawn = '';
function renderMain() {
  const main = $('main');
  const view = VIEWS[state.tab];
  const html = view.render(state.data, context());
  const key = JSON.stringify([state.server, state.tab]);
  if (key === drawn && state.tab !== 'Settings') update(main, html);
  else {
    const open = new Set([...main.querySelectorAll('details[open]')].map((d) => d.dataset.id));
    main.innerHTML = html;
    for (const d of main.querySelectorAll('details')) if (open.has(d.dataset.id)) d.open = true;
  }
  drawn = key;
  mountCharts(main);
  view.mount?.(main, state.data, context());
  startRunning();
}

function patchLive() {
  const view = VIEWS[state.tab];
  if (!view.live) return;
  for (const [id, html] of Object.entries(view.live(state.data))) {
    const node = $(id);
    if (!node) continue;
    const holder = document.createElement('div');
    holder.innerHTML = html;
    morph(node, holder.firstElementChild);
  }
}

function showError(error) {
  const message = String(error.message || error);
  setStatus(false, message, message);
  // Before the first data the page is empty, and a touch screen cannot show the tooltip of a cut-off status.
  const loading = $('main').querySelector('.loading');
  if (loading) loading.textContent = `Could not load: ${message}`;
}

function show(data) {
  data.engine = current()?.type;
  state.data = data;
  renderNav();
  renderModels();
  renderStatus();
  renderFilters();
  renderMain();
}

async function load() {
  const seq = ++state.seq;
  const query = dashboardQuery(state);
  try {
    const data = await getJSON('/api/dashboard?' + query);
    if (seq !== state.seq) return;
    if (state.tab !== 'Settings') cache.set(query, data);
    state.loadedAt = Date.now();
    show(data);
    prefetch();
  } catch (error) {
    if (seq === state.seq) showError(error);
  }
}

// After the first load of a range, fetch the other tabs one at a time so switching to them draws at once.
let prefetched = '';
async function prefetch() {
  const key = dashboardQuery({ ...state, tab: 'Overview' });
  if (key === prefetched) return;
  prefetched = key;
  for (const query of prefetchQueries(state, currentTabs())) {
    if (prefetched !== key) return; // the range or filters changed meanwhile
    if (cache.get(query)) continue;
    try {
      cache.set(query, await getJSON('/api/dashboard?' + query));
    } catch {
      return; // the visible tab reports errors; a background fetch stays quiet
    }
  }
}

// Draw a cached response at once (if there is one), then load fresh data.
function switchView() {
  const cached = state.tab === 'Settings' ? undefined : cache.get(dashboardQuery(state));
  if (cached) show(cached);
  else {
    $('main').innerHTML = '<p class="loading">Loading…</p>';
    drawn = '';
  }
  load();
}

async function loadLive() {
  const now = await getJSON(`/api/now?tab=${encodeURIComponent(state.tab)}&server=${encodeURIComponent(state.server)}&model=${encodeURIComponent(state.filters.model)}`);
  Object.assign(state.data, { status: now.status, latest: now.latest });
  if (state.data.estimate) state.data.estimate.latest = now.estimate_latest;
  renderStatus();
  patchLive();
}

let busy = false;
let pending = false;
async function onStreamEvent() {
  if (busy) { pending = true; return; }
  refreshServers();
  if (!state.data || state.tab === 'Settings') return;
  busy = true;
  try {
    if (!state.range.end && Date.now() - state.loadedAt >= reloadInterval(state.data)) await load();
    else await loadLive();
  } catch (error) {
    showError(error);
  } finally {
    busy = false;
    if (pending) { pending = false; onStreamEvent(); }
  }
}

function renderModels() {
  const shown = FILTER_TABS.includes(state.tab) ? state.data?.models?.available : [];
  update($('models'), serverView.modelSelectorHtml(shown, state.filters.model));
  const select = $('modelSelect');
  if (!select) return;
  select.value = state.filters.model; // a redraw keeps the element, so set what it shows
  select.onchange = () => {
    state.filters = { ...state.filters, model: select.value, epoch: '' }; // an engine start belongs to the model shown
    state.ui.requests.page = 0;
    renderNav();
    switchView();
  };
}

function renderServers() {
  update($('servers'), serverView.selectorHtml(state.servers, state.server));
  const select = $('serverSelect');
  if (select) select.onchange = () => {
    state.server = select.value;
    state.ui.tokenOffset = 0;
    state.data = null;
    update($('models'), '');
    state.filters = { ...DEFAULT_FILTERS }; // versions, starts and settings belong to one server
    state.compare = '';
    Object.assign(state.ui.changes, { page: 0, draft: null, note: '' }); // a draft belongs to one server
    state.ui.config = null;
    fixTab();
    writeHash();
    renderNav();
    streams?.restart();
    switchView();
  };
}

// The configured servers. Without a usable list the page shows the Radiance tabs, as before.
async function loadServers() {
  try {
    state.servers = (await getJSON('/api/servers')).servers;
  } catch {
    state.servers = [];
  }
  if (!state.servers.some((s) => s.id === state.server)) state.server = state.servers[0]?.id || ''; // the first one is the default
  fixTab();
  renderServers();
}

// Probes answer after the page loads, and a server can change what it serves. Look again at most every 30 s.
let serversAt = Date.now();
async function refreshServers() {
  if (Date.now() - serversAt < 30000) return;
  serversAt = Date.now();
  const before = currentTabs().join();
  const tab = state.tab;
  await loadServers();
  if (currentTabs().join() === before) return;
  writeHash();
  renderNav();
  if (state.tab !== tab) switchView();
}

async function init() {
  const oneLine = window.matchMedia('(min-width: 1240px)');
  oneLine.onchange = () => placeTabs(oneLine.matches);
  placeTabs(oneLine.matches);
  readHash();
  await loadServers();
  renderNav();
  $('tabs').onclick = (ev) => {
    const tab = ev.target.dataset?.tab;
    if (!tab || tab === state.tab) return;
    state.tab = tab;
    writeHash();
    renderNav();
    switchView();
  };
  mountRange($, state, range => {
    state.range = range;
    state.ui.tokenOffset = 0;
    state.ui.requests.page = 0;
    writeHash();
    renderNav();
    switchView();
  });
  $('filterToggle').onclick = () => { state.showFilters = !state.showFilters; renderNav(); if (state.data) renderFilters(); };
  let resizeTimer;
  let width = window.innerWidth;
  const resized = () => {
    // A phone changes only the height when its URL bar comes or goes; the strip must stay where the user left it.
    if (window.innerWidth !== width) {
      width = window.innerWidth;
      revealTab();
    }
    if (state.data) mountCharts($('main'));
  };
  window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(resized, 150); });
  load();
  streams = whileVisible(document, openStreams);
}

// The page's two event streams: new data, and the running requests of the selected server. A stream sends its
// current value on connect, so a tab that shows again catches up at once.
let streams = null;
function openStreams() {
  const updates = new EventSource('/api/stream');
  updates.onmessage = onStreamEvent;
  running = new LiveRequests(); // rows from before a pause or another server would play on as if current
  const live = new EventSource('/api/live-stream?server=' + encodeURIComponent(state.server));
  live.onmessage = (ev) => {
    const snapshot = JSON.parse(ev.data);
    if (!snapshot.models) return; // the server has no data yet
    running.update(snapshot, clock());
    startRunning();
  };
  return () => { updates.close(); live.close(); };
}

init();
