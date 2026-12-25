"""Engine samples: chart buckets and statistics over the sample tiers."""
from __future__ import annotations

import math
from collections import defaultdict

from .. import tiers
from ..stats import summarize_sorted
from .scope import EpochLookup, span_clause

BUCKETS = 700
ENGINE_CHARTS = {
    'Overview': ('decode', 'prefillRate', 'waiting'),
    'Performance': ('decode', 'prefill', 'prefillRate', 'step', 'stepBest', 'tokStep', 'accept', 'running',
                    'waiting', 'preempted'),
    'Memory': ('kvTokKept', 'kvTokCap', 'kvTokUsed', 'expHit', 'expIn', 'expOut', 'dropHit', 'dropHost', 'dropVram',
               'dropToHost', 'snapRet', 'snapTtl', 'snapFull', 'lkStream'),
}
# Charts that get the running-requests overlay.
RUNNING_OVERLAY = ('decode', 'prefillRate', 'waiting')
LINK_KEYS = ('lkUp', 'lkDn', 'lkAr')  # the engine's byte rates between host and GPUs, and between GPUs


# --- buckets -----------------------------------------------------------------------------

class Buckets:
    def __init__(self, start: float, end: float, step: int = 1):
        """About BUCKETS buckets, each a whole multiple of `step` (the sample tier's row width),
        so every tier row falls into exactly one bucket."""
        self.step = step
        self.width = max(step, math.floor((end - start) / BUCKETS / step) * step)
        self.start = math.floor(start / step) * step
        self.gap = max(15.0, 4 * self.width)
        self.cells: dict = defaultdict(dict)       # key -> bucket -> [n, sum, min, max]
        self.observed: dict = defaultdict(set)     # source -> buckets where it reported
        self.sources: dict = {}                    # key -> source

    def mark(self, source: str, i: int) -> int:
        """Bucket i has rows from `source`, so its metrics break their line where they lack a value."""
        self.observed[source].add(i)
        return i

    def add_group(self, source: str, key: str, i: int, group) -> None:
        """Merge [n, sum, min, max] into bucket i. Callers record statistics themselves."""
        self.sources[key] = source
        cell = self.cells[key].get(i)
        if cell is None:
            self.cells[key][i] = list(group)
        else:
            cell[0] += group[0]
            cell[1] += group[1]
            cell[2] = min(cell[2], group[2])
            cell[3] = max(cell[3], group[3])

    def series(self, key: str) -> list:
        cells = self.cells.get(key, {})
        # 4 significant digits of the series peak: far below what a chart can show, and short JSON.
        peak = max((max(abs(c[2]), abs(c[3])) for c in cells.values()), default=0)
        digits = 3 - math.floor(math.log10(peak)) if peak else 4
        r = (lambda v: round(v, digits)) if digits > 0 else (lambda v: int(round(v, digits)))
        points: list = []
        last = None  # bucket index of the previous point
        start, width, max_skip = self.start + .5 * self.width, self.width, self.gap / self.width
        for i in sorted(self.observed[self.sources.get(key, '')] | cells.keys()):
            cell = cells.get(i)
            if cell is None:
                if points and points[-1] is not None:
                    points.append(None)
                last = None
                continue
            if last is not None and i - last > max_skip and points[-1] is not None:
                points.append(None)
            points.append([start + i * width, r(cell[1] / cell[0]), r(cell[2]), r(cell[3])])
            last = i
        if points and points[-1] is None:
            points.pop()
        return points

    def charts(self, keys, stats: dict) -> dict:
        return {k: {'points': self.series(k), 'stats': stats.get(k, {'n': 0})} for k in keys}


# --- engine samples ----------------------------------------------------------------------

def engine_keys(c, tab: str, table: str, start: float, end: float, m: str = '') -> tuple:
    if tab in ENGINE_CHARTS:
        keys = ENGINE_CHARTS[tab]
        return keys + (('running',) if tab != 'Memory' and 'running' not in keys else ())
    if tab == 'Hardware':
        # Only the link rates that have a value in the range. The cards' own sensors (sensor_groups) replace
        # the engine's per-GPU fields.
        names = [k for k in tiers.fields(c, m) if k in LINK_KEYS]
        counts = c.execute(f'SELECT {", ".join(f"count({_q(k)})" for k in names) or "count(*)"} FROM {table}{m} '
                           'WHERE ts>=? AND ts<=?', (start, end)).fetchone()
        present = {k for k, n in zip(names, counts) if n}
        return tuple(k for k in LINK_KEYS if k in present)
    if tab == 'Analysis':
        return ('decode', 'prefillRate', 'running')
    return ()


def _q(column: str) -> str:
    """Quoted column name. Names come from tiers.FIELD-checked engine fields plus fixed suffixes."""
    return f'"{column}"'


class EngineQuery:
    """SQL over one sample tier with the dashboard filters applied per row.

    Bucket means and peaks are exact: rows carry each field's mean, peak and reading count.
    Percentiles come from the rows' means, so they are approximate for 5 s and 1 min rows.
    """

    def __init__(self, c, table: str, width: int, start: float, end: float, spans: list | None, filters,
                 m: str = ''):
        """`table` is the tier, `spans` the selected time (None: all, see selected_spans), `m` the model's table
        suffix."""
        self.c, self.table, self.start, self.end, self.m = c, table + m, start, end, m
        self.source = 'engine'  # the Buckets source of this table's rows (see Buckets.mark)
        self.columns = tiers.columns(c, self.table)
        self.gate = filters['mode'] != 'all'
        self.trim = .05 if filters['mode'] == 'trimmed' else 0.0
        self.approximate = width > 1
        # Throughput percentiles over coarse rows come from per-second histograms instead of row
        # means. Filters already use 1 s rows (or 5 s rows past 30 days), so they keep the row path.
        self.histograms = width > 1 and not (spans is not None or filters['workload']
                                             or filters['concurrent'] is not None)
        self.mix = tiers.MIX[table] + m
        self.where, self.args, self.mix_where, self.mix_args = self._selection(spans, filters)

    def col(self, name: str) -> str:
        return _q(name) if name in self.columns else 'NULL'

    def value(self, key: str) -> tuple[str, str, str]:
        """SQL for (mean, weight, peak) of `key` per row. "Active" mode uses the working-only mean.

        Request counts use each row's peak, so every value is a whole number.
        """
        if key in tiers.PEAK_KEYS:
            peak = self.col(key + '__max')
            return peak, 'n', peak
        if self.gate and key in tiers.ON_KEYS:
            return self.col(key + '__on'), self.col(key + '__non'), self.col(key + '__max')
        weight = tiers.weight(key) if key + '__n' in self.columns else 'n'
        return self.col(key), weight, self.col(key + '__max')

    def _selection(self, spans: list | None, filters) -> tuple[str, list, str, list]:
        """WHERE clauses and arguments for the engine rows and for the mix rows."""
        parts, args, mix_parts, mix_args = [], [], [], []
        if spans is not None:
            clause, span_args = span_clause(spans)
            parts.append(clause)
            mix_parts.append(clause)
            args += span_args
            mix_args += span_args
        if filters['concurrent'] is not None:
            parts.append(f'{self.col("running__max")}=?')  # a row counts at its peak running count
            mix_parts.append('running=?')
            args.append(filters['concurrent'])
            mix_args.append(filters['concurrent'])
        if filters['workload']:
            dec = f'coalesce({self.col("decode__non")}, 0)>0'
            pf = f'coalesce({self.col("prefillRate__non")}, 0)>0'
            parts.append({'decode': f'{dec} AND NOT {pf}', 'mixed': f'{dec} AND {pf}',
                          'prefill': f'{pf} AND NOT {dec}'}[filters['workload']])
            mix_parts.append('workload=?')
            mix_args.append({'decode': tiers.DECODE, 'prefill': tiers.PREFILL, 'mixed': tiers.MIXED}[filters['workload']])
        return ' AND '.join(parts) or '1', args, ' AND '.join(mix_parts) or '1', mix_args

    def _rows(self, columns: str, extra: str = ''):
        return self.c.execute(f'SELECT {columns} FROM {self.table} WHERE ts>=? AND ts<=? AND ({self.where}) {extra}',
                              (self.start, self.end, *self.args))

    def count(self, condition: str) -> int:
        return self._rows('count(*)', f'AND {condition}').fetchone()[0]

    def summary(self, values: list, n, total, peak, trim: float | None = None) -> dict:
        """Statistics with exact n, mean and peak (reading count, weighted sum, peak from SQL)
        and percentiles from `values`, the sorted row means."""
        trim = self.trim if trim is None else trim
        if not values:
            return {'n': 0}
        result = summarize_sorted(values, trim)
        if not trim:
            result.update(n=n, mean=total / n, max=values[-1] if peak is None else peak)
        if self.approximate or trim:
            result['approximate'] = True
        return result

    def summary_of(self, triples, trim: float | None = None) -> dict:
        """summary() from per-row (mean, weight, peak) tuples."""
        return self.summary(sorted(v for v, _, _ in triples), sum(w for _, w, _ in triples),
                            sum(v * w for v, w, _ in triples), max((p for _, _, p in triples if p is not None), default=None),
                            trim)

    def charts(self, buckets: Buckets, keys) -> dict:
        """Fill bucket cells for `keys` and return their statistics.

        Every bucket with rows is marked as observed, so a filtered-out or missing metric
        breaks its line instead of bridging the gap.
        """
        cells = []
        for k in keys:
            v, w, p = self.value(k)
            n = f'sum(CASE WHEN _sel AND {v} IS NOT NULL THEN {w} END)'
            peak = f'max(CASE WHEN _sel AND {v} IS NOT NULL THEN {p} END)'
            # A request count's bucket value is its peak: total = peak * n makes the bucket mean the peak.
            total = f'{peak} * {n}' if k in tiers.PEAK_KEYS else f'sum(CASE WHEN _sel THEN {v} * {w} END)'
            cells += [n, total, f'min(CASE WHEN _sel THEN {v} END)', peak]
        sql = (f'SELECT _b, {", ".join(cells)} FROM (SELECT CAST((ts - ?) / ? AS INTEGER) AS _b, ({self.where}) AS _sel, * '
               f'FROM {self.table} WHERE ts>=? AND ts<=?) GROUP BY _b')
        for row in self.c.execute(sql, (buckets.start, buckets.width, *self.args, self.start, self.end)):
            i = buckets.mark(self.source, row[0])
            for j, k in enumerate(keys):
                n, total, low, high = row[1 + 4 * j:5 + 4 * j]
                if n:
                    buckets.add_group(self.source, k, i, [n, total, low, high])
        totals = []
        for k in keys:
            v, w, p = self.value(k)
            totals += [f'sum(CASE WHEN {v} IS NOT NULL THEN {w} END)', f'sum({v} * {w})',
                       f'max(CASE WHEN {v} IS NOT NULL THEN {p} END)']
        sums = self._rows(', '.join(totals)).fetchone()
        exact = {k: k + '__on' if self.gate else k for k in keys if self.histograms and k in tiers.ON_KEYS}
        counts = tiers.hist_counts(self.c, list(exact.values()), self.start, self.end, self.m) if exact else {}
        rest = [k for k in keys if k not in exact]
        columns = dict(zip(rest, zip(*self._rows(', '.join(self.value(k)[0] for k in rest)).fetchall()))) if rest else {}
        result = {}
        for j, k in enumerate(keys):
            if k in exact:
                result[k] = self.hist_summary(counts[exact[k]], *sums[3 * j:3 * j + 3])
            else:
                result[k] = self.summary(sorted(x for x in columns.get(k, ()) if x is not None), *sums[3 * j:3 * j + 3])
        return result

    def hist_summary(self, counts, n, total, peak, trim: float | None = None) -> dict:
        """summary() with percentiles from per-second histograms: within 0.5% of the exact values."""
        trim = self.trim if trim is None else trim
        result = tiers.hist_summary(counts, trim)
        if result['n'] and not trim:
            result.update(n=n, mean=total / n, max=peak)
        if result['n'] and trim:
            result['approximate'] = True
        return result

    def activity(self) -> dict:
        active, idle, total = self._rows('sum(n_active), sum(n_idle), sum(n)').fetchone()
        counts = (active or 0, idle or 0, (total or 0) - (active or 0) - (idle or 0))
        return {name: (100 * n / total if total else None)
                for name, n in zip(('active_pct', 'idle_pct', 'unknown_pct'), counts)}

    def _working(self, columns: str, extra: str = ''):
        dn, pn = self.col('decode__non'), self.col('prefillRate__non')
        return self._rows(columns, f'AND (coalesce({dn}, 0)>0 OR coalesce({pn}, 0)>0) {extra}')

    # (output name, workload, metric) for each column group of the concurrency table.
    CONCURRENCY_COLUMNS = (('decode', tiers.DECODE, 'decode'), ('prefill', tiers.PREFILL, 'prefill'),
                           ('mixed_decode', tiers.MIXED, 'decode'), ('mixed_prefill', tiers.MIXED, 'prefill'))

    def concurrency(self) -> list:
        """Decode and prefill throughput per whole running count, for pure decode, pure prefill and mixed
        readings. Lists every level from 1 to the highest seen, so empty levels show as gaps. Readings at 0
        running (the engine counted a request out before its last step was recorded) are left out."""
        # One scan, grouped and sorted in Python: twice as fast as SQL GROUP BY plus ORDER BY scans.
        rows: dict = defaultdict(list)
        for running, workload, n, decode, decode_max, prefill, prefill_max in self.c.execute(
                f'SELECT running, workload, n, decode, decode_max, prefill, prefill_max FROM {self.mix} '
                f'WHERE ts>=? AND ts<=? AND ({self.mix_where})', (self.start, self.end, *self.mix_args)):
            if running < 1:
                continue
            if decode is not None:
                rows[running, workload, 'decode'].append((decode, n, decode_max))
            if prefill is not None:
                rows[running, workload, 'prefill'].append((prefill, n, prefill_max))
        totals = {key: (sum(n for _, n, _ in r), sum(v * n for v, n, _ in r), max(p for _, _, p in r))
                  for key, r in rows.items()}
        levels = {running for running, _, _ in rows}
        if not levels:
            return []
        if self.histograms:
            names = {key: 'mix:{}:{}:{}'.format(*key) for key in rows}
            counts = tiers.hist_counts(self.c, list(names.values()), self.start, self.end, self.m)
        else:
            values = {key: sorted(v for v, _, _ in r) for key, r in rows.items()}

        def cell(level, workload, metric):
            key = (level, workload, metric)
            if key not in rows:
                return {'n': 0}
            if self.histograms:
                return self.hist_summary(counts[names[key]], *totals[key], 0)
            return self.summary(values[key], *totals[key], 0)
        return [{'running': level, **{name: cell(level, workload, metric)
                                      for name, workload, metric in self.CONCURRENCY_COLUMNS}}
                for level in sorted(levels | set(range(1, max(levels) + 1)))]

    def throughput(self, group=lambda ts: None) -> dict:
        """{group(ts): {'decode', 'prefill'}} statistics of the working rows, untrimmed."""
        names = [self.col(f'{k}{s}') for k in ('decode', 'prefillRate') for s in ('__on', '__non', '__max')]
        groups: dict = defaultdict(lambda: ([], []))
        for ts, *r in self._working('ts, ' + ', '.join(names)):
            decode, prefill = groups[group(ts)]
            if r[1]:
                decode.append(r[0:3])
            if r[4]:
                prefill.append(r[3:6])
        return {v: {'decode': self.summary_of(d, 0), 'prefill': self.summary_of(p, 0)} for v, (d, p) in groups.items()}

    def by_version(self, epochs: EpochLookup) -> dict:
        return self.throughput(lambda ts: epochs.at(ts)['version'])
