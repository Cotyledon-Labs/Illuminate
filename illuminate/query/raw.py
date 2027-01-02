"""The plain data routes and the CSV export: stored rows as they are, for scripts and other tools."""
from __future__ import annotations

import csv
import io
import time

from .. import db, readings, settings_log, state, tiers
from ..stats import summarize
from .params import BadRequest, number
from .scope import Model, epoch_model, load_epochs

PAGED_TABLES = {'requests': ('requests', 'at')}
# Every /api route. server.py answers the ones that are not stored data.
ROUTES = ('dashboard', 'servers', 'now', 'raw', 'requests', 'live', 'experts', 'kv', 'compare', 'schema',
          'events', 'estimate-history', 'settings', 'settings-log', 'config-diff', 'stream', 'live-stream')


def _window(q, default_hours=1.0):
    now = time.time()
    hours = number(q, 'hours', default_hours)
    end = number(q, 'end', now)
    start = number(q, 'start', end - hours * 3600)
    if start > end:
        raise BadRequest('start must not be after end')
    return start, end


def _paging(q):
    try:
        return max(1, min(50000, int(q.get('limit') or 5000))), max(0, int(q.get('offset') or 0))
    except ValueError:
        raise BadRequest('limit and offset must be integers') from None


def _page(rows, start, end, offset, limit, convert):
    return {'start': start, 'end': end, 'offset': offset,
            'next_offset': offset + limit if len(rows) > limit else None,
            'rows': [convert(r) for r in rows[:limit]]}


def answer(route: str, q: dict):
    """The reply of a data route, or None for a route that is not one."""
    start, end = _window(q)
    limit, offset = _paging(q)
    with db.connect() as c:
        if route == 'config-diff':
            after = number(q, 'after')
            if not q.get('path') or after is None:
                raise BadRequest('config-diff needs path and after')
            return settings_log.file_diff(c, q['path'], number(q, 'before'), after)
        if route == 'settings-log':
            return settings_log.history(c, start, end, limit, offset)
        if route == 'events':
            return load_epochs(c, db.setting('historical_labels'))[2]
        if route == 'raw':
            cursor = c.execute('SELECT * FROM engine_1s WHERE ts>=? AND ts<=? ORDER BY ts LIMIT ? OFFSET ?',
                               (start, end, limit + 1, offset))
            names = [d[0] for d in cursor.description]
            return _page(cursor.fetchall(), start, end, offset, limit,
                         lambda r: {'ts': r[0], 'data': {k: v for k, v in zip(names[1:], r[1:]) if v is not None}})
        if route in PAGED_TABLES:
            table, stamp = PAGED_TABLES[route]
            rows = c.execute(f'SELECT {stamp}, epoch, id, {", ".join(db.REQUEST_NUMBERS)} FROM {table} '
                             f'WHERE {stamp}>=? AND {stamp}<=? ORDER BY {stamp}, rowid LIMIT ? OFFSET ?',
                             (start, end, limit + 1, offset)).fetchall()
            return _page(rows, start, end, offset, limit,
                         lambda r: {'ts': r[0], 'epoch': str(r[1]), 'data': {'id': str(r[2]), 'at': r[0], **{
                             k: v for k, v in zip(db.REQUEST_NUMBERS, r[3:]) if v is not None}}})
        if route == 'estimate-history':
            rows = readings.estimates(c, 'WHERE e.ts>=? AND e.ts<=? ORDER BY e.ts LIMIT ? OFFSET ?',
                                      (start, end, limit + 1, offset))
            return _page(rows, start, end, offset, limit, lambda r: r)
        if route in ('live', 'experts', 'kv'):
            view = state.view(db.current_server())
            with view.lock:  # each model's poll thread changes it
                latest = dict(view.latest_by_model)
            if q.get('model'):
                ts, live = latest.get(_model(c, q).name, (None, {}))
            else:
                polled = [latest[name] for name in sorted(latest)]
                ts = max((t for t, _ in polled), default=None)
                live = state.combined([state_of for _, state_of in polled])
            if route == 'experts':
                live = live.get('experts', {})
            elif route == 'kv':
                live = {k: v for k, v in live.items() if k.startswith(
                    ('kv_', 'ckpt_', 'hit_cut', 'snapshot', 'checkpoint', 'prefix_', 'linear_'))}
            return {'ts': ts, 'data': live}
        if route == 'schema':
            return {'history_fields': tiers.fields(c, _model(c, q).m),
                    'history_rows': '/api/raw returns 1-second rows. Per field f: f (mean), f__max (peak), f__n '
                                    '(readings with f, when not all), f__on and f__non (mean and count of working '
                                    'readings, throughput fields only). Per row: n readings, n_active, n_idle.',
                    'request_fields': db.FIELDS,
                    'live_fields': state.LIVE, 'timestamps': 'Unix seconds in ts/start/end; original request at preserved',
                    'nulls': 'Preserved', 'pagination': 'limit, offset; fix start/end across pages',
                    'routes': list(ROUTES)}
        if route == 'compare':
            a, b, x, y = (number(q, k) for k in ('a_start', 'a_end', 'b_start', 'b_end'))
            if None in (a, b, x, y) or not (a < b and x < y):
                raise BadRequest('compare needs a_start < a_end and b_start < b_end')

            clause, args = _model(c, q).requests_clause()

            def period(lo, hi):
                rr = c.execute(f'SELECT ttft, tps, pf, out FROM requests WHERE at>=? AND at<? AND {clause}',
                               (lo, hi, *args)).fetchall()
                return {'start': lo, 'end': hi, 'requests': len(rr), 'requests_per_hour': len(rr) * 3600 / (hi - lo),
                        'output_tokens': sum(r[3] or 0 for r in rr),
                        **{k: summarize([r[i] for r in rr]) for i, k in enumerate(('ttft', 'tps', 'pf'))}}
            return {'a': period(a, b), 'b': period(x, y)}
    return None


def export_csv(q) -> bytes:
    start, end = (0, time.time()) if q.get('all') == 'true' else _window(q)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=db.FIELDS, extrasaction='ignore')
    writer.writeheader()
    with db.connect() as c:
        clause, args = _model(c, q).requests_clause()
        for row in c.execute(f'SELECT {", ".join(db.FIELDS)} FROM requests WHERE at>=? AND at<=? AND {clause} ORDER BY at',
                             (start, end, *args)):
            # Token counts are whole numbers; the columns are REAL.
            writer.writerow({k: int(v) if k in ('ctx', 'out', 'prompt', 'cached') and v is not None else v for k, v in zip(db.FIELDS, row)})
    return out.getvalue().encode()


def _model(c, q) -> Model:
    """The model a raw route reads: the `model` parameter, else the model that finished the newest request."""
    wanted = q.get('model')
    if not wanted:
        suffixes = tiers.model_suffixes(c)
        newest = c.execute('SELECT epoch FROM requests ORDER BY at DESC LIMIT 1').fetchone()
        name = epoch_model(newest[0], tiers.plain_model(c)) if newest else None
        wanted = name if name in suffixes else ''
    return Model(c, wanted)
