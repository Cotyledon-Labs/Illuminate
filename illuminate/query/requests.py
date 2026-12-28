"""Finished requests and scheduler step counts."""
from __future__ import annotations

import bisect
import math

from .. import db, state, tiers
from ..stats import is_number, request_context, summarize_sorted
from .params import REQUEST_SORTS, WAIT_SQL
from .samples import _q
from .scope import EpochLookup, Model, epoch_model, epoch_starts, intersect, span_clause

TTFT_EDGES = (0.1, 0.2, 0.5, 1, 2, 5, 10, 30)  # upper edges of the first-token histogram bars; the last bar is the rest
REQUEST_STATS = db.REQUEST_STATS


def first_token_running(ttft, wait):
    """Seconds from admission to the first token, or None when either value is unknown."""
    return ttft - wait if ttft is not None and wait is not None and 0 <= wait <= ttft else None


# --- requests and scheduler --------------------------------------------------------------

def request_lifetime(c, epoch, rid, at):
    """(start, admitted) for this finished request; either can be None.

    start is the earliest observed arrival and admitted when it left the queue. Request ids can
    repeat within an epoch, so only observations after the previous finish with the same id count.
    """
    previous_at = c.execute('SELECT max(at) FROM requests WHERE epoch=? AND id=? AND at<?',
                            (epoch, rid, at)).fetchone()[0]
    floor = previous_at if previous_at is not None else -1
    args = (epoch, rid, floor, at)
    start = c.execute('SELECT min(start) FROM observations WHERE epoch=? AND id=? AND ts>? AND ts<=?',
                      args).fetchone()[0]
    if start is None or start >= at or (previous_at is not None and start <= previous_at):
        return None, None
    wait = c.execute('SELECT min(wait_s) FROM request_waits WHERE epoch=? AND id=? AND ts>? AND ts<=?',
                     args).fetchone()[0]
    # The wait comes from the engine's clock, so start + wait never falls before the arrival.
    return start, start + wait if wait is not None and start + wait < at else None


def workload_samples(c, start, end, m: str = ''):
    """1-second rows that overlap one request's lifetime: the last one at or before start, then up to end."""
    have = tiers.columns(c, 'engine_1s' + m)
    names = ('running', 'decode', 'prefill')
    columns = ('running__max', 'decode', 'prefill')  # running is a request count: each second's peak
    first = c.execute(f'SELECT max(ts) FROM engine_1s{m} WHERE ts<=?', (start,)).fetchone()[0]
    rows = c.execute(f'SELECT ts, {", ".join(_q(k) if k in have else "NULL" for k in columns)} FROM engine_1s{m} '
                     'WHERE ts>=? AND ts<? ORDER BY ts', (first if first is not None else start, end))
    return [(ts, dict(zip(names, values))) for ts, *values in rows]


def request_scope(c, start, end, epochs, model, chosen):
    clause, model_args = model.requests_clause() if model else ('1', [])
    where, args = f'at>=? AND at<=? AND {clause}', [start, end, *model_args]
    if epochs.version or epochs.epoch:
        selected = [e for e in epoch_starts(c)[1] if epochs.selected_epoch(e)]
        where += f' AND epoch IN ({",".join("?" * len(selected))})'
        args += selected
    if chosen is not None:
        span_sql, span_args = span_clause(chosen, 'at')
        where += f' AND {span_sql}'
        args += span_args
    return where, args


# Radiance reports pf = fresh / prefill_s, rounded to four significant digits.
# The first token time includes the queue wait. IDs can repeat across finishes.
FRESH_SQL = """CASE WHEN cached IS NULL AND prompt>0 AND pf>0 AND ttft>0 THEN
    round(pf * (ttft - (SELECT min(wait_s) FROM request_waits w
        WHERE w.epoch=r.epoch AND w.id=r.id AND w.ts<=r.at AND w.wait_s>=0 AND w.wait_s<r.ttft
        AND w.ts>coalesce((SELECT max(p.at) FROM requests p
                           WHERE p.epoch=r.epoch AND p.id=r.id AND p.at<r.at), -1)))) END"""


def token_usage(c, start, end, epochs, model, chosen, detail):
    """Group Tokens by minute so the browser can apply local clock boundaries."""
    where, args = request_scope(c, start, end, epochs, model, chosen)
    group = 'epoch, model, CAST(at / 60 AS INTEGER)' if detail else 'NULL, NULL, NULL'
    estimate = detail and state.servers.get(db.current_server(), {}).get('type', 'radiance') == 'radiance'
    # LIMIT -1 keeps SQLite from evaluating the wait subquery once for each sum.
    sql = f"""SELECT {group}, count(*), sum(CASE WHEN prompt>=0 THEN prompt ELSE 0 END),
              sum(CASE WHEN out>=0 THEN out ELSE 0 END),
              sum(CASE WHEN cached BETWEEN 0 AND prompt THEN cached ELSE 0 END),
              sum(CASE WHEN cached BETWEEN 0 AND prompt THEN 0 WHEN prompt>0 THEN prompt ELSE 0 END),
              sum(CASE WHEN prompt>=0 AND out>=0 THEN 0 ELSE 1 END),
              sum(CASE WHEN fresh BETWEEN 1 AND prompt THEN prompt-fresh ELSE 0 END),
              sum(CASE WHEN fresh BETWEEN 1 AND prompt THEN prompt ELSE 0 END)
              FROM (SELECT epoch, model, at, prompt, out, cached, {FRESH_SQL if estimate else 'NULL'} AS fresh
                    FROM requests r WHERE {where} LIMIT -1)"""
    fields = ('count', 'input', 'output', 'cached', 'unknown', 'missing', 'estimated', 'estimated_input', 'rate_input')
    totals = dict.fromkeys(fields, 0)
    models, minutes = {}, {}
    first = tiers.plain_model(c)
    rates = {}
    if estimate:
        for key, suffix in (tiers.model_suffixes(c) or {None: ''}).items():
            table = 'engine_1m' + suffix
            if 'hit' in tiers.columns(c, table):
                rates[key] = table
    for epoch, name, minute, *values in c.execute(sql + (' GROUP BY 1, 2, 3' if detail else ''), args):
        counts = {key: int(value or 0) for key, value in zip(fields, [*values, 0])}
        targets = [totals]
        if detail:
            name = name or epoch_model(epoch, first)
            # 'hit' is the engine's cumulative prefix hit ratio sampled in this minute.
            # Use it only for input still missing a split after the timing estimate.
            remaining = counts['unknown'] - counts['estimated_input']
            if remaining and name in rates:
                rate = c.execute(f'SELECT hit FROM {rates[name]} WHERE ts=? AND hit BETWEEN 0 AND 1',
                                 (minute * 60,)).fetchone()
                if rate:
                    counts['estimated'] += round(rate[0] * remaining)
                    counts['rate_input'] = remaining
                    counts['estimated_input'] += remaining
            counts['unknown'] -= counts['estimated_input']
            counts['cached'] += counts['estimated']
            targets.append(models.setdefault(name or 'Unknown model', dict.fromkeys(fields, 0)))
            minutes[minute] = minutes.get(minute, 0) + counts['output']
        for target in targets:
            for key, value in counts.items():
                target[key] += value
    return dict(totals, models=models, minutes=minutes)


def load_requests(c, start, end, epochs: EpochLookup, model: Model, chosen: list | None, paging: dict,
                  plot_max: int, *, in_period=False) -> dict:
    """Finished requests in scope, with the table page selected by parse_request_paging."""
    where, args = request_scope(c, start, end, epochs, model, chosen)
    # The plots and the statistics read the number columns of the newest `plot_max` requests: (context, speed,
    # first token) points and a first-token histogram. Without a chosen version or engine start they stop at the
    # current engine version: older ones ran another engine. Only the count covers the whole range.
    plot_where, plot_args, version = where, list(args), epochs.version
    if not (in_period or epochs.version or epochs.epoch) and epochs.timeline:
        version = epochs.timeline[-1]['version']
        current = [e for e in epoch_starts(c)[1] if epochs.versions.get(e) == version]
        plot_where += f' AND epoch IN ({",".join("?" * len(current))})'
        plot_args += current
    plotted = c.execute(f'SELECT {", ".join(REQUEST_STATS)}, {WAIT_SQL} FROM requests WHERE {plot_where} '
                        f'ORDER BY at DESC LIMIT ?', (*plot_args, plot_max)).fetchall()
    stats = {'count': c.execute(f'SELECT count(*) FROM requests WHERE {where}', args).fetchone()[0]}
    for k, values in zip(REQUEST_STATS, zip(*plotted) if plotted else [()] * len(REQUEST_STATS)):
        stats[k] = summarize_sorted(sorted(v for v in values if v is not None))
    stats['wait'] = summarize_sorted(sorted(row[-1] for row in plotted if row[-1] is not None))
    # The plots show the time from admission, so a request stuck behind full slots does not look slow. It needs the
    # wait: a request no poll saw running has none, so it shows uncolored and is left out of the bars.
    running = [first_token_running(row[0], row[-1]) for row in plotted]
    stats['ttft_run'] = summarize_sorted(sorted(v for v in running if v is not None))
    points = [[row[3], row[1], run] for row, run in zip(plotted, running) if row[3] is not None and row[1] is not None]
    ttft_counts = [0] * (len(TTFT_EDGES) + 1)
    for run in running:
        if run is not None:
            ttft_counts[bisect.bisect_right(TTFT_EDGES, run)] += 1
    # The table: one page, in the chosen order, of the requests whose id holds the filter text.
    listed, listed_args = where, list(args)
    if paging['id']:
        listed += ' AND instr(id, ?)>0'
        listed_args.append(paging['id'])
    total = c.execute(f'SELECT count(*) FROM requests WHERE {listed}', listed_args).fetchone()[0]
    pages = max(1, math.ceil(total / paging['size']))
    page = min(paging['page'], pages - 1)
    column = REQUEST_SORTS[paging['sort']]
    direction = 'DESC' if paging['desc'] else 'ASC'
    # `at` and `id` always have a value: sorting by them alone lets the (at, epoch) index do the work.
    if paging['sort'] == 'at':
        order = f'at {direction}'
    elif paging['sort'] == 'id':
        # By number, then by length for "<slot>-<count>", so 999 comes before 1000 and 0-9 before 0-12.
        order = f'CAST(id AS INTEGER) {direction}, length(id) {direction}, id {direction}, at DESC'
    else:
        order = f'{column} IS NULL, {column} {direction}, at DESC'
    shown = c.execute(f'SELECT epoch, id, at, {", ".join(db.REQUEST_NUMBERS)}, {WAIT_SQL} FROM requests WHERE {listed} '
                      f'ORDER BY {order} LIMIT ? OFFSET ?', (*listed_args, paging['size'], page * paging['size'])).fetchall()
    result = []
    for epoch, rid, at, *numbers, wait in shown:
        row = {'id': str(rid), 'at': at, **{k: v for k, v in zip(db.REQUEST_NUMBERS, numbers) if v is not None}}
        if wait is not None:
            row['wait'] = wait
        if (run := first_token_running(row.get('ttft'), wait)) is not None:
            row['ttft_run'] = run
        start, admitted = request_lifetime(c, epoch, rid, at)
        if start is None:
            row['start_source'] = 'unavailable'
        else:
            # From admission when known: queue time is not time spent running alongside others.
            begin = admitted if admitted is not None else start
            ctx = request_context(begin, at, workload_samples(c, begin, at, model.m))
            row.update(concurrency_mean=ctx['concurrency_mean'], concurrency_peak=ctx['concurrency_peak'],
                       mixed_pct=None if ctx['mixed_fraction'] is None else 100 * ctx['mixed_fraction'],
                       start_source='admission' if admitted is not None else 'active request age estimate')
        result.append(row)
    return {'requests': result, 'request_stats': stats, 'request_points': points,
            'request_plot': {'max': plot_max, 'version': version, 'count': len(plotted)},
            'request_ttft_counts': ttft_counts, 'request_page': {'page': page, 'pages': pages, 'size': paging['size'],
                                                                  'total': total}}


def scheduler_deltas(c, start, end, epochs: EpochLookup, model: Model, chosen: list | None) -> dict:
    """Step-counter growth per engine epoch of `model` over the window (counters reset on restart). With
    `chosen` (setting_spans), the sum of the growth inside each span."""
    counters = ('steps_decode', 'steps_mixed', 'steps_prefill', 'steps_held')
    bounds: dict = {}
    for (epoch, _), (first, last) in epoch_starts(c)[0].items():
        lo, hi = bounds.get(epoch, (first, last))
        bounds[epoch] = (min(lo, first), max(hi, last))
    result = {}
    for epoch, (first, last) in bounds.items():
        if last < start or first > end or not epochs.selected_epoch(epoch) or not model.owns(epoch):
            continue
        # [from, to) pieces; nextafter keeps the row at min(end, last).
        pieces = intersect([(max(start, first), math.nextafter(min(end, last), math.inf))],
                           [(-math.inf, math.inf)] if chosen is None else chosen)
        totals, seen = {}, False
        for lo, hi in pieces:
            # An epoch's rows are contiguous in time, so walking ts stops at the first match (+epoch keeps
            # SQLite on the ts index instead of the epoch index, which would sort every row of the epoch).
            # + also stops the type conversion, so the inner query turns the text into the stored value.
            a, b = (c.execute(f'SELECT {", ".join(counters)} FROM engine_meta WHERE ts>=? AND ts<? AND +epoch=(SELECT epoch FROM engine_meta WHERE epoch=? LIMIT 1) '
                              f'ORDER BY ts {order} LIMIT 1', (lo, hi, epoch)).fetchone()
                    for order in ('ASC', 'DESC'))
            if a is None:  # the epoch has no rows inside this piece, only around it
                continue
            seen = True
            for k, x, y in zip(counters, a, b):
                if is_number(x) and is_number(y) and y >= x:
                    totals[k] = totals.get(k, 0) + y - x
        if seen:
            result[epoch] = totals
    return result
