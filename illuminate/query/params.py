"""Query parameters of the API, parsed and checked."""
from __future__ import annotations

import json
import math

from .. import db

TABS = ('Overview', 'Requests', 'Performance', 'Memory', 'Hardware', 'Analysis', 'Settings')
MODES = ('active', 'all', 'trimmed')
WORKLOADS = ('', 'decode', 'mixed', 'prefill')
MAX_RANGE_S = 31 * 86400
# The Requests tab pages through every request in the range, the server running the (costly) per-request context
# only for the rows of one page. The plots read compact numbers of the newest `request_plot_max` requests (a
# setting), of the current engine version unless a version or engine start is chosen.
REQUEST_SIZES = (10, 25, 50, 100)
# Columns the table sorts by. The context columns come from per-request queries, so they cannot sort.
# Seconds a request waited in the queue, seen while it ran (radiance collector record_waits); NULL when no poll saw it after its
# first token. `ttft` counts from the arrival, so ttft - wait is the time from admission to the first token.
WAIT_SQL = ('(SELECT min(wait_s) FROM request_waits w WHERE w.epoch = requests.epoch AND w.id = requests.id)')
REQUEST_SORTS = {**{k: k for k in ('at', 'id', *db.REQUEST_NUMBERS)}, 'wait': WAIT_SQL, 'ttft_run': f'(ttft - {WAIT_SQL})'}
MAX_SETTING_FILTERS = 8


class BadRequest(ValueError):
    pass


def number(params, key, default=None):
    raw = params.get(key)
    if raw in (None, ''):
        return default
    try:
        value = float(raw)
    except ValueError:
        raise BadRequest(f'{key} must be a number') from None
    if not math.isfinite(value):
        raise BadRequest(f'{key} must be finite')
    return value


def parse_window(params: dict, now: float) -> tuple[float, float]:
    hours = min(720, max(1 / 60, number(params, 'hours', 1)))
    end = number(params, 'end', now)
    start = number(params, 'start', end - hours * 3600)
    if not start < end or end - start > MAX_RANGE_S:
        raise BadRequest('start must be before end and the range at most 31 days')
    return start, end


def parse_request_paging(params: dict) -> dict:
    """The Requests tab's table: page (from 0), rows per page, sort column and direction, and an id substring."""
    size = number(params, 'rq_size', REQUEST_SIZES[0])
    page = number(params, 'rq_page', 0)
    sort = params.get('rq_sort') or 'at'
    if size not in REQUEST_SIZES or page < 0 or page != int(page) or sort not in REQUEST_SORTS \
            or (params.get('rq_dir') or 'desc') not in ('asc', 'desc'):
        raise BadRequest('invalid request table paging')
    return {'page': int(page), 'size': int(size), 'sort': sort, 'desc': (params.get('rq_dir') or 'desc') == 'desc',
            'id': (params.get('rq_id') or '')[:100]}


def parse_filters(params: dict) -> dict:
    mode = params.get('mode') or 'active'
    workload = params.get('workload') or ''
    if mode not in MODES or workload not in WORKLOADS:
        raise BadRequest('unknown mode or workload filter')
    concurrent = number(params, 'concurrent')
    return {'mode': mode, 'workload': workload, 'version': params.get('version') or '',
            'epoch': params.get('epoch') or '', 'concurrent': None if concurrent is None else int(concurrent),
            'model': params.get('model') or '', 'settings': _setting_filters(params.get('settings'))}


def _setting_filters(raw) -> dict:
    """{key: value as stored JSON text} from the `settings` parameter, a JSON object. All must hold."""
    if not raw:
        return {}
    try:
        chosen = json.loads(raw)
    except ValueError:
        raise BadRequest('settings must be a JSON object') from None
    if (not isinstance(chosen, dict) or len(chosen) > MAX_SETTING_FILTERS
            or not all(isinstance(v, str) for v in chosen.values())):
        raise BadRequest(f'settings must map at most {MAX_SETTING_FILTERS} keys to stored values')
    return chosen
