"""Speed, power and tokens per joule for each value that one setting held."""
from __future__ import annotations

from .. import settings_log, tiers
from .power import POWER_GAP_S
from .samples import EngineQuery
from .scope import Model, intersect, span_clause

MAX_COMPARE_VALUES = 20
COMPARE_FINE_S = 3 * 86400  # longer comparisons read 5 s rows: a fifth of the rows, and row means for percentiles


WORKING = 'n_active>0'
IDLE = 'n_active=0 AND n_idle>0'


def power_while(c, engine: EngineQuery, width: int, state: str, spans: list) -> tuple[float, float, float]:
    """(joules, seconds, seconds that a power meter measured) over the engine rows of `engine` in `state`. Each
    reading stands for the time since the one before it and counts for the row it falls in. Readings more than
    POWER_GAP_S apart are not bridged. `spans` are the engine query's: only the readings from the first to the
    last are read.

    `estimate` holds the wall power of every sample: the meter's reading, or the estimate when no meter was chosen.
    Only an estimate has a `board_w`, because a meter needs no assumed motherboard power."""
    if not spans:
        return 0, 0, 0
    start, end = spans[0][0], spans[-1][1]
    return c.execute(
        'SELECT coalesce(sum(watts * held), 0), coalesce(sum(held), 0), '
        'coalesce(sum(CASE WHEN board_w IS NULL THEN held END), 0) FROM '
        '(SELECT ts AS at, ac_w AS watts, board_w, ts - lag(ts) OVER (ORDER BY ts) AS held FROM estimate '
        f'WHERE ts>=? AND ts<=?) JOIN {engine.table} ON ts = CAST(at / {width} AS INTEGER) * {width} '
        f'WHERE held<=? AND watts>=0 AND ts>=? AND ts<=? AND ({engine.where}) AND {state}',
        (start - POWER_GAP_S, end + width, POWER_GAP_S, start, end, *engine.args)).fetchone()


def compare_setting(c, key: str, start, end, now, selected: list | None, filters, model: Model) -> dict:
    """One row per value that `key` had in the range: time covered, throughput, wall power while the engine worked
    and while it was idle, and output tokens per joule of the working time. `selected` (spans of the other filters,
    None: all) limits every row. Wall power is the meter's reading, or the estimate for the time without a
    meter; `working_estimated` and `idle_estimated` mark the values that hold any estimate. It is the
    whole host's, so with other models idle time leaves out their work, and each row also gives the share of its
    working time in which another model worked (`shared_pct`).

    The concurrency and workload filters select engine rows, so they limit throughput and working power. A request
    runs through several levels and workloads, so with one of them there are no tokens per joule."""
    width, table = tiers.finest(start, now)
    if end - start > COMPARE_FINE_S:
        width, table = max((width, table), (5, 'engine_5s'))
    clause, model_args = model.requests_clause()
    by_row = filters['concurrent'] is not None or bool(filters['workload'])
    others = ' UNION '.join(f'SELECT ts FROM {table}{o} WHERE {WORKING}' for o in model.others)
    idle = f'{IDLE} AND ts NOT IN ({others})' if others else IDLE
    rows = []
    total = measured = 0
    for value in settings_log.values_in(c, key, start, end)[:MAX_COMPARE_VALUES]:
        spans = intersect([(start, end)], settings_log.spans(c, key, value, start, end))
        if selected is not None:
            spans = intersect(spans, selected)
        engine = EngineQuery(c, table, width, start, end, spans, filters, model.m)
        every = EngineQuery(c, table, width, start, end, spans, {**filters, 'concurrent': None, 'workload': ''}, model.m)
        speed = engine.throughput().get(None, {'decode': {'n': 0}, 'prefill': {'n': 0}})
        joules, powered, metered = power_while(c, engine, width, WORKING, spans)
        idle_joules, idle_powered, idle_metered = power_while(c, every, width, idle, spans)
        total += powered + idle_powered
        measured += metered + idle_metered
        at_sql, at_args = span_clause(spans, 'at')
        out = c.execute(f'SELECT coalesce(sum(out), 0) FROM requests WHERE {clause} AND {at_sql}',
                        (*model_args, *at_args)).fetchone()[0]
        seconds = sum(hi - lo for lo, hi in spans)
        worked = engine.count(WORKING)
        rows.append({'value': value, 'seconds': seconds, 'working_seconds': min(seconds, worked * width), **speed,
                     'working_watts': joules / powered if powered else None,
                     'idle_watts': idle_joules / idle_powered if idle_powered else None,
                     'working_estimated': metered < powered, 'idle_estimated': idle_metered < idle_powered,
                     'kwh': joules / 3.6e6 if joules else None, 'out_tokens': out,
                     'tokens_per_joule': out / joules if joules and not by_row else None,
                     'shared_pct': 100 * engine.count(f'{WORKING} AND ts IN ({others})') / worked
                     if others and worked else None})
    source = 'estimate' if not measured else 'meter' if measured == total else 'mixed'
    return {'key': key, 'power_source': source, 'rows': rows}
