// The running-requests table: one line per slot, each with its bar and phase timers. live.js works out the rows.
import { fmt } from './format.js';

const TIMERS = ['wait', 'new', 'out'];
// The table cells of a line, in the order of the header (ui.js runningRequests).
const CELLS = ['slot', 'id', 'phase', 'tokens', 'tps', ...TIMERS.map((t) => 't-' + t), 'age'];
const SEGMENTS = ['cached', 'fresh', 'out'];
const MAX_SLOT_ROWS = 10; // more slots than this: requests list without free slot lines
const WAIT_SHOWN_S = 0.05; // a shorter wait is noise: the timer shows only from this long or while queued
const elements = new WeakMap(); // row element -> its parts

function build(doc, key) {
  const row = doc.createElement('tr');
  row.dataset.id = key;
  const parts = {};
  for (const name of CELLS) {
    parts[name] = doc.createElement('td');
    parts[name].className = name.startsWith('t-') ? `live-timer timer-${name.slice(2)}` : 'live-' + name;
    row.append(parts[name]);
  }
  parts.bar = doc.createElement('div');
  parts.bar.className = 'live-bar';
  parts.tokens.append(parts.bar);
  for (const seg of SEGMENTS) {
    parts[seg] = doc.createElement('div');
    parts[seg].className = 'live-seg seg-' + seg;
    parts.bar.append(parts[seg]);
  }
  parts.label = doc.createElement('span');
  parts.label.className = 'live-label';
  parts.bar.append(parts.label);
  elements.set(row, parts);
  return row;
}

// Fade the cells, not the row, so the table's row lines and stripes stay while a request fades.
function setOpacity(p, value) {
  for (const name of CELLS) p[name].style.opacity = value;
}

function barText(row) {
  const parts = [];
  if (row.total) parts.push(`${fmt(row.cached)} cached`);
  if (row.newTokens != null) parts.push(row.working ? `${fmt(row.done)} of ${fmt(row.newTokens)} new` : `${fmt(row.newTokens)} new`);
  if (!row.working) parts.push(row.max ? `${fmt(row.output)} of ${fmt(row.max)} out` : `${fmt(row.output)} out`);
  return parts.join(' · ');
}

const MAX_CLOCK_S = 99 * 60 + 59;

// A timer for its fixed-width column: seconds with tenths up to 59.9 s, then minutes:seconds up to 99:59.
export function clockText(v) {
  if (v < 59.95) return fmt(v, 1, true) + ' s';
  const whole = Math.min(MAX_CLOCK_S, Math.round(v));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`;
}

// Phase timers: each shows from the moment its phase starts, in the colour of its part of the bar.
function timerTexts(row) {
  return {
    wait: row.queued || row.wait >= WAIT_SHOWN_S ? clockText(row.wait) : '',
    new: row.queued || !row.waitKnown ? '' : clockText(row.prefillS),
    out: row.decodeS > 0 || row.phase === 'decode' ? clockText(row.decodeS) : '',
  };
}

const slotKey = (model, i) => `slot\n${model}\n${i}`;

// The card's lines in order, as {key, row, model, slot}. A model with a known slot count (all models together
// at most MAX_SLOT_ROWS) gets one line per slot: a running request sits in its slot line and a free slot shows
// as such. A request keeps its line: the engine's slot index when it sends one, else the line it had before
// (`placed`, key -> line). Queued requests, and the requests of other models, follow as lines of their own.
export function arrange(rows, slots, placed = new Map()) {
  const models = Object.keys(slots);
  const total = models.reduce((sum, m) => sum + (slots[m] > 0 ? slots[m] : 0), 0);
  const table = total > 0 && total <= MAX_SLOT_ROWS;
  const lines = [];
  for (const model of models) {
    const mine = rows.filter((r) => r.model === model);
    const n = table && slots[model] > 0 ? slots[model] : 0;
    const line = new Array(n).fill(null);
    const wanted = (r) => {
      const i = r.slot != null && r.slot >= 0 && r.slot < n ? r.slot : placed.get(r.key);
      return i != null && i < n ? i : null;
    };
    const working = mine.filter((r) => !r.queued && r.phase !== 'done');
    const finished = mine.filter((r) => r.phase === 'done');
    const free = (skip) => line.findIndex((r, i) => !r && !skip.has(i));
    const later = [];
    for (const r of working) {
      const i = wanted(r);
      if (i != null && !line[i]) line[i] = r;
      else later.push(r);
    }
    // A new request takes a free line, and the line of a finished request that still fades only when no other
    // line is free. A finished request stays in its line, or goes when the line is taken: it never jumps.
    const fading = new Set(finished.map(wanted).filter((i) => i != null));
    const spill = [];
    for (const r of later) {
      const i = free(fading) >= 0 ? free(fading) : free(new Set());
      if (i >= 0) line[i] = r;
      else spill.push(r);
    }
    for (const r of finished) {
      const i = placed.has(r.key) || r.slot != null ? wanted(r) : free(new Set());
      if (i != null && i >= 0 && !line[i]) line[i] = r;
      else if (!n) spill.push(r);
    }
    line.forEach((r, i) => lines.push({ key: slotKey(model, i), row: r, model, slot: i }));
    for (const r of [...spill, ...mine.filter((x) => x.queued)]) lines.push({ key: r.key, row: r, model, slot: null });
  }
  for (const r of rows) if (!(r.model in slots)) lines.push({ key: r.key, row: r, model: r.model, slot: null });
  return lines;
}

// The slot cell: the slot number, and with several models the model before it. Queued lines have no slot.
function slotText(model, slot, several) {
  const n = slot == null ? '' : String(slot + 1);
  return several ? `${model} ${n}`.trim() : n;
}

function showFree(el, p, model, slot, several) {
  delete el.dataset.request; // the next request fills an empty line, which is no handover
  el.className = 'live-row phase-free';
  setOpacity(p, '1');
  p.slot.textContent = slotText(model, slot, several);
  p.id.textContent = '';
  p.phase.textContent = 'free';
  for (const seg of SEGMENTS) p[seg].style.width = '0%';
  p.label.textContent = '';
  p.bar.title = '';
  p.tps.textContent = '';
  for (const name of TIMERS) {
    p['t-' + name].textContent = '';
    p['t-' + name].title = '';
  }
  p.age.textContent = '';
  p.age.title = '';
}

// Flash the bar when a line goes from one request to another: without it, the swap reads as one request whose
// bar changed. A new element each time restarts the CSS animation.
function markReset(el, p, key) {
  if (el.dataset.request === key) return;
  if (el.dataset.request) {
    p.flash?.remove();
    p.flash = el.ownerDocument.createElement('div');
    p.flash.className = 'live-flash';
    p.bar.append(p.flash);
  }
  el.dataset.request = key;
}

const placements = new WeakMap(); // container -> Map(request key -> its line), so a request keeps its line
const waitOpen = new WeakMap(); // container -> true while the waiting list is expanded
const lastPatch = new WeakMap(); // container -> the arguments of its last patchRows, to redraw on a click

const WAITING_KEY = 'waiting';

// The line under the slots that sums up the queue. It is always there while the slot lines are, so the card keeps its height.
function buildWaiting(doc, container) {
  const row = doc.createElement('tr');
  row.dataset.id = WAITING_KEY;
  row.className = 'live-waiting';
  row.tabIndex = 0;
  row.role = 'button';
  const cell = doc.createElement('td');
  // The text spans the columns that always show. The timer columns get their own empty cells, which hide with them.
  cell.colSpan = CELLS.length - TIMERS.length - 1;
  row.append(cell);
  for (const name of [...TIMERS.map(() => 'live-timer'), 'live-age']) {
    const filler = doc.createElement('td');
    filler.className = name;
    row.append(filler);
  }
  const toggle = () => {
    waitOpen.set(container, !waitOpen.get(container));
    const last = lastPatch.get(container);
    if (last) patchRows(...last);
  };
  row.onclick = toggle;
  row.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); } };
  return row;
}

function showWaiting(el, queued, open) {
  const longest = queued.reduce((max, r) => Math.max(max, r.wait), 0);
  el.dataset.open = open ? '1' : '';
  el.ariaExpanded = String(open);
  el.children[0].textContent = `${open ? '▾' : '▸'} Waiting – ${queued.length}${queued.length ? ` · longest ${clockText(longest)}` : ''}`;
}

// Update the running-requests table in place. `container` is its tbody and `table` the table. With few slots,
// the table has one line per slot that requests enter and leave; each line keeps its element, so the page does
// not move. Below them, one line sums up the waiting requests and expands to list them. `slots` maps each model
// to its slot count. With more than one model, the slot cell names the model.
export function patchRows({ container, empty, table }, rows, slots = {}) {
  lastPatch.set(container, [{ container, empty, table }, rows, slots]);
  const doc = container.ownerDocument;
  const models = Object.keys(slots);
  const several = models.length > 1;
  if (table) table.dataset.several = several ? '1' : ''; // a wider slot column for the model name
  const arranged = arrange(rows, slots, placements.get(container));
  placements.set(container, new Map(arranged.filter((l) => l.row && l.slot != null).map((l) => [l.row.key, l.slot])));
  const withSlots = arranged.some((l) => l.slot != null);
  const isQueued = (l) => withSlots && l.slot == null && l.row?.queued;
  const queued = arranged.filter(isQueued);
  const open = !!waitOpen.get(container);
  const lines = [...arranged.filter((l) => !isQueued(l)), ...(withSlots ? [{ key: WAITING_KEY, waiting: true }] : []),
    ...(open ? queued : [])];
  const existing = new Map([...container.children].map((el) => [el.dataset.id, el]));
  lines.forEach(({ key, row, model, slot, waiting }, index) => {
    let el = existing.get(key);
    if (el) existing.delete(key);
    else el = waiting ? buildWaiting(doc, container) : build(doc, key);
    // Only a line out of place moves, so the others keep their hover and animations.
    if (container.children[index] !== el) container.insertBefore(el, container.children[index] ?? null);
    if (waiting) {
      showWaiting(el, queued.map((l) => l.row).filter((r) => !r.fade), open);  // a fading request has left the queue
      return;
    }
    const p = elements.get(el);
    if (!row) {
      showFree(el, p, model, slot, several);
      return;
    }
    markReset(el, p, row.key);
    p.slot.textContent = slotText(row.model, slot, several);
    p.id.textContent = `#${row.id}`;
    el.className = 'live-row phase-' + row.phase;
    setOpacity(p, String(Number(((1 - row.fade) * row.enter).toFixed(3))));
    p.phase.textContent = row.phase;
    for (const seg of SEGMENTS) p[seg].style.width = Number((row.segments[seg] * 100).toFixed(2)) + '%';
    p.label.textContent = barText(row);
    p.bar.title = row.total ? `${fmt(row.ctx)} of up to ${fmt(row.total)} context tokens` : '';
    p.tps.textContent = row.phase === 'decode' || row.phase === 'done' ? fmt(row.tps, 0) : '';
    const texts = timerTexts(row);
    const tip = row.ttft == null ? '' : `TTFT ${fmt(row.ttft, 2, true)} s = wait ${fmt(row.wait, 2, true)} s + prefill ${fmt(row.prefillS, 2, true)} s`;
    for (const name of TIMERS) {
      p['t-' + name].textContent = texts[name];
      p['t-' + name].title = tip;
    }
    p.age.textContent = clockText(row.age);
    p.age.title = 'Time since the request arrived, queue included';
  });
  for (const el of existing.values()) el.remove();
  empty.hidden = lines.length > 0;
  if (table) table.hidden = !lines.length;
}
