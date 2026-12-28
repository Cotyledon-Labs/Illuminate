"""Hardware and power: watts, energy, cost and GPU sensors."""
from __future__ import annotations

import math

from .. import readings, db, sensors, tiers
from ..hardware import gpusensors
from ..stats import summarize_sorted
from .samples import Buckets, EngineQuery, _q

POWER_GAP_S = 30


# --- hardware and power ------------------------------------------------------------------

def add_series(c, buckets: Buckets, source: str, key: str, rows_sql: str, args, trim: float) -> dict:
    """Bucket a query that yields (ts, v) rows in SQL; returns the statistics of v."""
    for i, n, total, low, high in c.execute(
            f'SELECT CAST((ts - ?) / ? AS INTEGER), count(v), sum(v), min(v), max(v) FROM ({rows_sql}) GROUP BY 1',
            (buckets.start, buckets.width, *args)):
        buckets.mark(source, i)
        if n:
            buckets.add_group(source, key, i, [n, total, low, high])
    values = [v for (v,) in c.execute(f'SELECT v FROM ({rows_sql}) WHERE v IS NOT NULL ORDER BY v', args)]
    return summarize_sorted(values, trim)


def minute_series(c, buckets: Buckets, source: str, key: str, hw_key: str, start, end, trim: float) -> dict:
    """add_series() from the hardware rows as wide as the chart's sample tier: exact n, mean and
    peak; percentiles from row means."""
    table = dict(tiers.HW_TABLES)[buckets.step]
    means, n, total, peak = [], 0, 0.0, None
    for ts, rn, rtotal, low, high in c.execute(f'SELECT ts, n, total, low, high FROM {table} WHERE key=? AND ts>=? AND ts<?',
                                               (hw_key, buckets.start, end)):
        # Every stored row has readings: a 30 s energy gap cannot span a minute without one.
        i = buckets.mark(source, int((ts - buckets.start) // buckets.width))
        buckets.add_group(source, key, i, [rn, rtotal, low, high])
        means.append(rtotal / rn)
        n, total, peak = n + rn, total + rtotal, high if peak is None else max(peak, high)
    if not means:
        return {'n': 0}
    result = summarize_sorted(sorted(means), trim)
    if not trim:
        result.update(n=n, mean=total / n, max=peak)
    result['approximate'] = True
    return result


def minute_energy(c, hw_key: str, start, end, rate) -> dict:
    """_energy() from hw_1m, also for wider charts: a sum over minutes is cheap in SQL.
    Whole minutes: the first and last can reach up to a minute outside the range."""
    joules, covered = c.execute('SELECT sum(energy), sum(covered) FROM hw_1m WHERE key=? AND ts>=? AND ts<?',
                                (hw_key, math.floor(start / 60) * 60, end)).fetchone()
    return _energy_result((joules or 0) / 3600000, covered or 0, start, end, rate)


def aggregate_powercap(c, buckets: Buckets, start, end, trim, stats: dict, minutes: bool = False) -> None:
    """CPU package watts are summed across sockets per sample (only when every socket reported); core likewise."""
    for key, domain in readings.CPU_SERIES.items():
        if minutes:
            stats[key] = minute_series(c, buckets, 'powercap', key, key, start, end, trim)
            continue
        rows = ('SELECT ts, CASE WHEN count(watts)=count(*) THEN sum(watts) END AS v FROM powercap '
                f'WHERE ts>=? AND ts<=? AND {domain} GROUP BY ts')
        stats[key] = add_series(c, buckets, 'powercap', key, rows, (start, end), trim)


def energy(c, table: str, column: str, start: float, end: float, max_gap: float = POWER_GAP_S) -> tuple[float, float]:
    """Trapezoid integral of `column` watts over [start, end] in kWh, and the seconds it covers.

    Consecutive readings more than `max_gap` apart, or with a missing or negative value, are
    not bridged. The readings just outside the window count, interpolated to its edges.
    """
    rows = (f'SELECT ts, {column} AS v FROM {table} WHERE ts>=coalesce((SELECT max(ts) FROM {table} WHERE ts<?), ?) '
            f'AND ts<=coalesce((SELECT min(ts) FROM {table} WHERE ts>?), ?)')
    pairs = f'SELECT lag(ts) OVER w AS a, ts AS b, lag(v) OVER w AS x, v AS y FROM ({rows}) WINDOW w AS (ORDER BY ts)'
    clipped = (f'SELECT a, b, x, y, max(a, ?) AS lo, min(b, ?) AS hi FROM ({pairs}) '
               'WHERE b - a > 0 AND b - a <= ? AND x >= 0 AND y >= 0')
    kwh, covered = c.execute(
        'SELECT sum((2 * x + (y - x) * (lo - a + hi - a) / (b - a)) / 2 * (hi - lo)), sum(hi - lo) '
        f'FROM ({clipped}) WHERE hi > lo',
        # Placeholders in text order: the clip bounds, then the inner row query, then the gap.
        (start, end, start, start, end, end, max_gap)).fetchone()
    return (kwh or 0) / 3600000, covered or 0


def _energy(c, table, column, start, end, rate):
    kwh, covered = energy(c, table, column, start, end)
    return _energy_result(kwh, covered, start, end, rate)


def _energy_result(kwh, covered, start, end, rate) -> dict:
    kwh = kwh if covered else None
    return {'kwh': kwh, 'covered_seconds': covered, 'coverage_pct': min(100, 100 * covered / (end - start)),
            'cost': kwh * rate / 100 if kwh is not None and rate is not None else None}
# Card details shown when hovering a GPU's name.
GPU_INFO = ('pci_address', 'vendor', 'device', 'subsystem_vendor', 'subsystem_device', 'manufacturer', 'gpu', 'board',
            'driver', 'card', 'vbios_version')


def gpu_info(identity: dict) -> dict:
    return {k: identity[k] for k in GPU_INFO if identity.get(k)}


def estimate_summary(c, buckets: Buckets, start, end, rate, identities, trim, stats: dict, minutes: bool = False) -> dict:
    if minutes:
        stats['estimate_ac_w'] = minute_series(c, buckets, 'estimate', 'estimate_ac_w', 'estimate_ac_w', start, end, trim)
        result = minute_energy(c, 'estimate_ac_w', start, end, rate)
    else:
        stats['estimate_ac_w'] = add_series(c, buckets, 'estimate', 'estimate_ac_w',
                                            'SELECT ts, ac_w AS v FROM estimate WHERE ts>=? AND ts<=?', (start, end), trim)
        result = _energy(c, 'estimate', 'ac_w', start, end, rate)
    result['latest'] = latest_estimate(c, end, identities)
    result['all_time'] = all_time_energy(c, 'estimate_ac_w', rate)
    result['check'] = meter_check(c, start, end)
    return result


def meter_check(c, start, end) -> dict | None:
    """The energy counter of a network meter against its readings and the estimate, over the same seconds (meters/reader.py).
    `estimate_counter_kwh` is the counter over the time that also has an estimate. None without rows."""
    names = ('seconds', 'since', 'counter_kwh', 'measured_kwh', 'estimated_kwh', 'estimate_counter_kwh')
    row = c.execute('SELECT sum(seconds), min(ts), sum(counter_kwh), sum(measured_kwh), sum(estimated_kwh), '
                    'sum(CASE WHEN estimated_kwh IS NOT NULL THEN counter_kwh END) FROM meter_checks WHERE ts>=? AND ts<?',
                    (start, end)).fetchone()
    return dict(zip(names, row)) if row[0] else None


def all_time_energy(c, hw_key: str, rate) -> dict | None:
    """Energy and cost over all stored history, from hour rows. None without rows."""
    joules, since = c.execute('SELECT sum(energy), min(ts) FROM hw_1h WHERE key=?', (hw_key,)).fetchone()
    if since is None:
        return None
    kwh = (joules or 0) / 3600000
    return {'kwh': kwh, 'cost': kwh * rate / 100 if rate is not None else None, 'since': since}


def latest_estimate(c, end, identities):
    found = readings.estimates(c, 'WHERE e.ts<=? ORDER BY e.ts DESC LIMIT 1', (end,))
    if not found:
        return None
    by_address = {g['pci_address']: g for g in identities}
    record = found[0]
    for gpu in record['gpus']:
        identity = by_address.get(gpu['device'], {})
        gpu['name'] = identity.get('name', 'GPU')
        gpu['info'] = gpu_info(identity)
    return record


def sensor_groups(c, table: str, resolution: int, buckets: Buckets, end: float, filters, identities, stats: dict) -> list:
    """Charts of the GPU sensors (sensors.py), one group per card. Fills `stats` for their keys.

    The engine filters do not apply: a card's temperature is not a property of a request.
    """
    names = [k for k in tiers.fields(c, db.SENSOR_SUFFIX) if sensors.parse_column(k)]
    counts = c.execute(f'SELECT {", ".join(f"count({_q(k)})" for k in names) or "count(*)"} FROM {table}{db.SENSOR_SUFFIX} '
                       'WHERE ts>=? AND ts<=?', (buckets.start, end)).fetchone()
    cards: dict = {}
    for k, n in zip(names, counts):
        if n:
            metric, address = sensors.parse_column(k)
            cards.setdefault(address, []).append((gpusensors.METRICS.index(metric) if metric in gpusensors.METRICS
                                                  else len(gpusensors.METRICS), k))
    if not cards:
        return []
    keys = [k for members in cards.values() for _, k in members]
    plain = {**filters, 'concurrent': None, 'workload': ''}
    query = EngineQuery(c, table, resolution, buckets.start, end, None, plain, db.SENSOR_SUFFIX)
    query.source = 'sensors'
    stats.update(query.charts(buckets, keys))
    names_by_address = {g.get('pci_address'): g['name'] for g in identities if g.get('pci_address')}
    return [{'index': address,
             'label': f"{names_by_address.get(address, 'GPU')} · {address[5:10]}",
             'title': f"{names_by_address.get(address, 'GPU')} · {address[5:10]} · sensors",
             'keys': [k for _, k in sorted(members)]}
            for address, members in sorted(cards.items())]
