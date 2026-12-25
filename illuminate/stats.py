"""Pure numeric helpers: summaries and per-request workload context."""
from __future__ import annotations

import math


def is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def summarize(values, trim: float = 0.0) -> dict:
    """Mean, nearest-rank percentiles and max. `trim` drops that fraction from each end."""
    return summarize_sorted(sorted(v for v in values if is_number(v)), trim)


def summarize_sorted(a: list, trim: float = 0.0) -> dict:
    """summarize() for an already sorted list of numbers (for example from SQL ORDER BY)."""
    cut = int(len(a) * trim)
    if cut:
        a = a[cut:len(a) - cut]
    n = len(a)
    if not n:
        return {'n': 0}
    return {'n': n, 'mean': sum(a) / n, 'p50': a[int((n - 1) * .5)], 'p95': a[int((n - 1) * .95)],
            'p99': a[int((n - 1) * .99)], 'max': a[-1]}


EMPTY_CONTEXT = {'concurrency_mean': None, 'concurrency_peak': None,
                 'mixed_fraction': None}


def request_context(start, end, samples, max_gap: float = 10) -> dict:
    """Time-weighted engine workload while one request was alive.

    `samples` is a ts-sorted list of (ts, {'running', 'decode', 'prefill'}). Each sample
    holds until the next one, or for at most `max_gap` seconds.

    A sample is mixed when the engine decoded and prefilled with two or more requests running. A
    step that mixes needs one request's prompt and another's output, so a second with one request
    is never mixed: its own prefill and decode only share the second, in turn. `prefill` is the
    scheduler's rate, reported every sample; `prefillRate` appears only when a prefill ends.

    `running` counts at least 1: the request runs for the whole span (callers start it at admission),
    but a once-a-second snapshot at either edge can be taken before or after the engine counted it.
    """
    if start is None or end <= start:
        return dict(EMPTY_CONTEXT)
    accum: dict = {}
    weights: dict = {}
    peak = None
    for i, (ts, row) in enumerate(samples):
        next_ts = samples[i + 1][0] if i + 1 < len(samples) else end
        duration = max(0, min(end, next_ts, ts + max_gap) - max(start, ts))
        if not duration:
            continue
        dec, pf, run = row.get('decode'), row.get('prefill'), row.get('running')
        run = max(run, 1) if is_number(run) else run
        known = is_number(dec) and is_number(pf) and is_number(run)
        values = {'concurrency_mean': run,
                  'mixed_fraction': int(run >= 2 and dec > 0 and pf > 0) if known else None}
        for key, value in values.items():
            if is_number(value):
                accum[key] = accum.get(key, 0) + value * duration
                weights[key] = weights.get(key, 0) + duration
        if is_number(run):
            peak = run if peak is None else max(peak, run)
    result = {'concurrency_peak': peak}
    for key in ('concurrency_mean', 'mixed_fraction'):
        result[key] = accum[key] / weights[key] if weights.get(key) else None
    return result
