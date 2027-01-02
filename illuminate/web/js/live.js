// Running requests between engine snapshots. The engine takes a snapshot about 5 times a second, and the
// server sends each one with the engine time it was taken. The page plays them back one snapshot behind real
// time and interpolates between the two snapshots around each frame, so bars move smoothly. When the next
// snapshot is late, a bar goes on at its last speed for a moment instead of a stop.
//
// The time counters do not interpolate. Each request's arrival, admission and first token are fixed engine
// times, so a counter is the playback time minus one of them: it starts when the request appears and only
// counts up.

export const FADE_S = 1.5; // a finished request stays this long while it fades out
const ENTER_S = 0.3; // a new request fades in over this long
const HOLD_S = 1; // past the newest snapshot, the counters keep counting this long; other values hold
const KEEP = 6; // snapshots kept per request
const ENGINE_TICK_S = 0.2; // the engine's snapshot spacing while someone reads its history
const GUESS_S = 0.1; // a late snapshot: bars go on at their last speed this long, then hold
const QUEUED = new Set(['waiting', 'preempted']);

const finite = (v) => (Number.isFinite(v) ? v : null);
const lerp = (a, b, f) => (a == null || b == null ? b ?? a : a + (b - a) * f);

// The value `k` just past the newest snapshot, at the speed between the last two.
function guess(e, k, T) {
  const [before, last] = e.history.slice(-2);
  const from = finite((last || before).s[k]);
  if (!last || from == null || finite(before.s[k]) == null || last.s.state !== before.s.state) return from;
  const speed = Math.max(0, (from - before.s[k]) / (last.t - before.t));
  const value = from + speed * Math.min(T - last.t, GUESS_S);
  e.guessed[k] = { t: last.t, value };
  return value;
}

// A guess can be a little high. The value then waits for the engine's to catch up instead of a step back.
function caughtUp(e, k, a, b, value) {
  const g = e.guessed[k];
  return b && g?.t === a.t ? Math.max(value, Math.min(g.value, finite(b.s[k]) ?? value)) : value;
}

// Requests of different models can share an id, so entries are keyed by model and id.
const keyOf = (model, id) => `${model}\n${id}`;

export class LiveRequests {
  constructor() {
    this.byId = new Map(); // key -> entry
    this.gone = new Set(); // keys faded out but still listed by the engine as done
    this.lastT = new Map(); // model -> engine time of its newest snapshot
    this.offset = Infinity; // smallest (client clock - engine time) seen, in seconds
    this.delay = ENGINE_TICK_S; // playback lag: the time between two snapshots
    this.slots = {}; // model -> its slot count
    this.limits = {}; // model -> its context limit (max_model_len)
  }

  // Engine time that the page shows at client time `nowMs`.
  playback(nowMs) {
    return nowMs / 1000 - this.offset - this.delay;
  }

  // `payload.models` holds each model's newest snapshot. A model's snapshot counts once; a model that
  // is gone from the payload was unloaded, so its requests end.
  update(payload, nowMs) {
    if (finite(payload.interval)) this.delay = Math.max(payload.interval, ENGINE_TICK_S);
    this.limits = payload.limits || {};
    const models = payload.models || {};
    for (const [model, snapshot] of Object.entries(models)) this.updateModel(model, snapshot, nowMs);
    for (const model of this.lastT.keys()) {
      if (model in models) continue;
      this.lastT.delete(model);
      delete this.slots[model];
      for (const entry of this.byId.values()) if (entry.model === model && entry.endT == null) entry.endT = entry.history.at(-1).t;
    }
    const shown = this.playback(nowMs);
    for (const [key, entry] of this.byId) {
      if (entry.endT != null && shown - entry.endT > FADE_S) {
        this.byId.delete(key);
        if (entry.listed) this.gone.add(key);
      }
    }
  }

  updateModel(model, snapshot, nowMs) {
    const t = snapshot.t;
    if (!Number.isFinite(t) || t <= (this.lastT.get(model) ?? -Infinity)) return;
    this.lastT.set(model, t);
    this.offset = Math.min(this.offset, nowMs / 1000 - t);
    this.slots[model] = finite(snapshot.max_num_seqs);
    const listed = new Set();
    for (const r of snapshot.requests || []) {
      const key = keyOf(model, r.id);
      listed.add(key);
      // Ids repeat (an engine restart starts them again), so an ended id that runs again is a new request.
      if (this.gone.has(key)) {
        if (r.state === 'done') continue;
        this.gone.delete(key);
      }
      let entry = this.byId.get(key);
      if (!entry || (entry.endT != null && r.state !== 'done')) {
        // The arrival is fixed at first sight: later snapshots must not move the age counter.
        entry = { id: r.id, model, history: [], guessed: {}, arrival: t - (finite(r.age_s) ?? 0) };
        this.byId.set(key, entry);
      }
      if (entry.endT != null) continue;
      entry.history.push({ t, s: r });
      if (entry.history.length > KEEP) entry.history.shift();
      if (r.state === 'done') entry.endT = t;
      times(entry, r, t);
    }
    for (const [key, entry] of this.byId) {
      if (entry.model !== model) continue;
      entry.listed = listed.has(key);
      if (!entry.listed && entry.endT == null) entry.endT = t;
    }
    for (const key of this.gone) if (key.startsWith(model + '\n') && !listed.has(key)) this.gone.delete(key);
  }

  get active() {
    return this.byId.size > 0;
  }

  rows(nowMs) {
    const T = this.playback(nowMs);
    const rows = [];
    for (const [key, e] of this.byId) {
      const h = e.history;
      if (T < e.arrival) continue; // not reached yet in playback
      const ended = e.endT != null && T >= e.endT;
      if (ended && T - e.endT > FADE_S) continue;
      let i = h.length - 1;
      while (i > 0 && h[i].t > T) i--;
      // Before the first snapshot, the request holds at the first snapshot with nothing computed yet.
      const before = T < h[0].t;
      const a = ended ? h.at(-1) : before ? { t: e.arrival, s: start(h[0].s) } : h[i];
      const b = ended ? null : before ? h[0] : h[i + 1];
      const f = b ? (T - a.t) / (b.t - a.t) : 0;
      const value = (k) => (b || ended ? caughtUp(e, k, a, b, lerp(finite(a.s[k]), b ? finite(b.s[k]) : null, f)) : guess(e, k, T));
      const prompt = finite(a.s.prompt);
      const cached = finite(a.s.cached) ?? 0;
      const computed = value('computed');
      const max = finite(a.s.max);
      const output = Math.floor(Math.min(value('output') ?? 0, max > 0 ? max : Infinity));
      const phase = ended ? 'done' : phaseOf(a.s, prompt, computed);
      const prefill = phase === 'prefill';
      const queued = QUEUED.has(phase);
      const working = prefill || queued; // no output yet
      const newTokens = prompt != null ? Math.max(1, prompt - cached) : null;
      const newest = b || a;
      const progress = queued ? 0 : prefill ? Math.min(1, Math.max(0, (computed - cached) / newTokens))
        : max > 0 ? Math.min(1, output / max) : 1;
      const done = working ? Math.round(progress * newTokens) : newTokens;
      // One bar for the whole request: cached prompt, newly computed prompt, then output, on the scale of
      // the largest context the request can reach: prompt + output limit, or the model's context limit if lower.
      const limit = finite(this.limits[e.model]);
      const total = prompt != null && max > 0 ? Math.min(prompt + max, limit > 0 ? limit : Infinity) : null;
      const segments = total
        ? { cached: Math.min(cached, prompt) / total, fresh: done / total, out: working ? 0 : Math.min(output, max) / total }
        : { cached: 0, fresh: prefill ? progress : 0, out: working ? 0 : progress };
      const clock = ended ? e.endT : Math.min(T, h.at(-1).t + HOLD_S);
      rows.push({
        key, id: e.id, model: e.model, phase, queued, working, progress, segments, total, cached: Math.min(cached, prompt ?? cached), done,
        newTokens, output, max,
        ctx: value('ctx') != null ? Math.floor(value('ctx')) : null,
        tps: finite(newest.s.tps),
        ttft: e.firstToken != null ? e.firstToken - e.arrival : null,
        ...counters(e, clock),
        slot: Number.isInteger(newest.s.slot) ? newest.s.slot : null, // the engine's slot index, when it sends one
        enter: Math.min(1, (T - e.arrival) / ENTER_S), // fades in after its arrival
        fade: ended ? Math.min(1, (T - e.endT) / FADE_S) : 0,
      });
    }
    return rows;
  }
}

// The rows and slot counts of `model`; every model's without a choice.
export function onlyModel(rows, slots, model) {
  if (!model) return [rows, slots];
  return [rows.filter((r) => r.model === model), model in slots ? { [model]: slots[model] } : {}];
}

// The engine's state, or for an engine that sends none, prefill until the prompt is in.
function phaseOf(s, prompt, computed) {
  if (['waiting', 'preempted', 'prefill', 'decode'].includes(s.state)) return s.state;
  return prompt != null && computed != null && computed < prompt ? 'prefill' : 'decode';
}

// A request's values at its arrival: nothing computed and no output yet.
function start(s) {
  return { ...s, state: QUEUED.has(s.state) || s.state === 'decode' ? s.state : 'prefill',
    computed: Math.min(finite(s.computed) ?? 0, finite(s.cached) ?? 0), output: s.state === 'decode' ? s.output : 0 };
}

// Admission and first token, in engine time. After the first token the engine gives both exactly
// (ttft_s and prefill_s count from the arrival). Before it, admission is the first snapshot out of the queue.
function times(entry, r, t) {
  const ttft = finite(r.ttft_s);
  const prefill = finite(r.prefill_s);
  if (ttft != null && prefill != null && 0 <= prefill && prefill <= ttft) {
    entry.admitted = entry.arrival + ttft - prefill;
    entry.firstToken = entry.arrival + ttft;
    entry.waitKnown = true;
  } else if (entry.admitted == null && !QUEUED.has(r.state)) {
    // Seen first already out of the queue (the page opened mid-request): the split between wait and new
    // is unknown until the first token, so neither timer shows. A guess would jump back when corrected.
    entry.waitKnown = entry.history.length > 1;
    entry.admitted = entry.waitKnown ? t : entry.arrival;
  }
}

// Seconds in the queue (wait), in prefill (new) and in decode (out), and the total, at engine time `clock`.
function counters(e, clock) {
  const at = (from, to) => (from == null || clock < from ? 0 : Math.min(clock, to ?? clock) - from);
  return {
    waitKnown: e.waitKnown ?? true,
    age: Math.max(0, clock - e.arrival),
    wait: Math.max(0, Math.min(clock, e.admitted ?? clock) - e.arrival),
    prefillS: at(e.admitted, e.firstToken),
    decodeS: at(e.firstToken, null),
  };
}
