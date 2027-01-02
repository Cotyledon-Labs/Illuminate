import { test } from 'node:test';
import assert from 'node:assert/strict';

import { FADE_S, LiveRequests, onlyModel } from '../../illuminate/web/js/live.js';
import { arrange, clockText, patchRows } from '../../illuminate/web/js/livetable.js';

test('timer text fits its column: seconds with tenths, then minutes:seconds up to 99:59', () => {
  assert.equal(clockText(0), '0.0 s');
  assert.equal(clockText(59.94), '59.9 s');
  assert.equal(clockText(59.95), '1:00'); // would round to "60.0"
  assert.equal(clockText(80.4), '1:20');
  assert.equal(clockText(5999), '99:59');
  assert.equal(clockText(20000), '99:59');
});

// Snapshot shapes match what the engine reported for a real request (2.8.0).
const decoding = { id: 14470, state: 'decode', prompt: 55109, cached: 54144, computed: 55346, ctx: 55347, output: 238, max: 32768, tps: 187.3, ttft_s: 0.2686, prefill_s: 0.2, age_s: 1.5 };
const prefilling = { id: 15, state: 'prefill', prompt: 11000, cached: 1000, computed: 3000, ctx: 3000, output: 0, max: 32768, tps: 0, age_s: 0.4 };

// `t` is engine time and equals client time here, so playback runs `delay` = one poll
// interval = 0.4 s behind.
const snap = (t, requests, extra = {}) => ({ interval: 0.4, models: { m: { t, requests, ...extra } } });
const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-6, `${a} != ${b}`);

test('prefill progress interpolates between snapshots, 0.4 s behind', () => {
  const live = new LiveRequests();
  live.update(snap(0, [prefilling]), 0);
  live.update(snap(0.1, [{ ...prefilling, computed: 5000, age_s: 0.5 }]), 100);
  assert.deepEqual(live.rows(-50), []);  // playback has not reached the arrival
  // The row shows from the arrival (0.4 s before the first snapshot), with nothing computed yet.
  near(live.rows(0)[0].progress, 0);
  near(live.rows(0)[0].age, 0);
  const row = live.rows(400)[0];
  assert.equal(row.phase, 'prefill');
  assert.equal(row.newTokens, 10000);
  near(row.progress, 0.2);
  near(live.rows(450)[0].progress, 0.3);  // halfway from 3,000 to 5,000 computed
  near(live.rows(500)[0].progress, 0.4);  // at the newest snapshot
  near(live.rows(550)[0].progress, 0.5);  // the next one is late: on at the last speed
  near(live.rows(900)[0].progress, 0.6);  // for 0.1 s, then it holds
  near(live.rows(400)[0].age, 0.4);
  near(live.rows(9000)[0].age, 0.4 + 0.1 + 1);  // the counters run one second past the newest snapshot, then hold
});

test('playback is one snapshot behind, never less than the engine\'s own spacing', () => {
  const live = new LiveRequests();
  for (const [interval, delay] of [[0.05, 0.2], [0.2, 0.2], [0.5, 0.5]]) {
    live.update({ interval, models: {} }, 0);
    assert.equal(live.delay, delay);
  }
});

test('a guess that was too high waits for the engine instead of a step back', () => {
  const live = new LiveRequests();
  const at = (t, output, more = {}) => live.update(snap(t, [{ ...decoding, output, ...more }]), t * 1000);
  at(0, 100);
  at(0.2, 140);
  assert.equal(live.rows(700)[0].output, 160);  // 0.1 s past the newest snapshot at 200 tokens/s
  at(0.4, 164);  // slower than that
  assert.deepEqual([705, 750, 790, 800].map((ms) => live.rows(ms)[0].output), [160, 160, 162, 164]);
  at(0.6, 150);  // the engine reports less (it started the request again): follow it
  assert.equal(live.rows(1000)[0].output, 150);
  assert.equal(live.rows(1100)[0].output, 150);  // a falling value is not guessed further
  at(0.8, 0, { state: 'preempted' });
  assert.equal(live.rows(1300)[0].output, 0);  // nor is one across a change of state
});

test('the bar scale is the smaller of prompt + output limit and the model context limit', () => {
  const live = new LiveRequests();
  live.update({ interval: 0.4, limits: { m: 60000, other: 'x' }, models: { m: { t: 0, requests: [decoding] } } }, 0);
  let row = live.rows(400)[0];
  assert.equal(row.total, 60000);  // 55,109 + 32,768 would be 87,877
  near(row.segments.cached, 54144 / 60000);
  live.update({ interval: 0.4, limits: { m: 180000 }, models: { m: { t: 0.1, requests: [decoding] } } }, 100);
  assert.equal(live.rows(500)[0].total, 87877);  // the limit is above the sum: the sum stays
  live.update({ interval: 0.4, models: { m: { t: 0.2, requests: [decoding] } } }, 200);
  assert.equal(live.rows(600)[0].total, 87877);  // no limit known
});

test('the age counts from the arrival and ignores jitter in later snapshots', () => {
  const live = new LiveRequests();
  // Each snapshot's age carries its own rounding and timing: 1.0, then 1.25 (late), then 1.38 (early).
  live.update(snap(0, [{ ...decoding, age_s: 1.0 }]), 0);
  live.update(snap(0.2, [{ ...decoding, age_s: 1.25 }]), 200);
  live.update(snap(0.4, [{ ...decoding, age_s: 1.38 }]), 400);
  const ages = [400, 450, 500, 550, 600, 650, 700, 750, 800].map((ms) => live.rows(ms)[0].age);
  ages.forEach((age, i) => near(age, 1 + i * 0.05));  // a straight line from the first arrival
});

test('wait, new and out count the time in each phase', () => {
  const live = new LiveRequests();
  const r = { id: 'q', prompt: 2000, cached: 1000, max: 100 };
  live.update(snap(0, [{ ...r, state: 'waiting', computed: 0, output: 0, age_s: 0.1 }]), 0);
  live.update(snap(0.2, [{ ...r, state: 'prefill', computed: 1500, output: 0, age_s: 0.3 }]), 200);
  // Before the first token the admission is the first snapshot out of the queue.
  let row = live.rows(450)[0];
  assert.equal(row.phase, 'waiting');
  near(row.wait, 0.15);
  assert.deepEqual([row.prefillS, row.decodeS, row.progress, row.segments.fresh], [0, 0, 0, 0]);
  near(live.byId.get('m\nq').admitted, 0.2);
  // The first token gives both times exactly: admitted 0.2 s and first token 0.45 s after the arrival.
  live.update(snap(0.4, [{ ...r, state: 'decode', computed: 2003, output: 3, age_s: 0.5, ttft_s: 0.45, prefill_s: 0.25 }]), 400);
  row = live.rows(700)[0];
  assert.equal(row.phase, 'prefill');
  near(row.wait, 0.2);
  near(row.prefillS, 0.2);
  assert.equal(row.decodeS, 0);
  row = live.rows(900)[0];
  assert.equal(row.phase, 'decode');
  near(row.wait, 0.2);
  near(row.prefillS, 0.25);
  near(row.decodeS, 0.15);
  near(row.age, 0.6);
  near(row.ttft, 0.45);
});

test('a request first seen out of the queue hides wait and new until the first token gives them', () => {
  const live = new LiveRequests();
  // Opened mid-prefill: 10 s old, of which 9 s were queued, but nothing says so yet.
  live.update(snap(0, [{ ...prefilling, age_s: 10 }]), 0);
  let row = live.rows(400)[0];
  assert.deepEqual([row.wait, row.waitKnown, row.ttft], [0, false, null]);
  const container = new Node('div');
  patchRows({ container, empty: new Node('p') }, [row]);
  assert.equal(timers(container.children[0]), '||');  // no wait or new timer: both are unknown
  live.update(snap(0.2, [{ ...prefilling, state: 'decode', output: 1, age_s: 10.2, ttft_s: 10.1, prefill_s: 1.1 }]), 200);
  row = live.rows(700)[0];
  assert.equal(row.waitKnown, true);
  near(row.wait, 9);
  near(row.prefillS, 1.1);
  patchRows({ container, empty: new Node('p') }, [row]);
  assert.equal(timers(container.children[0]), '9.0 s|1.1 s|0.2 s');
});

test('finished requests freeze, fade, then leave', () => {
  const live = new LiveRequests();
  live.update(snap(0, [decoding, prefilling]), 0);
  live.update(snap(1, [{ ...decoding, state: 'done', output: 484, age_s: 2.5 }]), 1000);  // 15 vanished, 14470 done
  live.update(snap(1.2, [{ ...decoding, state: 'done', output: 484, age_s: 9 }]), 1200);  // later copies change nothing
  const rows = live.rows(1000 + 400 + FADE_S * 500);
  assert.deepEqual(rows.map((r) => [r.id, r.phase]), [[14470, 'done'], [15, 'done']]);
  assert.equal(rows[0].output, 484);
  near(rows[0].fade, 0.5);
  near(rows[0].age, 2.5);  // the counter stops at the end
  near(rows[1].age, 1.4);
  assert.ok(live.active);
  live.update(snap(3, [{ ...decoding, state: 'done', output: 484 }]), 3000);
  assert.deepEqual(live.rows(3000), []);
  assert.equal(live.active, false);
  live.update(snap(3.1, [{ ...decoding, state: 'done' }]), 3100);  // still listed: stays gone
  assert.equal(live.active, false);
  live.update(snap(3.2, []), 3200);
  assert.equal(live.gone.size, 0);
});

test('each model keeps its own requests, slots and snapshot times', () => {
  const live = new LiveRequests();
  const both = (tA, tB, extraB = []) => ({ interval: 0.4, models: {
    a: { t: tA, max_num_seqs: 2, requests: [{ ...prefilling, id: 1, age_s: 0.4 }] },
    b: { t: tB, max_num_seqs: 3, requests: [{ ...decoding, id: 1 }, ...extraB] } } });
  live.update(both(0, 0), 0);
  // b sends the same snapshot again: it counts once, so its history does not get two copies at one time.
  live.update(both(0.2, 0, [{ ...prefilling, id: 2 }]), 200);
  assert.equal(live.byId.get('b\n1').history.length, 1);
  assert.equal(live.byId.has('b\n2'), false);
  const rows = live.rows(500);
  assert.deepEqual(rows.map((r) => [r.model, r.id]), [['a', 1], ['b', 1]]);
  const container = new Node('tbody');
  const table = new Node('table');
  patchRows({ container, empty: new Node('p'), table }, rows, live.slots);
  assert.deepEqual(container.children.slice(0, -1).map((el) => text(el.children[0]) + ' ' + text(el.children[1])),
    ['a 1 #1', 'a 2 ', 'b 1 #1', 'b 2 ', 'b 3 ']);  // 2 + 3 slots, the model in the slot cell
  assert.equal(text(container.children.at(-1)), '▸ Waiting – 0');  // one waiting line for all models
  assert.equal(table.dataset.several, '1');
  // b was unloaded: its request ends at its last snapshot and fades out.
  live.update({ interval: 0.4, models: { a: { t: 0.4, max_num_seqs: 2, requests: [{ ...prefilling, id: 1, age_s: 0.8 }] } } }, 400);
  assert.equal(live.byId.get('b\n1').endT, 0);
  assert.deepEqual(Object.keys(live.slots), ['a']);
});

test('a reused id is a new request, even while the old one fades', () => {
  const live = new LiveRequests();
  live.update(snap(0, [{ ...decoding, age_s: 5 }]), 0);
  live.update(snap(0.2, [{ ...decoding, state: 'done', age_s: 5.2 }]), 200);
  // The engine restarted and gave the id to a new request that arrived 0.1 s ago.
  live.update(snap(0.6, [{ ...prefilling, id: decoding.id, age_s: 0.1 }]), 600);
  let rows = live.rows(1000);
  assert.deepEqual(rows.map((r) => [r.id, r.phase]), [[decoding.id, 'prefill']]);
  near(rows[0].age, 0.1);
  // After the fade, a listed id is skipped only while the engine still calls it done.
  live.update(snap(5, [{ ...prefilling, id: decoding.id, state: 'done' }]), 5000);
  live.update(snap(7, [{ ...prefilling, id: decoding.id, state: 'done' }]), 7000);
  assert.deepEqual(live.rows(7400), []);
  live.update(snap(7.2, [{ ...prefilling, id: decoding.id, age_s: 0.2 }]), 7200);
  rows = live.rows(7600);
  assert.deepEqual(rows.map((r) => r.phase), ['prefill']);
  near(rows[0].age, 0.2);
});

test('snapshots without a server time are ignored, and a missing limit fills the bar', () => {
  const live = new LiveRequests();
  live.update(snap(0, [{ ...decoding, id: 'x', prompt: undefined, cached: undefined, max: undefined, state: undefined }]), 0);
  live.update({ models: { m: { requests: [] } } }, 500);
  const row = live.rows(400)[0];
  assert.equal(row.phase, 'decode');  // no engine state: derived from the token counts
  assert.equal(row.progress, 1);
  assert.equal(new LiveRequests().rows(0).length, 0);
});

class Node {
  constructor(tag) { Object.assign(this, { tag, children: [], dataset: {}, style: {}, className: '', textContent: '', hidden: false, parent: null }); }
  get ownerDocument() { return doc; }
  append(...nodes) { for (const n of nodes) this.insertBefore(n, null); }
  insertBefore(n, ref) { // like the DOM: a node already in a parent moves
    if (n.parent) n.remove();
    n.parent = this;
    this.children.splice(ref ? this.children.indexOf(ref) : this.children.length, 0, n);
    this.moves = (this.moves ?? 0) + 1;
  }
  remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; }
}
const doc = { createElement: (tag) => new Node(tag) };
const text = (node) => (node.children.length ? node.children.map(text).filter(Boolean).join('|') : node.textContent);
const timers = (line) => line.children.slice(5, 8).map((n) => n.textContent).join('|'); // wait, prefill, decode
const segments = (line) => line.children[3].children[0].children.slice(0, 3).map((n) => n.style.width);

test('patchRows shows one line per slot, with free slots, and updates each line in place', () => {
  const container = new Node('tbody');
  const empty = new Node('p');
  const table = new Node('table');
  const parts = { container, empty, table };
  const live = new LiveRequests();
  live.update(snap(0, [decoding, prefilling], { max_num_seqs: 6 }), 0);
  patchRows(parts, live.rows(400), live.slots);
  assert.equal(container.children.length, 7);  // 2 requests, 4 free slots and the waiting line
  assert.deepEqual([table.dataset.several, table.hidden, empty.hidden], ['', false, true]);
  const free = container.children[2];
  assert.equal(text(free), '3|free');
  assert.deepEqual([free.className, free.children.map((n) => n.style.opacity)], ['live-row phase-free', Array(9).fill('1')]);
  const [first, second] = container.children;
  assert.equal(first.className, 'live-row phase-decode');
  assert.equal(text(first), '1|#14470|decode|54,144 cached · 965 new · 238 of 32,768 out|187|0.1 s|0.2 s|1.2 s|1.5 s');
  assert.equal(first.children[5].title, 'TTFT 0.27 s = wait 0.07 s + prefill 0.20 s');
  // First seen in prefill: wait and prefill stay hidden until the first token splits them. No decode timer yet.
  assert.equal(text(second), '2|#15|prefill|1,000 cached · 2,000 of 10,000 new|0.4 s');
  assert.equal(second.children[5].title, '');
  // Bar segments on the scale of prompt + output limit (11,000 + 32,768).
  assert.deepEqual(segments(second), ['2.28%', '4.57%', '0%']);
  assert.equal(first.children[3].children[0].title, '55,347 of up to 87,877 context tokens');
  live.update(snap(0.1, [{ ...decoding, output: 300 }], { max_num_seqs: 6 }), 100);
  patchRows(parts, live.rows(520), live.slots);
  assert.equal(container.children[0], first);  // same element, new numbers
  assert.match(text(first), /312 of 32,768 out/);
  assert.equal(container.moves, 7);  // the seven lines went in once and never moved
  patchRows(parts, live.rows(520), { m: 12 });  // too many slots for a line each: requests only, without a slot
  assert.deepEqual(container.children.map((el) => el.children[0].textContent), ['', '']);
  live.update(snap(5, []), 5000);
  patchRows(parts, live.rows(7000), {});  // faded out: no table, the empty note instead
  assert.deepEqual([container.children.length, empty.hidden, table.hidden], [0, false, true]);
  live.update(snap(7, [{ id: 'm', state: 'decode', output: 5 }]), 7000);  // no prompt or limit: the output share fills the bar
  patchRows(parts, live.rows(7400), { m: 2 });
  const m = container.children[0];
  assert.equal(text(m), '1|#m|decode|5 out|—|0.0 s|0.0 s');
  assert.deepEqual(segments(m), ['0%', '0%', '100%']);
});

test('requests keep their slot line, enter it and give it up', () => {
  const r = (key, extra = {}) => ({ key, model: 'm', phase: 'decode', queued: false, slot: null, ...extra });
  const keys = (lines) => lines.map((l) => (l.row ? l.row.key : `free ${l.slot}`));
  // The engine's slot index wins; without one, a request keeps the line it had, else takes the first free one.
  assert.deepEqual(keys(arrange([r('a', { slot: 2 }), r('b'), r('c')], { m: 3 }, new Map([['c', 0]]))), ['c', 'b', 'a']);
  // A new request takes the line of a finished one that still fades; with no line left, the finished one goes.
  const fading = r('old', { phase: 'done' });
  assert.deepEqual(keys(arrange([fading, r('new')], { m: 1 }, new Map([['old', 0]]))), ['new']);
  assert.deepEqual(keys(arrange([fading], { m: 2 })), ['old', 'free 1']);
  assert.deepEqual(keys(arrange([fading, r('new')], { m: 2 }, new Map([['old', 0]]))), ['old', 'new']); // a free line first
  assert.deepEqual(keys(arrange([fading], { m: 20 })), ['old']); // no slot lines: listed while it fades
  // More working requests than lines (the slot count changed): the extra one lists below.
  assert.deepEqual(keys(arrange([r('a'), r('b')], { m: 1 })), ['a', 'b']);
  // Queued requests follow their model's lines; a request of an unloaded model lists at the end.
  assert.deepEqual(keys(arrange([r('q', { queued: true, phase: 'waiting' }), r('x', { model: 'gone' })], { m: 1 })),
    ['free 0', 'q', 'x']);
  // A slot index outside the slot count is ignored.
  assert.deepEqual(keys(arrange([r('a', { slot: 9 })], { m: 2 })), ['a', 'free 1']);
});

test('a new request fades in', () => {
  const live = new LiveRequests();
  live.update(snap(0, [{ ...prefilling, age_s: 0 }]), 0);
  near(live.rows(400 + 150)[0].enter, 0.5);
  near(live.rows(400 + 600)[0].enter, 1);
  const container = new Node('div');
  patchRows({ container, empty: new Node('p') }, live.rows(400 + 150), { m: 1 });
  // The cells fade, not the row, so the row's line and stripe stay.
  assert.deepEqual([container.children[0].style.opacity, container.children[0].children[3].style.opacity], [undefined, '0.5']);
});

test('queued requests sum up in one waiting line that expands to list them', () => {
  const container = new Node('tbody');
  const live = new LiveRequests();
  const queued = (id, age_s) => ({ id, state: 'waiting', prompt: 4000, cached: 0, computed: 0, output: 0, max: 100, age_s });
  live.update(snap(0, [queued('w', 0.2), queued('v', 0.5), decoding], { max_num_seqs: 1 }), 0);
  patchRows({ container, empty: new Node('p') }, live.rows(400), live.slots);
  const [, summary] = container.children;  // below the one slot line
  assert.equal(container.children.length, 2);  // the queue is folded: the card keeps its height
  assert.equal(text(summary), '▸ Waiting – 2 · longest 0.5 s');
  // Narrow screens hide the timer columns, so the summary must not span them: a wider span makes the browser
  // add empty columns that take the token bar's width.
  assert.equal(summary.children[0].colSpan, 5);
  assert.deepEqual(summary.children.slice(1).map((c) => c.className), ['live-timer', 'live-timer', 'live-timer', 'live-age']);
  summary.onclick();  // expand: the waiting requests list below it, with their wait and an empty bar
  assert.deepEqual([container.children.length, summary.dataset.open, summary.ariaExpanded], [4, '1', 'true']);
  assert.equal(text(summary), '▾ Waiting – 2 · longest 0.5 s');
  const w = container.children[2];
  assert.equal(w.className, 'live-row phase-waiting');
  assert.equal(text(w), '#w|waiting|0 cached · 0 of 4,000 new|0.2 s|0.2 s');
  assert.deepEqual(segments(w), ['0%', '0%', '0%']);
  summary.onkeydown({ key: 'Enter', preventDefault() {} });  // the keyboard folds it again
  assert.equal(container.children.length, 2);
  live.update(snap(2, [decoding], { max_num_seqs: 1 }), 2000);
  patchRows({ container, empty: new Node('p') }, live.rows(4000), live.slots);
  assert.equal(text(container.children[1]), '▸ Waiting – 0');  // the line stays when the queue is empty
});

test('times keep a fixed number of decimals, so the text does not change width', () => {
  const container = new Node('div');
  const live = new LiveRequests();
  live.update(snap(0, [{ ...decoding, ttft_s: 0.3, prefill_s: 0.3, age_s: 3 }]), 0);
  patchRows({ container, empty: new Node('p') }, live.rows(400), {});
  assert.match(text(container.children[0]), /\|0\.3 s\|2\.7 s\|3\.0 s$/);
  assert.equal(container.children[0].children[6].title, 'TTFT 0.30 s = wait 0.00 s + prefill 0.30 s');
});

test('a slot line flashes when another request takes it over, and only then', () => {
  const live = new LiveRequests();
  const container = new Node('tbody');
  const parts = { container, empty: new Node('p') };
  const flashes = () => container.children[0].children[3].children[0].children.filter((n) => n.className === 'live-flash');
  const at = (t, requests) => {
    live.update(snap(t, requests, { max_num_seqs: 1 }), t * 1000);
    patchRows(parts, live.rows(t * 1000 + 400), live.slots);
  };
  at(0, [{ ...decoding, slot: 0 }]);
  at(0.2, [{ ...decoding, slot: 0 }]);
  assert.equal(flashes().length, 0);  // the line's first request
  at(0.4, [{ ...prefilling, slot: 0 }]);
  assert.equal(flashes().length, 1);
  const [first] = flashes();
  at(0.6, [{ ...prefilling, slot: 0 }]);
  assert.equal(flashes()[0], first);  // same request: the flash does not restart
  at(5, []);
  at(8, []);
  assert.equal(container.children[0].className, 'live-row phase-free');
  at(9, [{ ...decoding, id: 99, slot: 0 }]);
  assert.equal(flashes()[0], first);  // filling a free line is no handover: no new flash
  at(9.2, [{ ...decoding, id: 100, slot: 0 }]);
  assert.notEqual(flashes()[0], first);  // the next handover: a new element restarts the animation
});

test('the running-requests card shows the chosen model only', () => {
  const rows = [{ key: 'a', model: 'a' }, { key: 'b', model: 'b' }];
  const slots = { a: 2, b: 4 };
  assert.deepEqual(onlyModel(rows, slots, ''), [rows, slots]);
  assert.deepEqual(onlyModel(rows, slots, 'b'), [[rows[1]], { b: 4 }]);
  assert.deepEqual(onlyModel(rows, slots, 'gone'), [[], {}]);
});
