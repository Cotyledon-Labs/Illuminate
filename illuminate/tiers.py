"""Engine samples stored as number columns at five resolutions.

The engine reports about 5 readings per second. Charts never show less than 1 second, so
the collector folds the readings of each second into one row:

    engine_1s    one row per second       kept 30 days
    engine_5s    one row per 5 seconds    kept 90 days
    engine_1m    one row per minute       kept forever
    engine_10m   one row per 10 minutes   kept forever
    engine_1h    one row per hour         kept forever

A chart reads the coarsest tier that still gives about BUCKETS points, so no range reads
more than a few thousand rows.

Every tier has the same columns. `n` counts readings, `n_active` and `n_idle` classify them
(the rest are unknown). Per engine field: `<field>` is the mean, `<field>__max` the peak.
Throughput fields also get `<field>__on`, the mean over working readings, and
`<field>__non`, their count, so "active" averages stay exact. Each coarser tier is
recomputed from the one below it each time a second is written, so all tiers are always current.
"""
from __future__ import annotations

import contextlib
import math
import re
import threading
import time
from array import array
from collections import Counter
from itertools import accumulate

from . import db, readings, state
from .stats import is_number

DAY = 86400
TIERS = ((1, 'engine_1s', 30 * DAY), (5, 'engine_5s', 90 * DAY), (60, 'engine_1m', None), (600, 'engine_10m', None),
         (3600, 'engine_1h', None))
COARSE = TIERS[1:]
BUCKETS = 700
# Per engine table, the table of throughput by exact running count and workload.
MIX = {table: table.replace('engine_', 'mix_') for _, table, _ in TIERS}
DECODE, PREFILL, MIXED = 0, 1, 2  # workload of one reading: decode only, prefill only, both

# Rates that are zero whenever the engine is not doing that kind of work. "Active" averages
# leave the zeros out so the mean is "speed while working", not "speed diluted by idle".
THROUGHPUT_KEYS = frozenset(('decode', 'prefill', 'prefillRate', 'step', 'stepBest', 'tokStep'))
ON_KEYS = THROUGHPUT_KEYS | {'accept'}  # accept counts only while decoding
# Whole request counts. Charts and statistics use each row's peak, never a fractional mean.
PEAK_KEYS = frozenset(('running', 'waiting'))
RESERVED = frozenset(('ts', 'n', 'n_active', 'n_idle'))
# Field names become column names, so only plain identifiers without '__' are stored.
FIELD = re.compile(r'[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)*\Z')



# --- one second --------------------------------------------------------------------------

def classify(r: dict) -> tuple[bool, bool, int]:
    """(decoding, prefilling, activity class 0=active 1=idle 2=unknown) for one reading."""
    decode, prefill = r.get('decode'), r.get('prefillRate')
    dec = is_number(decode) and decode > 0
    pf = is_number(prefill) and prefill > 0
    busy = [r.get(k) for k in ('running', 'flight')]
    active = dec or pf or any(is_number(v) and v > 0 for v in busy)
    known = active or any(r.get(k) is not None for k in ('running', 'decode', 'flight'))
    return dec, pf, 0 if active else 1 if known else 2


def working(key: str, value: float, decoding: bool) -> bool:
    return decoding if key == 'accept' else value > 0


def summarize_second(readings) -> dict:
    """Column values for one row from the readings (dicts) that fall into it."""
    row = {'n': len(readings), 'n_active': 0, 'n_idle': 0}
    total: dict = {}
    count: dict = {}
    peak: dict = {}
    on_total: dict = {}
    on_count: dict = {}
    for r in readings:
        dec, _, kind = classify(r)
        if kind == 0:
            row['n_active'] += 1
        elif kind == 1:
            row['n_idle'] += 1
        for k, v in r.items():
            if not is_number(v) or k in RESERVED or not FIELD.match(k):
                continue
            total[k] = total.get(k, 0.0) + v
            count[k] = count.get(k, 0) + 1
            peak[k] = v if k not in peak else max(peak[k], v)
            if k in ON_KEYS:
                on_count.setdefault(k, 0)
                if working(k, v, dec):
                    on_total[k] = on_total.get(k, 0.0) + v
                    on_count[k] += 1
    for k, t in total.items():
        row[k] = t / count[k]
        row[k + '__max'] = peak[k]
        if count[k] < row['n']:
            row[k + '__n'] = count[k]
    for k, n in on_count.items():
        row[k + '__non'] = n
        if n:
            row[k + '__on'] = on_total[k] / n
    return row


def summarize_mix(readings) -> dict:
    """{(running, workload): [n, decode mean, decode peak, prefill mean, prefill peak]} for one second.

    Each working reading counts at its own whole running count, so a level never blurs into
    a fraction. Readings that neither decode nor prefill, or report no running count, are left out.
    """
    groups: dict = {}
    for r in readings:
        dec, pf, _ = classify(r)
        running = r.get('running')
        if not (dec or pf) or not is_number(running):
            continue
        g = groups.setdefault((int(round(running)), MIXED if dec and pf else DECODE if dec else PREFILL),
                              [0, 0.0, None, 0.0, None])
        g[0] += 1
        if dec:
            g[1] += r['decode']
            g[2] = r['decode'] if g[2] is None else max(g[2], r['decode'])
        if pf:
            g[3] += r['prefillRate']
            g[4] = r['prefillRate'] if g[4] is None else max(g[4], r['prefillRate'])
    return {key: [n, d / n if dmax is not None else None, dmax, p / n if pmax is not None else None, pmax]
            for key, (n, d, dmax, p, pmax) in groups.items()}


# --- columns -----------------------------------------------------------------------------

def columns(c, table: str) -> set:
    return {r[1] for r in c.execute(f'PRAGMA table_info({table})')}


# --- one table set per model -----------------------------------------------------------------
#
# The model the collector always asked for keeps the plain tables (suffix ''). Each other model
# gets the same tables with its own suffix, for example engine_1s_m2. See the `models` table.

def model_suffix(c, model: str) -> str:
    """The table suffix of `model`. The first model registered keeps the plain tables."""
    row = c.execute('SELECT suffix FROM models WHERE model=?', (model,)).fetchone()
    if row:
        return row[0]
    count = c.execute('SELECT count(*) FROM models').fetchone()[0]
    suffix = f'_m{count + 1}' if count else ''
    for table, sql in db.MODEL_TABLES:
        c.execute(sql.format(table + suffix))
    c.execute('INSERT INTO models VALUES (?,?)', (model, suffix))
    return suffix


def plain_model(c):
    """The model that owns the plain tables (the first one registered), or None on a new database."""
    row = c.execute("SELECT model FROM models WHERE suffix=''").fetchone()
    return row[0] if row else None


MERGED = '_all'  # the suffix of the views that hold every model's rows (merge_models)
FIRSTS = '_firsts'  # with an engine table's name: the first time in each merged model's table


def merge_models(c, suffixes: list) -> str:
    """Make temporary views over the models' tables, so that a query reads them as one model. Returns their suffix.

    A bucket then averages the readings of every model. A model's table lacks the fields that it never reported."""
    for name, _ in db.MODEL_TABLES:
        tables = [(name + s, [r[1] for r in c.execute(f'PRAGMA table_info({name + s})')]) for s in suffixes]
        every = list(dict.fromkeys(col for _, cols in tables for col in cols))
        parts = ' UNION ALL '.join(
            'SELECT ' + ', '.join(f'"{col}"' if col in cols else f'NULL AS "{col}"' for col in every) + f' FROM {table}'
            for table, cols in tables)
        c.execute(f'DROP VIEW IF EXISTS temp.{name}{MERGED}')
        c.execute(f'CREATE TEMP VIEW {name}{MERGED} AS {parts}')
        if name.startswith('engine_'):
            # min(ts) over the view above reads every row. Each table's own first row comes from its index.
            firsts = ' UNION ALL '.join(f'SELECT min(ts) AS ts FROM {name}{s}' for s in suffixes)
            c.execute(f'DROP VIEW IF EXISTS temp.{name}{FIRSTS}')
            c.execute(f'CREATE TEMP VIEW {name}{FIRSTS} AS {firsts}')
    return MERGED


def model_suffixes(c) -> dict:
    """{model: suffix} of every model with stored samples."""
    return dict(c.execute('SELECT model, suffix FROM models'))


def fields(c, m: str = '') -> list:
    """Engine field names that have columns."""
    return sorted(k for k in columns(c, 'engine_1s' + m) if k not in RESERVED and '__' not in k)


def field_columns(name: str) -> tuple:
    return (name, name + '__max', name + '__n') + ((name + '__on', name + '__non') if name in ON_KEYS else ())


def weight(name: str) -> str:
    """SQL for how many readings a row's mean of `name` covers."""
    return f'coalesce("{name}__n", n)'


def _add_columns(c, names, m: str) -> None:
    wanted = [col for name in sorted(names) for col in field_columns(name)]
    for _, table, _ in TIERS:
        have = columns(c, table + m)
        for col in wanted:
            if col not in have:
                kind = 'INTEGER' if col.endswith(('__non', '__n')) else 'REAL'
                c.execute(f'ALTER TABLE {table}{m} ADD COLUMN "{col}" {kind}')


# --- writing -----------------------------------------------------------------------------

def write(c, readings, complete_before: float, replace: bool = True, m: str = '',
          hist: bool = True) -> int:
    """Store the whole seconds in `readings` [(ts, dict)] that end at or before `complete_before`.

    A second is written only once all its readings are in; the collector re-fetches an
    overlap, so a rewrite replaces the row (replace=False keeps rows that already exist).
    `m` is the model's table suffix (model_suffix). With hist=False the caller runs hist_refresh later.
    Returns the number of seconds written.
    """
    seconds: dict = {}
    for ts, r in readings:
        second = math.floor(ts)
        if second + 1 <= complete_before and isinstance(r, dict):
            seconds.setdefault(second, []).append(r)
    if seconds and not replace:
        existing = {s for (s,) in c.execute(f'SELECT ts FROM engine_1s{m} WHERE ts>=? AND ts<=?',
                                            (min(seconds), max(seconds)))}
        seconds = {s: rs for s, rs in seconds.items() if s not in existing}
    if not seconds:
        return 0
    rows = {s: summarize_second(rs) for s, rs in seconds.items()}
    _add_columns(c, {k for row in rows.values() for k in row if k not in RESERVED and '__' not in k}, m)
    by_shape: dict = {}
    for s, row in rows.items():
        by_shape.setdefault(tuple(row), []).append((s, *row.values()))
    for shape, values in by_shape.items():
        names = ', '.join(f'"{k}"' for k in shape)
        c.executemany(f'INSERT OR REPLACE INTO engine_1s{m}(ts, {names}) VALUES (?{", ?" * len(shape)})', values)
    if m != db.SENSOR_SUFFIX:
        c.executemany(f'DELETE FROM mix_1s{m} WHERE ts=?', [(s,) for s in seconds])
        c.executemany(f'INSERT INTO mix_1s{m} VALUES (?,?,?,?,?,?,?,?)',
                      [(s, running, workload, *group) for s, rs in seconds.items()
                       for (running, workload), group in summarize_mix(rs).items()])
    refresh(c, min(rows), max(rows) + 1, m)
    if hist and m != db.SENSOR_SUFFIX:
        hist_refresh(c, min(rows), max(rows) + 1, m)
    return len(rows)


WRITE_S = 60  # the readings held in memory are written this often, and before each chart request


class Held:
    """The readings of one table set that are not in the database yet.

    One collector thread adds and writes them. A chart request (`save`) and the end of the process (`finish`)
    write them from their own threads. `kept` is the collector's connection (db.Kept), and `scope()` the context
    that selects its file.

    A histogram rebuild reads the whole hour, so `save` leaves it to the next regular write. No chart misses it:
    the current hour is read from the 1 s rows (hist_counts). Once an hour is complete, any write rebuilds it.
    """

    def __init__(self, kept: db.Kept, m: str, scope=contextlib.nullcontext):
        self.kept, self.m, self.scope = kept, m, scope
        self.lock = threading.RLock()  # guards `readings` and `behind`
        self.readings: list = []  # [(ts, dict)]
        self.written = -math.inf  # client time of the last regular write
        self.behind: tuple | None = None  # (start, end) of the stored seconds that the histograms lack
        if m != db.SENSOR_SUFFIX:
            with scope(), db.connect() as c:
                last = last_complete(c, m)
            # A crash can leave them behind. An older hour may have lost its 1 s rows, so it is not rebuilt.
            if last is not None and time.time() - DAY < last:
                self.behind = (last - WRITE_S, last)

    def add(self, new: list) -> None:
        with self.lock:
            self.readings += new

    def due(self, now: float) -> bool:
        return not 0 <= now - self.written < WRITE_S  # also after the clock was set back

    def write(self, before: float, now: float | None = None, connect=None, hist: bool = True) -> None:
        """Write the seconds that end at or before `before`. `now` is the time of a regular write."""
        with self.lock:
            seconds = [s for s in (math.floor(ts) for ts, _ in self.readings) if s + 1 <= before]
            behind = self.behind
            if seconds and self.m != db.SENSOR_SUFFIX:
                start, end = min(seconds), max(seconds) + 1
                behind = (min(start, behind[0]), max(end, behind[1])) if behind else (start, end)
            rebuild = behind and (hist or behind[1] >= (behind[0] // 3600 + 1) * 3600)
            if seconds or rebuild:
                with self.scope(), (connect or self.kept.connect)() as c:
                    write(c, self.readings, before, m=self.m, hist=False)
                    if rebuild:
                        hist_refresh(c, *behind, self.m)
                self.readings = [(ts, r) for ts, r in self.readings if math.floor(ts) + 1 > before]
                self.behind = None if rebuild else behind
            if now is not None:
                self.written = now

    def save(self) -> None:
        """Write the complete seconds for a chart request. It does not wait long for a write in progress."""
        self._from_another_thread(state.SAVE_WAIT_S, lambda: math.floor(self.readings[-1][0]), hist=False)

    def finish(self) -> None:
        """Write everything: the process ends."""
        self._from_another_thread(state.FINISH_WAIT_S, lambda: math.inf, hist=True)

    def _from_another_thread(self, wait: float, before, hist: bool) -> None:
        if self.lock.acquire(timeout=wait):
            try:
                if self.readings:
                    self.write(before(), connect=db.connect, hist=hist)
            finally:
                self.lock.release()


def refresh(c, start: float, end: float, m: str) -> None:
    """Recompute the coarse rows that overlap [start, end), each tier from the one below it.

    Every aggregate composes (weighted means, sums, peaks), so a tier built from the tier
    below equals one built from the 1 s rows."""
    names = fields(c, m)
    for (_, base_source, _), (width, base, _) in zip(TIERS, COARSE):
        source, table, mix, mix_source = base_source + m, base + m, MIX[base] + m, MIX[base_source] + m
        lo = math.floor(start / width) * width
        hi = math.ceil(end / width) * width
        select = ['(ts / {w}) * {w}'.format(w=width), 'sum(n)', 'sum(n_active)', 'sum(n_idle)']
        target = ['ts', 'n', 'n_active', 'n_idle']
        for k in names:
            q = f'"{k}"'
            w = f'CASE WHEN {q} IS NOT NULL THEN {weight(k)} END'
            # The count is stored only when some readings lacked the field.
            select += [f'sum({q} * {weight(k)}) / sum({w})', f'max("{k}__max")', f'nullif(sum({w}), sum(n))']
            target += [k, k + '__max', k + '__n']
            if k in ON_KEYS:
                on, non = f'"{k}__on"', f'"{k}__non"'
                select += [f'sum({on} * {non}) / sum(CASE WHEN {on} IS NOT NULL THEN {non} END)', f'sum({non})']
                target += [k + '__on', k + '__non']
        c.execute(f'DELETE FROM {table} WHERE ts>=? AND ts<?', (lo, hi))
        c.execute(f'INSERT INTO {table}({", ".join(chr(34) + t + chr(34) for t in target)}) '
                  f'SELECT {", ".join(select)} FROM {source} WHERE ts>=? AND ts<? GROUP BY 1', (lo, hi))
        if m == db.SENSOR_SUFFIX:
            continue
        c.execute(f'DELETE FROM {mix} WHERE ts>=? AND ts<?', (lo, hi))
        c.execute(f'INSERT INTO {mix} SELECT (ts / {width}) * {width}, running, workload, sum(n), '
                  'sum(decode * n) / sum(CASE WHEN decode IS NOT NULL THEN n END), max(decode_max), '
                  'sum(prefill * n) / sum(CASE WHEN prefill IS NOT NULL THEN n END), max(prefill_max) '
                  f'FROM {mix_source} WHERE ts>=? AND ts<? GROUP BY 1, 2, 3', (lo, hi))


# --- throughput histograms ----------------------------------------------------------------
#
# Percentiles over long ranges would otherwise come from 5 s to 1 h row means, which hide the
# spread. Each hour and day keeps a histogram of the per-second values of every throughput
# column (as charted: `<key>` for "all samples", `<key>__on` for "active only") and of each
# concurrency cell (`mix:<running>:<workload>:<metric>`). Bins are 1% wide on a log scale, so
# a percentile read from them is within 0.5% of the exact per-second value.

HIST_RATIO = 1.01
_LOG_RATIO = math.log(HIST_RATIO)
ZERO_BIN = -2 ** 31  # zero has its own bin; it sorts before every positive value
EXACT_RANGE_S = 6 * 3600  # shorter ranges read every 1 s row: exact, and still fast
HIST_HOURS_KEPT = 90 * DAY  # hour histograms; day histograms are kept forever


def hist_bin(value: float) -> int | None:
    """Bin of a value; None for negative values, which throughput never has."""
    if value == 0:
        return ZERO_BIN
    return math.floor(math.log(value) / _LOG_RATIO) if value > 0 else None


def hist_value(b: int) -> float:
    """The value a bin stands for: its geometric middle."""
    return 0.0 if b == ZERO_BIN else HIST_RATIO ** (b + .5)


def _pack(counts: Counter) -> bytes:
    """Bins as fixed-width arrays, so reading them stays in C: the zero count and the first bin
    (int32), then per further bin the gap to the previous one (uint16), then every count (uint32)."""
    bins = sorted(k for k in counts if k != ZERO_BIN)
    head = array('i', [counts.get(ZERO_BIN, 0), bins[0] if bins else 0])
    gaps = array('H', (b - a for a, b in zip(bins, bins[1:])))
    return head.tobytes() + gaps.tobytes() + array('I', (counts[b] for b in bins)).tobytes()


def _unpack(blob: bytes, into: Counter) -> None:
    head = array('i', blob[:8])
    size = (len(blob) - 8 + 2) // 6  # bins: (size - 1) gaps of 2 bytes and size counts of 4
    if head[0]:
        into[ZERO_BIN] += head[0]
    if not size:
        return
    gaps = array('H', blob[8:8 + 2 * (size - 1)])
    counts = array('I', blob[8 + 2 * (size - 1):])
    for b, n in zip(accumulate(gaps, initial=head[1]), counts):
        into[b] += n


def hist_columns(c, m: str) -> list:
    return [col for k in sorted(ON_KEYS & set(fields(c, m))) for col in (k, k + '__on')]


def _second_values(c, keys, spans, m: str) -> dict:
    """{key: Counter of exact values} from the 1 s rows in `spans` [(lo, hi, hi_inclusive)]."""
    counts = {k: Counter() for k in keys}
    where = ' OR '.join(f'(ts>=? AND ts{"<=" if inclusive else "<"}?)' for _, _, inclusive in spans) or '0'
    args = [t for lo, hi, _ in spans for t in (lo, hi)]
    engine = [k for k in keys if not k.startswith('mix:') and k in columns(c, 'engine_1s' + m)]
    if engine:
        for row in c.execute(f'SELECT {", ".join(chr(34) + k + chr(34) for k in engine)} FROM engine_1s{m} '
                             f'WHERE {where}', args):
            for k, v in zip(engine, row):
                if v is not None and v >= 0:
                    counts[k][v] += 1
    if any(k.startswith('mix:') for k in keys):
        for running, workload, decode, prefill in c.execute(
                f'SELECT running, workload, decode, prefill FROM mix_1s{m} WHERE {where}', args):
            for metric, v in (('decode', decode), ('prefill', prefill)):
                key = f'mix:{running}:{workload}:{metric}'
                if v is not None and v >= 0 and key in counts:
                    counts[key][v] += 1
    return counts


def hist_refresh(c, start: float, end: float, m: str) -> None:
    """Rebuild the hour and day histograms that overlap [start, end) from the 1 s rows."""
    keys = hist_columns(c, m)
    lo, hi = math.floor(start / 3600) * 3600, math.ceil(end / 3600) * 3600
    for hour in range(int(lo), int(hi), 3600):
        groups = c.execute(f'SELECT DISTINCT running, workload FROM mix_1s{m} WHERE ts>=? AND ts<?',
                           (hour, hour + 3600))
        mix = [f'mix:{running}:{workload}:{metric}' for running, workload in groups for metric in ('decode', 'prefill')]
        rows = []
        for key, values in _second_values(c, keys + mix, [(hour, hour + 3600, False)], m).items():
            bins: Counter = Counter()
            for v, n in values.items():
                bins[hist_bin(v)] += n
            if bins:
                rows.append((hour, key, _pack(bins)))
        c.execute(f'DELETE FROM hist_1h{m} WHERE ts=?', (hour,))
        c.executemany(f'INSERT INTO hist_1h{m} VALUES (?,?,?)', rows)
    for day in range(int(lo // 86400 * 86400), int(hi), 86400):
        merged: dict = {}
        for key, blob in c.execute(f'SELECT key, bins FROM hist_1h{m} WHERE ts>=? AND ts<?', (day, day + 86400)):
            _unpack(blob, merged.setdefault(key, Counter()))
        c.execute(f'DELETE FROM hist_1d{m} WHERE ts=?', (day,))
        c.executemany(f'INSERT INTO hist_1d{m} VALUES (?,?,?)', [(day, k, _pack(v)) for k, v in merged.items()])


def hist_counts_raw(c, table: str, keys, lo: float = -math.inf, hi: float = math.inf) -> dict:
    """{key: Counter} summed over the rows of one histogram table with ts in [lo, hi)."""
    counts = {k: Counter() for k in keys}
    if keys and hi > lo:
        for key, blob in c.execute(f'SELECT key, bins FROM {table} WHERE key IN ({",".join("?" * len(keys))}) '
                                   'AND ts>=? AND ts<?', (*keys, max(lo, -2 ** 62), min(hi, 2 ** 62))):
            _unpack(blob, counts[key])
    return counts


def hist_counts(c, keys, start: float, end: float, m: str = '') -> dict:
    """{key: Counter of values} of the per-second values in [start, end]: exact where 1 s rows
    are read, bin middles (within 0.5%) where histograms are.

    Whole days come from day histograms, whole hours from hour histograms and the rest from
    the 1 s rows. Once 1 s rows are gone (after 30 days), the partial hours at the edges count whole.
    Merged models are counted one by one: each has its own oldest row and histograms.
    """
    if m == MERGED:
        total = {k: Counter() for k in keys}
        for suffix in model_suffixes(c).values():
            for k, counts in hist_counts(c, keys, start, end, suffix).items():
                total[k].update(counts)
        return total
    # 1 s rows cover the range unless pruning removed them: coarser rows exist from before the first one.
    first = c.execute(f'SELECT min(ts) FROM engine_1s{m}').fetchone()[0]
    pruned = c.execute(f'SELECT 1 FROM engine_5s{m} WHERE ts<? LIMIT 1',
                       (math.inf if first is None else math.floor(first / 5) * 5,)).fetchone()
    if first is not None and (not pruned or start >= first):
        h0, h1 = math.ceil(start / 3600) * 3600, math.floor(end / 3600) * 3600
        if h1 <= h0 or end - start <= EXACT_RANGE_S:
            return _second_values(c, keys, [(start, end, True)], m)
        counts = _second_values(c, keys, [(start, h0, False), (h1, end, True)], m)
    else:
        h0, h1 = math.floor(start / 3600) * 3600, math.ceil(end / 3600) * 3600
        counts = {k: Counter() for k in keys}
    # Hour histograms expire after HIST_HOURS_KEPT; before that, the partial days at the edges count whole.
    first_hour = c.execute(f'SELECT min(ts) FROM hist_1h{m}').fetchone()[0]
    if first_hour is None or h0 < first_hour:
        h0 = math.floor(h0 / 86400) * 86400
    if first_hour is None or h1 < first_hour:
        h1 = math.ceil(h1 / 86400) * 86400
    d0, d1 = math.ceil(h0 / 86400) * 86400, math.floor(h1 / 86400) * 86400
    if d1 <= d0:
        d0 = d1 = h1
    parts = [hist_counts_raw(c, 'hist_1h' + m, keys, h0, d0), hist_counts_raw(c, 'hist_1d' + m, keys, d0, d1),
             hist_counts_raw(c, 'hist_1h' + m, keys, d1, h1)]
    for part in parts:
        for k in keys:
            for b, n in part[k].items():
                counts[k][hist_value(b)] += n
    return counts


def hist_summary(counts: Counter, trim: float = 0.0) -> dict:
    """summarize_sorted() from {value: count}: nearest-rank percentiles, mean and max."""
    total = sum(counts.values())
    cut = int(total * trim)
    n = total - 2 * cut
    if n <= 0:
        return {'n': 0}
    targets = {key: cut + int((n - 1) * q) for key, q in (('p50', .5), ('p95', .95), ('p99', .99))}
    result, seen, kept_sum, top = {'n': n}, 0, 0.0, None
    for value in sorted(counts):
        count = counts[value]
        for key, rank in targets.items():
            if key not in result and seen <= rank < seen + count:
                result[key] = value
        kept = max(0, min(seen + count, total - cut) - max(seen, cut))
        if kept:
            kept_sum += value * kept
            top = value
        seen += count
    result.update(mean=kept_sum / n, max=top)
    return result


def prune(c, now: float, m: str = '') -> None:
    sensors = m == db.SENSOR_SUFFIX
    if not sensors:
        c.execute(f'DELETE FROM hist_1h{m} WHERE ts<?', (now - HIST_HOURS_KEPT,))
    for _, table, keep in TIERS:
        if keep is not None:
            c.execute(f'DELETE FROM {table}{m} WHERE ts<?', (now - keep,))
            if not sensors:
                c.execute(f'DELETE FROM {MIX[table]}{m} WHERE ts<?', (now - keep,))


def last_complete(c, m: str = '') -> float | None:
    """End of the newest stored second."""
    last = c.execute(f'SELECT max(ts) FROM engine_1s{m}').fetchone()[0]
    return None if last is None else last + 1


def _first(c, table: str, m: str) -> float | None:
    return c.execute(f'SELECT min(ts) FROM {table}{FIRSTS if m == MERGED else m}').fetchone()[0]


def first_ts(c, m: str = '') -> float | None:
    values = [_first(c, table, m) for _, table, _ in TIERS]
    values = [v for v in values if v is not None]
    return min(values) if values else None


# --- reading -----------------------------------------------------------------------------

def finest(start: float, now: float) -> tuple[int, str]:
    """(width, table) of the finest tier that still keeps data back to `start`."""
    return next((w, t) for w, t, keep in TIERS if keep is None or start >= now - keep)


def pick(start: float, end: float, now: float, filters: dict) -> tuple[int, str]:
    """(width, table) for a chart over [start, end].

    The coarsest tier that still gives about BUCKETS points, among tiers that keep data
    back to `start`. Filters decide per row (concurrency, workload, engine start), so they
    use the finest tier that has the data.
    """
    kept = [(w, t) for w, t, keep in TIERS if keep is None or start >= now - keep]
    filtered = (filters['version'] or filters['epoch'] or filters['concurrent'] is not None
                or filters['workload'] or filters['settings'])
    if filtered:
        return finest(start, now)
    fits = [(w, t) for w, t in kept if w <= (end - start) / BUCKETS]
    return fits[-1] if fits else kept[0]


# --- hardware power per minute -------------------------------------------------------------

# Series key -> query yielding (ts, v) over [?, ?). CPU sockets are summed only when all reported.
HW_SERIES = {
    'estimate_ac_w': 'SELECT ts, ac_w AS v FROM estimate WHERE ts>=? AND ts<?',
    **{key: ('SELECT ts, CASE WHEN count(watts)=count(*) THEN sum(watts) END AS v FROM powercap '
             f'WHERE ts>=? AND ts<? AND {domains} GROUP BY ts') for key, domains in readings.CPU_SERIES.items()},
}
POWER_GAP_S = 30  # readings further apart are not bridged when integrating energy
# (row width, table); coarser rows are sums of the minutes. tiers.pick chooses one by chart resolution.
HW_TABLES = ((60, 'hw_1m'), (600, 'hw_10m'), (3600, 'hw_1h'))


def minute_rows(readings, lo: int, hi: int) -> list:
    """[(minute, n, total, low, high, joules, covered seconds)] for minutes in [lo, hi) from
    ts-sorted (ts, watts) readings. Energy follows query.energy: trapezoids between consecutive
    valid readings at most POWER_GAP_S apart, split at minute boundaries."""
    minutes: dict = {}
    for ts, v in readings:
        m = math.floor(ts / 60) * 60
        if lo <= m < hi and v is not None:
            cell = minutes.setdefault(m, [0, 0.0, v, v, 0.0, 0.0])
            cell[0] += 1
            cell[1] += v
            cell[2], cell[3] = min(cell[2], v), max(cell[3], v)
    for (a, x), (b, y) in zip(readings, readings[1:]):
        if not (0 < b - a <= POWER_GAP_S and x is not None and y is not None and x >= 0 and y >= 0):
            continue
        for m in {math.floor(a / 60) * 60, math.floor(b / 60) * 60}:
            left, right = max(a, m, lo), min(b, m + 60, hi)
            if right > left and lo <= m < hi:
                at = lambda t: x + (y - x) * (t - a) / (b - a)
                cell = minutes.setdefault(m, [0, 0.0, None, None, 0.0, 0.0])
                cell[4] += (at(left) + at(right)) / 2 * (right - left)
                cell[5] += right - left
    return [(m, *cell) for m, cell in sorted(minutes.items())]


def hw_refresh(c, start: float, end: float) -> None:
    """Recompute the minutes of every hardware series that overlap [start, end)."""
    lo, hi = math.floor(start / 60) * 60, math.ceil(end / 60) * 60
    for key, sql in HW_SERIES.items():
        # One reading either side, so energy reaches across the edges.
        readings = c.execute(f'SELECT ts, v FROM ({sql}) ORDER BY ts', (lo - POWER_GAP_S, hi + POWER_GAP_S)).fetchall()
        c.execute('DELETE FROM hw_1m WHERE key=? AND ts>=? AND ts<?', (key, lo, hi))
        c.executemany('INSERT INTO hw_1m VALUES (?,?,?,?,?,?,?,?)', [(key, *row) for row in minute_rows(readings, lo, hi)])
    for width, table in HW_TABLES[1:]:
        wlo, whi = math.floor(lo / width) * width, math.ceil(hi / width) * width
        c.execute(f'DELETE FROM {table} WHERE ts>=? AND ts<?', (wlo, whi))
        c.execute(f'INSERT INTO {table} SELECT key, (ts / {width}) * {width}, sum(n), sum(total), min(low), max(high), '
                  'sum(energy), sum(covered) FROM hw_1m WHERE ts>=? AND ts<? GROUP BY 1, 2', (wlo, whi))
