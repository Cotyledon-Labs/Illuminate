"""Polling of the servers other than Radiance.

A collector calls `adapter.poll()` every `interval_s` seconds and stores what it sees the way Radiance's collector
does, in the server's own file (`<id>.db`): one reading per poll goes into the engine tier tables (`tiers.write`)
under Radiance's column names, finished requests go into `requests`, and changes of the server's settings go
into `settings_log`. The query layer and the dashboard then work for every server alike.

A server reports totals more often than rates, so rates come from the change of the counters between two
polls. A server that lists no finished requests still shows them: the collector sees a slot go from busy to
idle (see `Slots`). Illuminate has a gap while it is down, as it does for Radiance.
"""
from __future__ import annotations

import logging
import math
import sqlite3
import threading
import time

from . import db, settings_log, state, tiers
from .stats import is_number

log = logging.getLogger(__name__)

STORE_S = 5  # run metadata, settings and retention are written this often (readings: tiers.WRITE_S)
STALE_S = 10  # without a good poll for this long, the running requests are cleared
BACKOFF_MAX_S = 30
PROBE_RETRY_S = 10
PROBE_REFRESH_S = 300
ACTIVE = ('prefill', 'decode', 'busy', 'preempted')
GPU_FIELDS = (('power', 'power'), ('temp', 'temp'), ('busy', 'util'))  # reading prefix, card key


def _rate(now: dict, before: dict, amount: str, over: str):
    """(amount now - before) / (over now - before), or None when a counter is missing, stands still or restarted."""
    a, b = now.get(amount), before.get(amount)
    s, r = now.get(over), before.get(over)
    if not all(is_number(v) for v in (a, b, s, r)) or a < b or s < r:
        return None
    return (a - b) / (s - r) if s > r else None


def _moved(now: dict, before: dict, key: str):
    """Did the counter `key` advance? None when it is not known."""
    a, b = now.get(key), before.get(key)
    if not is_number(a) or not is_number(b) or a < b:
        return None
    return a > b


def make_reading(snap: dict, before: dict | None) -> dict:
    """One tier-table reading from a snapshot. `before` is the snapshot of the previous poll, or None.

    Column names are Radiance's, so the charts and statistics need no change. A rate is left out when its counters
    did not move: Radiance leaves out `prefillRate` the same way, and a missing value is not a zero."""
    reading: dict = {}
    counters, prior = snap.get('counters') or {}, ((before or {}).get('counters') or {})
    if before is not None and counters and prior:
        decode = _rate(counters, prior, 'output_tokens', 'decode_seconds')
        if decode is not None:
            reading['decode'] = decode
        elif _moved(counters, prior, 'output_tokens') is False:
            reading['decode'] = 0.0
        prefill = _rate(counters, prior, 'prompt_tokens', 'prompt_seconds')
        if prefill is not None:
            reading['prefillRate'] = prefill
        accept = _rate(counters, prior, 'drafts_accepted', 'drafts_offered')
        if accept is not None:
            reading['accept'] = accept
    slots = snap.get('slots')
    queue = snap.get('queue') or {}
    running = queue.get('running') if is_number(queue.get('running')) else (
        sum(1 for s in slots if s.get('state') in ACTIVE) if slots is not None else None)
    if running is not None:
        reading['running'] = running
    if is_number(queue.get('waiting')):
        reading['waiting'] = queue['waiting']
    kv = snap.get('kv') or {}
    if is_number(kv.get('used_tokens')):
        reading['kvTokUsed'] = kv['used_tokens']
    if is_number(kv.get('capacity_tokens')):
        reading['kvTokCap'] = kv['capacity_tokens']
    for card in snap.get('cards') or []:
        index = card.get('index')
        if isinstance(index, int) and not isinstance(index, bool) or isinstance(index, str) and index.isdigit():
            for prefix, key in GPU_FIELDS:
                if is_number(card.get(key)):
                    reading[f'{prefix}{index}'] = card[key]
    return reading


class Slots:
    """Follows the requests that run in a server's slots, from one poll to the next.

    A slot that is busy holds one request. The request ends when its slot turns idle, or when the slot starts
    over (fewer generated tokens than before, or another prompt). This gives running requests with their age and
    a finished request for servers that keep no list of them."""

    def __init__(self):
        self.runs: dict = {}  # slot -> the request that runs there
        self.count = 0

    def update(self, slots, now: float) -> tuple:
        """(running requests in Radiance's live format, finished requests in the adapter format)."""
        if slots is None:
            return [], []
        running, finished = [], []
        for slot in slots:
            key = slot.get('slot')
            run = self.runs.get(key)
            busy = slot.get('state') in ACTIVE
            generated = slot.get('generated') if is_number(slot.get('generated')) else 0
            prompt = slot.get('prompt') if is_number(slot.get('prompt')) else None
            if run and (not busy or generated < run['out'] or (prompt is not None and run['prompt'] not in (None, prompt))):
                finished.append(self._finish(run, now))
                del self.runs[key]
                run = None
            if not busy:
                continue
            if run is None:
                self.count += 1
                # `seen_idle`: the first poll saw it before its first token, so the time to that token is known.
                run = self.runs[key] = {'id': f'{key}-{self.count}', 'slot': key, 'start': now, 'first': None,
                                        'seen_idle': not generated, 'base': None, 'last': None,
                                        'prompt': prompt, 'cached': 0, 'out': 0}
            run['prompt'] = prompt if prompt is not None else run['prompt']
            run['cached'] = slot['cached'] if is_number(slot.get('cached')) else run['cached']
            if generated > run['out']:
                run['last'] = now
            run['out'] = max(run['out'], generated)
            if generated and run['first'] is None:
                run['first'] = now
                run['base'] = (now, generated)  # speed is measured from here: the first poll that saw tokens
            phase = slot['state'] if slot.get('state') in ('prefill', 'decode', 'preempted') else (
                'decode' if generated else 'prefill')
            active = {'id': run['id'], 'slot': key, 'state': phase, 'age_s': now - run['start'], 'prompt': run['prompt'],
                      'cached': run['cached'], 'output': generated,
                      'computed': run['prompt'] if phase == 'decode' and run['prompt'] is not None else run['cached']}
            if run['first'] is not None and run['seen_idle']:
                active['ttft_s'] = active['prefill_s'] = run['first'] - run['start']
            if is_number(slot.get('tps')):
                active['tps'] = slot['tps']
            running.append(active)
        return running, finished

    @staticmethod
    def _finish(run: dict, now: float) -> dict:
        tps = None
        if run['base'] is not None and run['last'] is not None and run['last'] > run['base'][0]:
            tps = (run['out'] - run['base'][1]) / (run['last'] - run['base'][0])
        return {'id': run['id'], 'at': now, 'duration': now - run['start'], 'finish': None, 'prompt': run['prompt'],
                'cached': run['cached'], 'out': run['out'] or None, 'tps': tps,
                'ttft': run['first'] - run['start'] if run['first'] is not None and run['seen_idle'] else None}


def request_rows(finished: list, epoch: str) -> tuple:
    """(requests rows, observations rows) for the finished requests of the adapter's common shape."""
    requests, starts = [], []
    for r in finished:
        if not isinstance(r, dict) or not is_number(r.get('at')) or r.get('id') is None:
            continue
        at = r['at'] / 1000 if r['at'] > 1e12 else r['at']
        prompt, out = r.get('prompt'), r.get('out')
        data = {'id': str(r['id']), 'at': at, 'prompt': prompt, 'out': out, 'ttft': r.get('ttft'), 'tps': r.get('tps'),
                'pf': r.get('pf'), 'ctx': prompt + out if is_number(prompt) and is_number(out) else None}
        data = {k: v for k, v in data.items() if v is not None}
        requests.append((epoch, str(r['id']), at, *(data.get(k) if is_number(data.get(k)) else None for k in db.REQUEST_NUMBERS)))
        if is_number(r.get('duration')) and r['duration'] >= 0:
            starts.append((epoch, str(r['id']), at, at - r['duration']))
    return requests, starts


def live_state(snap: dict, reading: dict, running: list) -> dict:
    """The newest state in the shape of Radiance's live response: what the tiles and the running-requests card read."""
    server = snap.get('server') or {}
    kv = snap.get('kv') or {}
    started = server.get('started_at')
    slots = snap.get('slots')
    live = {'requests': running, 'running': reading.get('running'), 'waiting': reading.get('waiting'),
            'decode_tps': reading.get('decode'), 'prefill_tps': reading.get('prefillRate'),
            'max_num_seqs': len(slots) if slots is not None else None, 'cards': snap.get('cards') or [],
            'models': snap.get('models') or [], 'version': server.get('version'), 'started_at': started,
            'state': server.get('state'), 'kv_tokens_used': kv.get('used_tokens'), 'kv_tokens_max': kv.get('capacity_tokens')}
    if is_number(kv.get('used_tokens')) and is_number(kv.get('capacity_tokens')) and kv['capacity_tokens'] > 0:
        live['kv_util'] = kv['used_tokens'] / kv['capacity_tokens']
    if is_number(started) and 1e9 < started <= snap['time']:
        live['uptime_s'] = snap['time'] - started
    return {k: v for k, v in live.items() if v is not None}


class Collector:
    """The poll of one server."""

    def __init__(self, server, entry, info: dict, path: str, clock=time.time, host=settings_log.collect_server):
        self.server, self.entry, self.info, self.path, self.clock = server, entry, info, path, clock
        self.host = host  # reads the host-side settings (settings_log.collect_server)
        self.host_read = -math.inf
        self.id = entry.id
        self.db = db.Kept()  # used only by the poll thread
        self.view = state.view(entry.id)
        self.interval = _interval(entry.options, server.interval_s)  # each adapter says how fast its server can be polled
        self.model = entry.id  # one set of tier tables per server; each server's models share it
        self.before: dict | None = None
        self.slots = Slots()
        self.config: dict = {}
        self.epoch = None
        self.stored = -math.inf
        self.last_ok = -math.inf
        self.snapshot: dict = {}
        with db.use(self.id, path), db.connect() as c:
            self.m = tiers.model_suffix(c, self.model)
        self.held = tiers.Held(self.db, self.m, lambda: db.use(self.id, path))

    def poll(self) -> None:
        snap = self.server.poll()
        now = self.last_ok = self.clock()
        snap['time'] = snap.get('time') or now
        t = snap['time']
        started = (snap.get('server') or {}).get('started_at')
        epoch = str(started) if started is not None else 'unknown'
        if self.epoch is not None and epoch != self.epoch:
            self.before = None  # the server restarted: its counters start again
        self.epoch = epoch
        reading = make_reading(snap, self.before)
        running, inferred = self.slots.update(snap.get('slots'), t)
        listed = snap.get('requests')
        finished = listed if listed is not None else inferred  # a server that lists them is believed
        requests, starts = request_rows(finished or [], epoch)
        store = not 0 <= now - self.stored < STORE_S  # also after the clock was set back
        with db.use(self.id, self.path), self.db.connect() as c:
            db.insert_requests(c, requests)
            c.executemany('INSERT OR IGNORE INTO observations VALUES (?,?,?,?)', starts)
            if store:
                version = (snap.get('server') or {}).get('version')
                c.execute('INSERT OR IGNORE INTO engine_meta VALUES (?,?,?,?,?,?,?)',
                          (t, epoch, version if isinstance(version, (str, int, float)) else None, None, None, None, None))
                tiers.prune(c, t, self.m)
                if snap.get('config'):
                    settings_log.record(c, t, 'server', snap['config'])
        self.held.add([(t, reading)])
        if store:
            self.stored = now
        if self.entry.local and now - self.host_read >= settings_log.INTERVAL_S:  # a remote server has no host files
            self.read_host(t, now)
        self.before = snap
        live = live_state(snap, reading, running)
        self.show(t, live)
        self.info.update(ok=True, error=None, last=t)
        self.view.status.update(ok=True, last=now, error=None)
        state.stream.notify()
        if self.held.due(now):  # last: the readings stay held when it fails, and the next poll tries again
            self.held.write(math.floor(t), now)

    def read_host(self, t: float, now: float) -> None:
        """Log what the host knows about this server. A failure here never stops the poll."""
        self.host_read = now
        try:
            with db.use(self.id, self.path):
                errors = self.host(self.server, self.entry, t)
        except Exception as e:  # noqa: BLE001 - unexpected host files must not stop the poll
            errors = [f'{type(e).__name__}: {e}']
            log.exception('settings of %s', self.id)
        self.view.status.update(settings_error='; '.join(errors) or None, settings_last=now)

    def show(self, t: float, live: dict) -> None:
        self.view.latest_by_model[self.model] = (t, live)
        self.view.latest = live
        context = [m.get('context') for m in live.get('models', []) if is_number(m.get('context'))]
        if context:
            self.view.limits = {self.model: max(context)}
        self.snapshot = {'t': t, **{k: live.get(k) for k in state.LIVE_KEYS}, 'requests': live.get('requests', [])}
        state.publish_live(self.view, self.model, self.snapshot, self.interval)

    def failed(self, error: str) -> None:
        self.info.update(ok=False, error=error)
        self.view.status.update(ok=False, error=error)
        now = self.clock()
        if now - self.last_ok < STALE_S:
            return
        try:
            self.held.write(math.inf)  # the next reading comes in a later second
        except sqlite3.Error as e:  # they stay held, and the next failed or good poll tries again
            log.debug('%s: %s', self.id, e)
        if self.snapshot.get('requests'):
            self.show(self.snapshot['t'] + now - self.last_ok, live_state({'time': now}, {}, []))
            self.slots = Slots()  # nobody knows what runs now


def _number(options: dict, key: str, default: float) -> float:
    value = options.get(key, default)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else default


def _interval(options: dict, default: float) -> float:
    return _number(options, 'interval_s', default)


def collect(collector: Collector, stop: threading.Event) -> None:
    failures, last_error = 0, None
    while not stop.is_set():
        try:
            collector.poll()
            failures = 0
        except Exception as e:  # noqa: BLE001 - keep polling; the dashboard shows the error
            failures += 1
            collector.failed(str(e))
            if str(e) != last_error:
                last_error = str(e)
                log.warning('%s: %s', collector.id, e)
                state.stream.notify()
        stop.wait(min(BACKOFF_MAX_S, collector.interval * 2 ** max(0, failures - 1)))


def probe(server, info: dict) -> None:
    try:
        found = set(server.probe())
        # A server that shows its slots lets the collector see finished requests and a running count.
        if 'live_slots' in found:
            found |= {'requests', 'samples'}
        if 'queue' in found:
            found.add('samples')
        info['capabilities'] = sorted(found)
        info['probe_error'] = None
    except Exception as e:  # noqa: BLE001 - the server may not be running yet
        info['probe_error'] = str(e)


def probe_loop(server, info: dict, stop: threading.Event, retry=PROBE_RETRY_S, refresh=PROBE_REFRESH_S) -> None:
    """Ask the server what it serves. Retry until it answers, then refresh now and then."""
    while not stop.is_set():
        probe(server, info)
        stop.wait(refresh if info['capabilities'] else retry)


def start_collector(server, entry, info: dict, path: str) -> threading.Thread:
    db.init_server(path)
    collector = Collector(server, entry, info, path)
    thread = threading.Thread(target=collect, args=(collector, threading.Event()), daemon=True,
                              name=f'{server.type} {entry.id}')
    state.held[(entry.id, '')] = collector.held
    thread.start()
    return thread


def start_probe(server, info: dict) -> threading.Thread:
    thread = threading.Thread(target=probe_loop, args=(server, info, threading.Event()), daemon=True,
                              name=f'probe {info["id"]}')
    thread.start()
    return thread
