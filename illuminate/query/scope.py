"""What a query covers: time spans, the model, engine starts and versions."""
from __future__ import annotations

import bisect
import json
import math
import threading
from collections import Counter

from .. import db, settings_log, tiers
from .params import BadRequest

MAX_SPANS = 300  # time spans per query: 3 x 2 x 300 bound values fit SQLite's 32766 since 3.32


# --- time spans --------------------------------------------------------------------------

def intersect(a: list, b: list) -> list:
    """The time both sorted lists of [from, to) spans cover."""
    out, i, j = [], 0, 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if lo < hi:
            out.append((lo, hi))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def span_clause(spans: list, column: str = 'ts') -> tuple[str, list]:
    """SQL that keeps rows whose `column` falls in one of the sorted [from, to) spans. Spans that touch merge
    first. SQLite refuses an expression of about 1000 ORs, so more than MAX_SPANS spans are refused."""
    merged: list = []
    for lo, hi in spans:
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    if len(merged) > MAX_SPANS:
        raise BadRequest(f'the selection has {len(merged)} separate time spans in this range (at most {MAX_SPANS}); '
                         'choose a shorter range')
    return ('(' + (' OR '.join(f'({column}>=? AND {column}<?)' for _ in merged) or '0') + ')',
            [t for span in merged for t in span])


def setting_spans(c, chosen: dict, start: float, end: float) -> list | None:
    """The time in [start, end] in which every chosen setting had its value; None without a choice."""
    if not chosen:
        return None
    result = [(-math.inf, math.inf)]
    for key, value in chosen.items():
        result = intersect(result, settings_log.spans(c, key, value, start, end))
    return result


# --- models ------------------------------------------------------------------------------

def epoch_model(epoch, first: str | None) -> str | None:
    """The model of an engine start: the part after '@', or the first model (engine.Collector.epoch_key)."""
    epoch = str(epoch)
    return epoch.split('@', 1)[1] if '@' in epoch else first


class Model:
    """The model the dashboard shows: its name, its table suffix and the other models' suffixes."""

    def __init__(self, c, wanted: str, start: float, end: float):
        suffixes = tiers.model_suffixes(c)
        self.available = sorted(suffixes)
        self.first = next((k for k, s in suffixes.items() if s == ''), None)
        if wanted and wanted not in suffixes:
            raise BadRequest('unknown model')
        if wanted:
            self.name = wanted
        elif len(self.available) <= 1:
            self.name = self.available[0] if self.available else None
        else:
            # The model with the most requests in the range: a sum over models would mix their speeds.
            counts: Counter = Counter()
            for epoch, n in c.execute('SELECT epoch, count(*) FROM requests WHERE at>=? AND at<=? GROUP BY epoch',
                                      (start, end)):
                counts[epoch_model(epoch, self.first)] += n
            self.name = max(self.available, key=lambda k: (counts[k], k == self.first), default=None)
        self.m = suffixes.get(self.name, '')
        self.others = [s for k, s in suffixes.items() if k != self.name]

    def owns(self, epoch) -> bool:
        return self.name is None or epoch_model(epoch, self.first) == self.name

    def requests_clause(self) -> tuple[str, list]:
        """SQL over `requests.epoch` that keeps this model's rows."""
        if self.name is None:
            return '1', []
        if self.name == self.first:
            return "instr(epoch, '@')=0", []
        # Everything after the first '@', as epoch_model reads it: model ids may hold '@' themselves.
        return "instr(epoch, '@')>0 AND substr(epoch, instr(epoch, '@') + 1)=?", [self.name]

    def shared_pct(self, c, table: str, width: int, start: float, end: float) -> float:
        """Share of [start, end] in which another model had working readings, from `table` rows."""
        if not self.others:
            return 0
        union = ' UNION '.join(f'SELECT ts FROM {table}{o} WHERE ts>=? AND ts<=? AND n_active>0' for o in self.others)
        n = c.execute(f'SELECT count(*) FROM ({union})', [start, end] * len(self.others)).fetchone()[0]
        return 100 * n * width / (end - start)
# --- epochs and events -------------------------------------------------------------------

# First live and request timestamps per epoch, kept between requests. Both tables only ever
# grow, so each call reads just the rows added since the last one.
_epoch_cache: dict = {}
_epoch_lock = threading.Lock()


def _scan_epochs(c, meta_after: int, requests_after: int) -> tuple[list, list]:
    return (c.execute('SELECT epoch, version, min(ts), max(ts) FROM engine_meta WHERE rowid>? GROUP BY 1, 2',
                      (meta_after,)).fetchall(),
            c.execute('SELECT epoch, min(at) FROM requests WHERE rowid>? GROUP BY 1', (requests_after,)).fetchall())


def epoch_starts(c) -> tuple[dict, dict]:
    """({(epoch, version): (first, last) live ts}, {epoch: first request time})."""
    meta_rowid = c.execute('SELECT coalesce(max(rowid), 0) FROM engine_meta').fetchone()[0]
    requests_rowid = c.execute('SELECT coalesce(max(rowid), 0) FROM requests').fetchone()[0]
    with _epoch_lock:
        cache = _epoch_cache
        if (cache.get('db') != db.current_path() or meta_rowid < cache['meta_rowid']
                or requests_rowid < cache['requests_rowid']):
            cache.clear()
            cache.update(db=db.current_path(), meta_rowid=0, requests_rowid=0, live={}, requests={})
        if (meta_rowid, requests_rowid) != (cache['meta_rowid'], cache['requests_rowid']):
            live_rows, request_rows = _scan_epochs(c, cache['meta_rowid'], cache['requests_rowid'])
            for epoch, version, first, last in live_rows:
                key = (str(epoch), version)
                old_first, old_last = cache['live'].get(key, (first, last))
                cache['live'][key] = (min(first, old_first), max(last, old_last))
            for epoch, at in request_rows:
                epoch = str(epoch)
                cache['requests'][epoch] = min(at, cache['requests'].get(epoch, at))
            cache.update(meta_rowid=meta_rowid, requests_rowid=requests_rowid)
        return dict(cache['live']), dict(cache['requests'])


def version_periods(c, labels):
    """Consecutive starts of the same version belong to one server-wide period."""
    live, requests = epoch_starts(c)
    seen = {epoch for epoch, _ in live}
    starts = {ts: labels[e] for e, ts in requests.items() if e not in seen and labels.get(e)}
    for (epoch, version), (first, _) in live.items():
        if not version or str(version).strip().lower() in ('', 'unknown'):
            version = labels.get(epoch)
        if version:
            starts[first] = str(version)
    periods = []
    for ts, version in sorted(starts.items()):
        if periods and periods[-1]['version'] == version:
            continue
        if periods:
            periods[-1]['end'] = ts
        periods.append(dict(version=version, start=ts, end=None))
    return periods[::-1]


def period_window(periods, start, now):
    """Dashboard queries include their upper bound. Leave the next version's first instant to it."""
    for period in periods:
        if period['start'] == start:
            end = period['end']
            stop = now if end is None else math.nextafter(end, -math.inf)
            if start < stop:
                return start, stop
    raise BadRequest('Version period unavailable. Choose another time range.')


def load_epochs(c, labels: dict, model: Model | None = None):
    """Returns (epochs, timeline, events).

    An epoch is one engine start (`started_at`). `timeline` holds epochs seen in live data,
    which is what samples are attributed to. Epochs seen only in request history are listed
    so they can be labeled. They claim samples (from their first request) only once labeled, because
    an unlabeled one has no version to show. With `model`, only that model's epochs count.
    """
    live_starts, request_starts = epoch_starts(c)
    if model is not None:
        live_starts = {k: v for k, v in live_starts.items() if model.owns(k[0])}
        request_starts = {e: t for e, t in request_starts.items() if model.owns(e)}
    meta = sorted(((t, e, v) for (e, v), (t, _) in live_starts.items()), key=lambda x: x[0])
    seen = {str(e) for _, e, _ in meta}
    request_only = {str(e): t for e, t in request_starts.items() if str(e) not in seen}
    first_sample = tiers.first_ts(c, model.m if model else '')
    # Plain 'unknown' is the plain tables' model's (epoch_model); another model's unknown start is not listed.
    plain = model is None or model.m == ''
    if (plain and first_sample is not None and 'unknown' not in seen and 'unknown' not in request_only
            and (not meta or first_sample < meta[0][0])):
        request_only['unknown'] = first_sample
    rows = sorted(meta + [(t, e, None) for e, t in request_only.items() if t is not None], key=lambda x: x[0])

    epochs, timeline, events = [], [], []
    for ts, epoch, version in rows:
        if isinstance(version, str) and version.strip().lower() in ('unknown', ''):
            version = None
        if version:
            provenance = 'detected'
        elif epoch in labels:
            provenance = 'user label'
        elif epoch in request_only:
            provenance = 'request history'
        else:
            provenance = 'unknown'
        info = {'ts': ts, 'epoch': epoch, 'version': str(version or labels.get(epoch) or 'unknown'),
                'provenance': provenance}
        epochs.append(info)
        if str(epoch).split('@')[0] in db.NO_EPOCH or (epoch in request_only and epoch not in labels):
            continue
        timeline.append(info)
        previous = events[-1] if events else None
        kind = ('upgrade' if previous and previous['version'] != info['version']
                else 'restart' if previous else 'first observed')
        events.append({**info, 'kind': kind})
    _attach_config_changes(c, events)
    return epochs, timeline, events


def _attach_config_changes(c, events) -> None:
    configs = {str(epoch): json.loads(data) for epoch, data in c.execute('SELECT epoch, data FROM config')}
    sources = {str(epoch): source for epoch, source in c.execute('SELECT epoch, source FROM config_sources')}
    previous = None
    for event in events:
        current = configs.get(event['epoch'])
        if current is None:
            continue
        event['config_source'] = sources.get(event['epoch'], 'source not recorded')
        if previous is not None and current != previous:
            event['config_changes'] = {k: {'before': previous.get(k), 'after': current.get(k)}
                                       for k in sorted(current.keys() | previous.keys())
                                       if current.get(k) != previous.get(k)}
            if event['kind'] == 'restart':
                event['kind'] = 'config'
        previous = current


class EpochLookup:
    def __init__(self, timeline, epochs, labels, filters):
        self.times = [e['ts'] for e in timeline]
        self.timeline = timeline
        self.unknown = {'epoch': 'unknown', 'version': labels.get('unknown', 'unknown')}
        self.versions = {e['epoch']: e['version'] for e in epochs}
        self.version, self.epoch = filters['version'], filters['epoch']

    def at(self, ts) -> dict:
        i = bisect.bisect_right(self.times, ts) - 1
        return self.timeline[i] if i >= 0 else self.unknown

    def selected(self, info: dict) -> bool:
        return ((not self.version or str(info['version']) == self.version)
                and (not self.epoch or info['epoch'] == self.epoch))

    def selected_epoch(self, epoch) -> bool:
        return self.selected({'epoch': epoch, 'version': self.versions.get(epoch, 'unknown')})

    def selected_spans(self) -> list[tuple[float, float]]:
        """[start, end) time spans whose samples belong to a selected epoch."""
        bounds = [-math.inf] + self.times + [math.inf]
        infos = [self.unknown] + self.timeline
        return [(lo, hi) for lo, hi, info in zip(bounds, bounds[1:], infos) if self.selected(info)]
