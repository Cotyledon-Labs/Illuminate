"""Radiance collector: polls the engine's /history endpoint and stores samples, requests and live state."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import sqlite3
import threading
import time
import urllib.parse
import urllib.request

from ... import db, keepalive, settings_log, state, tiers
from ...config import Config
from ...hardware.tuning import c2_state
from ...host.redact import is_secret
from ...stats import is_number

log = logging.getLogger(__name__)
STORE_S = 5  # run metadata, settings and retention are written this often (readings: tiers.WRITE_S)
LIVE_TIMEOUT_S = 2
CATCH_UP_TIMEOUT_S = 15  # the first poll can fetch up to an hour of readings
LIVE_NOTIFY_S = 1  # the poll wakes dashboard clients (tiles, /api/now) at most this often
OVERLAP_S = 10  # seconds re-fetched at start-up
RETENTION_S = 30 * 86400
# Running-request fields kept from the live response.
ACTIVE = ('age_s', 'cached', 'computed', 'ctx', 'draft', 'id', 'kv_blocks', 'kv_tokens', 'max', 'output',
          'prefill_s', 'prompt', 'slot', 'state', 'tps', 'ttft_s')
STEP_COUNTERS = ('steps_decode', 'steps_mixed', 'steps_prefill', 'steps_held')
BACKOFF_MAX_S = 2  # retries slow down to this while the engine is down
STALE_S = 2  # without a good poll for this long, the running requests are cleared
TICK_S = .2  # the engine takes a reading this often while someone asks for its history (Fleet::history_loop)
SETTLE_S = .03  # its sleep steps and the reading itself make it this late
AGAIN_S = .04  # a reading that is later still is asked for again this soon
MODELS_S = 5  # /v1/models is read this often, to find the resident models


def sanitize_config(value, key: bytes):
    """Redact secret-looking keys; replace text with an HMAC so changes show without leaking values."""
    if isinstance(value, dict):
        return {str(k): '[redacted]' if is_secret(k) else sanitize_config(v, key)
                for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_config(v, key) for v in value]
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return '[text fingerprint ' + hmac.new(key, str(value).encode(), hashlib.sha256).hexdigest()[:20] + ']'


def config_snapshot(live: dict):
    """(config, source) from the engine's live response, or (None, None) when it sends none."""
    config = live.get('config')
    if isinstance(config, dict):
        return config, 'engine live response'
    return None, None


def fetch_history(cfg: Config, model: str, since: float, timeout: float, client: keepalive.Client | None = None) -> dict:
    url = cfg.engine_url + '/history?' + urllib.parse.urlencode({'model': model, 'since': since})
    req = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + cfg.api_key})
    with (client.open if client else urllib.request.urlopen)(req, timeout=timeout) as r:
        return json.load(r)


def engine_status(cfg: Config) -> dict:
    """The engine's own live state: version, uptime and each model's aliases. Empty when it cannot be read."""
    # A `since` in the far future asks for the live state without any readings.
    req = urllib.request.Request(cfg.engine_url + '/history?since=9999999999',
                                 headers={'Authorization': 'Bearer ' + cfg.api_key})
    try:
        with urllib.request.urlopen(req, timeout=LIVE_TIMEOUT_S) as r:
            reply = json.load(r)
    except (OSError, ValueError):
        return {}
    live = reply.get('live') if isinstance(reply, dict) else None
    return live if isinstance(live, dict) else {}


def served_models(cfg: Config) -> tuple[set, dict]:
    """(models to poll, engine status). /v1/models also lists each alias as a model, and an alias has no history."""
    resident = resident_models(cfg)  # raises OSError when the engine is unreachable
    status = engine_status(cfg)
    aliases = {alias for m in status.get('models') or [] if isinstance(m, dict) for alias in m.get('aliases') or []}
    return resident - aliases, status


def show_tiles(view: state.View) -> None:
    """Rebuild the tiles from every polled model. Each model polls in its own thread."""
    with view.lock:
        view.latest = state.combined([live for _, (_, live) in sorted(view.latest_by_model.items())])


def resident_models(cfg: Config) -> set:
    """IDs of the models that /v1/models lists as resident (open, engine Front::state_name).

    Also records each model's context limit in the view's `limits`, which the running-requests bars use as their scale.
    """
    req = urllib.request.Request(cfg.engine_url + '/v1/models', headers={'Authorization': 'Bearer ' + cfg.api_key})
    with urllib.request.urlopen(req, timeout=LIVE_TIMEOUT_S) as r:
        models = json.load(r).get('data') or []
    listed = [m for m in models if isinstance(m, dict) and m.get('id') is not None]
    # Replaced whole: the poll threads publish it while this runs.
    state.view(cfg.server_id).limits = {str(m['id']): m['max_model_len'] for m in listed
                                        if is_number(m.get('max_model_len'))}
    return {str(m['id']) for m in listed if m.get('state') == 'resident'}


def safe_live(live: dict, c2: tuple | None = None) -> dict:
    safe = {k: live[k] for k in state.LIVE if k in live}
    safe['requests'] = [{k: r[k] for k in ACTIVE if k in r} for r in live.get('requests', []) if isinstance(r, dict)]
    safe['c2_disabled'], safe['c2_total'] = c2 or c2_state()
    return safe


def record_starts(c, epoch: str, requests: list, t: float) -> None:
    """Store when each running request arrived, from its age at engine time `t`. query.request_lifetime reads these."""
    for active in requests:
        age, rid = active.get('age_s'), active.get('id')
        if rid is not None and is_number(age) and 0 <= age < RETENTION_S:
            c.execute('INSERT OR IGNORE INTO observations VALUES (?,?,?,?)', (epoch, str(rid), t, t - age))


def wait_s(active: dict):
    """Seconds a running request waited in the queue: time to first token minus prefill time.

    Both come from the engine's own clock, so the wait has no poll jitter. The engine sends them only
    after the first token, so this is None before.
    """
    age, ttft, prefill = (active.get(k) for k in ('age_s', 'ttft_s', 'prefill_s'))
    if not all(is_number(v) for v in (age, ttft, prefill)) or not 0 <= prefill <= ttft <= age:
        return None
    return ttft - prefill


def record_waits(c, epoch: str, waits: list, t: float) -> None:
    """Store queue waits [(request id, wait)] seen at engine time `t`. query.request_lifetime reads these."""
    c.executemany('INSERT OR IGNORE INTO request_waits VALUES (?,?,?,?)', [(epoch, rid, t, w) for rid, w in waits])


def parse_readings(history: dict, since: float) -> list:
    columns = history.get('c') or {}
    return [(t, {k: v[i] for k, v in columns.items() if isinstance(v, list) and i < len(v)})
            for i, t in enumerate(history.get('t') or []) if is_number(t) and t > since]


def parse_finished(history: dict, epoch: str, previous: dict) -> list:
    rows = []
    for r in history.get('requests', []):
        if not isinstance(r, dict) or not is_number(r.get('at')) or 'id' not in r:
            continue
        at = r['at'] / 1000 if r['at'] > 1e12 else r['at']
        rows.append((at, str(r['id']), r))
    if not rows:
        return []
    # An id can be reused. Only its first finish after the previous snapshot belongs to the observed run.
    active = {str(r['id']): r for r in previous.get('requests', []) if 'id' in r}
    finished = []
    for at, rid, r in sorted(rows, key=lambda item: item[0]):
        prior = active.pop(rid, None) if at >= previous.get('t', 0) else None
        if prior and r.get('cached') is None and prior.get('prompt') == r.get('prompt'):
            r = {**r, 'cached': prior.get('cached')}
        finished.append((epoch, rid, at, *db.request_numbers(r)))
    return finished


def store_run(c, live: dict, safe: dict, now: float, fingerprint: bytes, epoch: str):
    """The slow part of a poll, once per STORE_S: run metadata and configuration.

    `epoch` is the model's engine start key (Collector.epoch_key).
    Returns where the configuration came from, or None when the response had none.
    """
    counters = [live.get(k) if is_number(live.get(k)) else None for k in STEP_COUNTERS]
    version = live.get('version') if isinstance(live.get('version'), (str, int, float)) else None
    config, source = config_snapshot(live)
    c.execute('INSERT OR IGNORE INTO engine_meta VALUES (?,?,?,?,?,?,?)', (now, epoch, version, *counters))
    if config is not None and epoch.split('@')[0] not in db.NO_EPOCH:
        inserted = c.execute('INSERT OR IGNORE INTO config VALUES (?,?,?,?)',
                             (epoch, now, live.get('version'),
                              json.dumps(sanitize_config(config, fingerprint), sort_keys=True)))
        if inserted.rowcount:
            c.execute('INSERT OR IGNORE INTO config_sources VALUES (?,?)', (epoch, source))
    return source if config is not None else None


def record_engine_settings(c, now: float, live: dict) -> None:
    """Log the engine version and start time as settings. Only the plain tables' model logs them."""
    # live['model'] only echoes the model the collector asked for, so it is not a setting.
    settings_log.record(c, now, 'engine', {f'engine.{k}': live[k] for k in ('version', 'started_at')
                                           if isinstance(live.get(k), (str, int, float))})


class Collector:
    """The engine poll of one model.

    Each call asks /history for what came after the newest reading it has. The engine adds a reading,
    the requests that finished at it, and the live state in one step (about 5 times a second while
    someone watches), so a response with a new reading also has a new live state, timed by that reading.
    A response without one changes nothing.

    The cursor moves only after the response is stored. A failed poll or write leaves it in place, so
    the next poll fetches the same readings and finished requests again (INSERT OR IGNORE makes repeats safe).

    The first model registered (tiers.model_suffix) keeps the plain tables and epoch keys. Any other
    model has its own table suffix, and its epoch keys end in '@<model>': two engines can start in the
    same second, and each numbers its requests from 1. Only storage tells them apart: every model feeds
    the view's `latest` (the tiles).
    """

    def __init__(self, cfg: Config, fingerprint: bytes, model: str):
        self.cfg, self.fingerprint = cfg, fingerprint
        self.db, self.http = db.Kept(), keepalive.Client()  # used only by the poll thread
        self.view = state.view(cfg.server_id)
        self.model = model
        with db.connect() as c:
            self.m = tiers.model_suffix(c, self.model)
        self.held = tiers.Held(self.db, self.m)
        # Tied to the suffix, not to the configured model: query.epoch_model reads plain keys as the plain tables' model.
        self.first = self.m == ''
        self.cursor = None  # engine time of the newest reading stored
        self.epoch = None  # the engine's started_at, to see a restart
        self.catch_up = True  # the next response can cover a long gap: give it the long timeout
        self.seen: set = set()  # (epoch, id) of running requests with a stored start
        self.timed: set = set()  # ... and with a stored wait
        self.stored = -math.inf  # client time of the last store_run
        self.notified = -math.inf
        self.closed = False  # the engine sent no live state: the model is not open
        self.last_ok = -math.inf  # client time of the last good poll
        self.c2 = None
        self.snapshot: dict = {}  # running requests and rates last sent to /api/live-stream

    def epoch_key(self, started_at) -> str:
        return str(started_at) if self.first else f'{started_at}@{self.model}'

    def show(self, t: float, safe: dict) -> None:
        """Send this model's running requests, at engine time `t`, to the live stream."""
        with self.view.lock:
            self.view.latest_by_model[self.model] = (t, safe)
        show_tiles(self.view)
        self.snapshot = {'t': t, **{k: safe.get(k) for k in state.LIVE_KEYS}, 'requests': safe.get('requests', [])}
        state.publish_live(self.view, self.model, self.snapshot, self.cfg.live_interval_s)

    def failed(self, now: float) -> None:
        """A poll failed. Once the last good poll is STALE_S old, write the readings held, and clear the running
        requests once: nobody knows what runs."""
        if self.cursor is None or now - self.last_ok < STALE_S:
            return
        try:
            self.held.write(math.floor(self.cursor))
        except sqlite3.Error as e:  # they stay held, and the next failed or good poll tries again
            log.debug('engine collector (%s): %s', self.model, e)
        if not self.snapshot.get('requests'):
            return
        # The engine's clock has moved on from the last snapshot about as far as the client's.
        self.show(self.cursor + now - self.last_ok, safe_live({}, self.c2))

    def close(self) -> None:
        """The poll ends: write what it holds and close its connections."""
        try:
            self.held.write(math.inf)
        finally:
            self.db.close()
            self.http.close()

    def wait(self, now: float) -> float:
        """Seconds until the next poll: just after the engine takes its next reading. A poll at any other time
        finds nothing new, or a reading that is already old, and the running-requests card is then late."""
        interval = self.cfg.live_interval_s
        age = now - self.cursor if self.cursor is not None else math.inf
        # Not with a slower poll, another clock (a remote engine), or an engine that takes fewer readings now.
        if interval > TICK_S or not 0 <= age < 2 * TICK_S:
            return interval
        return max(AGAIN_S, TICK_S + SETTLE_S - age)

    def since(self) -> float:
        if self.cursor is not None:
            return self.cursor
        with db.connect() as c:
            last = tiers.last_complete(c, self.m)
        # Re-fetch the last stored seconds: a rewrite of a complete second replaces it with the same data.
        return last - OVERLAP_S if last else time.time() - 3600

    def restart(self, epoch: str) -> None:
        """The engine restarted. Its clock may now be behind the cursor, so fetch its history from the start."""
        self.held.write(math.inf)  # the old engine adds no more readings
        self.cursor, self.epoch = 0.0, epoch

    def poll(self) -> None:
        since = self.since()
        timeout = CATCH_UP_TIMEOUT_S if self.catch_up else LIVE_TIMEOUT_S
        self.catch_up = True  # until this poll succeeds
        history = fetch_history(self.cfg, self.model, since, timeout, self.http)
        now = self.last_ok = time.time()
        live = history.get('live') or {}
        self.view.status.update(ok=True, last=now, error=None)
        if live.get('started_at') is not None:
            epoch = self.epoch_key(live['started_at'])
            if self.epoch is not None and epoch != self.epoch:
                self.restart(epoch)
                return
            self.epoch = epoch
        # Without a live state, the readings and finished requests still belong to the engine seen last.
        epoch = self.epoch or self.epoch_key('unknown')
        readings = parse_readings(history, since)
        store = not 0 <= now - self.stored < STORE_S  # also after the clock was set back
        if not readings:
            if self.held.due(now):
                self.held.write(math.floor(since), now)
            self.cursor, self.catch_up = since, False
            if not live and not self.closed:
                self.closed = True
                self.show(now, safe_live({}, self.c2))
            return
        self.closed = False
        cursor = max(t for t, _ in readings)
        write = self.held.due(now)
        if write or self.c2 is None:  # it reads one file per CPU
            self.c2 = c2_state()
        safe = safe_live(live, self.c2)
        current = {(epoch, str(r.get('id'))): r for r in safe['requests']}
        new = [r for key, r in current.items() if key not in self.seen]
        waits = {key: w for key, r in current.items() if (w := wait_s(r)) is not None}
        new_waits = [(key[1], waits[key]) for key in waits.keys() - self.timed]
        finished = parse_finished(history, epoch, self.snapshot if self.cursor else {})
        if finished or new or new_waits or store:
            with self.db.connect() as c:
                db.insert_requests(c, finished)
                record_starts(c, epoch, new, cursor)
                record_waits(c, epoch, new_waits, cursor)
                if store and (source := store_run(c, live, safe, now, self.fingerprint, epoch)):
                    self.view.status['config_source'] = source
                if store:  # version and start are the engine's: every model reports the same, and only changes are logged
                    record_engine_settings(c, now, live)
        self.cursor, self.catch_up = cursor, False
        self.held.add(readings)
        if store:
            self.stored = now
        self.seen, self.timed = set(current), set(waits)
        self.show(cursor, safe)
        if now - self.notified >= LIVE_NOTIFY_S:
            self.notified = now
            state.stream.notify()
        if write:  # last: the readings stay held when it fails, and the next poll tries again
            self.held.write(math.floor(cursor), now)


def poll_forever(collector: Collector, stop: threading.Event) -> None:
    """One model's poll loop, in its own thread, so a slow model never holds up another."""
    interval, errors, failures = collector.cfg.live_interval_s, {}, 0
    name = (collector.cfg.server_id, collector.model)
    state.held[name] = collector.held
    while not stop.is_set():
        try:
            collector.poll()
            errors, failures = {}, 0
            model_error(collector.view, collector.model, None)
        except Exception as e:  # noqa: BLE001 - any failure must keep the collector alive and visible
            failures += 1
            model_error(collector.view, collector.model, str(e))
            # The server is down only when no model has answered for a while.
            if time.time() - collector.view.status.get('last', -math.inf) >= STALE_S:
                collector.view.status.update(ok=False, error=str(e))
            collector.failed(time.time())
            report(errors, collector.model, e)
        # While the engine is down, each failure doubles the wait, up to BACKOFF_MAX_S.
        stop.wait(min(BACKOFF_MAX_S, interval * 2 ** (failures - 1)) if failures else collector.wait(time.time()))
    state.held.pop(name, None)
    try:
        collector.close()
    except sqlite3.Error as e:  # the engine still has these readings, if the model comes back
        report(errors, collector.model, e)
    model_error(collector.view, collector.model, None)
    state.publish_live(collector.view, collector.model, None, interval)  # unloaded: nothing runs there
    with collector.view.lock:
        collector.view.latest_by_model.pop(collector.model, None)
    show_tiles(collector.view)


def model_error(view: state.View, model: str, error: str | None) -> None:
    """Collector status for the models other than the configured model: {model: newest error}.

    Replaces the dict instead of changing it, because HTTP threads serialize it while poll threads write."""
    with view.lock:
        errors = {k: v for k, v in view.status.get('model_errors', {}).items() if k != model}
        if error is not None:
            errors[model] = error
        view.status['model_errors'] = errors


def prune_models(now: float) -> None:
    """Apply retention to every stored model, loaded or not."""
    with db.connect() as c:
        for suffix in tiers.model_suffixes(c).values():
            tiers.prune(c, now, suffix)


def collect_forever(cfg: Config):
    """Poll every model the engine serves, each with its own Collector and thread.

    Checks the served models every MODELS_S. A model that is no longer resident stops being polled.
    Each check also prunes the old samples of every stored model.
    """
    view = state.view(cfg.server_id)
    running: dict = {}  # model -> (stop event, thread) of its poll
    stopping: dict = {}  # model -> a stopped thread that may still finish its last poll
    errors: dict = {}
    while True:
        try:
            resident, status = served_models(cfg)
            failed = None
        except Exception as e:  # noqa: BLE001 - keep polling the models seen last
            resident, status, failed = set(running), {}, str(e)
            report(errors, '/v1/models', e)
        model_error(view, '/v1/models', failed)
        try:
            prune_models(time.time())
        except sqlite3.Error as e:  # the next check tries again
            report(errors, 'retention', e)
        if not resident and not running:
            # No model to poll: the server is up or down as the model list says.
            view.latest = {k: status[k] for k in state.LIVE if k in status}
            view.status.update(ok=failed is None, error=failed, **({} if failed else {'last': time.time()}))
            state.stream.notify()
        for model in sorted(resident):
            if model in running:
                continue
            if model in stopping and stopping[model].is_alive():
                continue  # its old thread would remove the new thread's live rows when it ends
            stopping.pop(model, None)
            try:
                collector = Collector(cfg, db.fingerprint_key(), model)
            except Exception as e:  # noqa: BLE001 - try again at the next check
                report(errors, model, e)
                model_error(view, model, str(e))
                continue
            stop = threading.Event()
            thread = threading.Thread(target=poll_forever, args=(collector, stop), daemon=True, name=f'engine {model}')
            thread.start()
            running[model] = (stop, thread)
        for model in [m for m in running if m not in resident]:
            stop, stopping[model] = running.pop(model)
            stop.set()
        time.sleep(MODELS_S)


def report(errors: dict, source: str, e: Exception) -> None:
    """Log an error once per new message from `source`, not at every poll."""
    if errors.get(source) != str(e):
        errors[source] = str(e)
        log.warning('engine collector (%s): %s', source, e)
        state.stream.notify()
