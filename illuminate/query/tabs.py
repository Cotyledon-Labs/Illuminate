"""The dashboard's data: what every tab shares, then one builder for each tab."""
from __future__ import annotations

import time
from dataclasses import dataclass

from .. import VERSION, db, readings, settings_log, state, tiers
from ..hardware import gpus, hwmon
from .compare import compare_setting
from .params import TABS, BadRequest, number, parse_filters, parse_request_paging, parse_window
from .power import aggregate_powercap, estimate_summary, latest_estimate, sensor_groups
from .requests import load_requests, scheduler_deltas, token_usage
from .samples import Buckets, EngineQuery, engine_keys
from .scope import EpochLookup, Model, intersect, load_epochs, period_window, setting_spans, version_periods

CHANGE_ROWS = 200  # settings changes listed on the Analysis tab


# --- entry points ------------------------------------------------------------------------

def live_view(tab: str) -> dict:
    view = state.view(db.current_server())
    latest = view.latest if tab == 'Memory' else {k: v for k, v in view.latest.items() if k != 'experts'}
    return {'version': VERSION, 'status': {**state.status, **view.status}, 'latest': latest}


@dataclass
class View:
    """One dashboard query: what every tab's builder can read."""
    c: object
    params: dict
    now: float
    start: float
    end: float
    filters: dict
    settings: dict
    trim: float
    resolution: int
    table: str
    buckets: Buckets
    identities: list
    model: Model
    lookup: EpochLookup
    chosen: list | None  # spans of the setting filters
    spans: list | None  # spans of all filters
    stats: dict


# A builder adds its tab's data to `result` and returns the chart keys it adds to the engine's.

def overview(v: View, result: dict) -> list:
    rate = v.settings['cents_per_kwh']
    result['estimate'] = estimate_summary(v.c, v.buckets, v.start, v.end, rate, v.identities, v.trim, v.stats,
                                          _per_minute(v))
    return ['estimate_ac_w']


def hardware(v: View, result: dict) -> list:
    aggregate_powercap(v.c, v.buckets, v.start, v.end, v.trim, v.stats, _per_minute(v))
    groups = sensor_groups(v.c, v.table, v.resolution, v.buckets, v.end, v.filters, v.identities, v.stats)
    result.update(bmc=readings.latest_bmc(v.c, v.end), gpus=v.identities, gpu_groups=groups)
    return ['cpu_package_w', 'cpu_core_w'] + [k for g in groups for k in g['keys']]


def requests(v: View, result: dict) -> list:
    result.update(load_requests(v.c, v.start, v.end, v.lookup, v.model, v.chosen, parse_request_paging(v.params),
                                v.settings['request_plot_max'], in_period='period' in v.params))
    return []


def analysis(v: View, result: dict) -> list:
    c = v.c
    result['scheduler'] = scheduler_deltas(c, v.start, v.end, v.lookup, v.model, v.chosen)
    hidden = v.settings['hidden_setting_keys']
    result['settings_changes'] = {**settings_log.history(c, v.start, v.end, CHANGE_ROWS, 0, hidden, newest_first=True),
                                  'hidden': hidden, 'user_keys': settings_log.user_keys(c),
                                  'hidden_rows': settings_log.rows_of(c, hidden, v.start, v.end, CHANGE_ROWS)}
    result['compare_keys'] = settings_log.changed_keys(c, v.start, v.end)
    if v.params.get('compare'):
        result['comparison'] = compare_setting(c, v.params['compare'], v.start, v.end, v.now, v.spans, v.filters,
                                               v.model, v.settings['power_sensor'])
    versions = settings_log.file_versions(c)
    result['config_files'] = versions
    if versions:
        result['config_diff'] = settings_log.file_diff(c, versions[0]['path'], None, versions[0]['ts'])
    return []


def settings(v: View, result: dict) -> list:
    result.update(settings=v.settings, sensors=hwmon.power_sensors())
    return []


BUILDERS = {'Overview': overview, 'Hardware': hardware, 'Requests': requests, 'Analysis': analysis,
            'Settings': settings}


def _per_minute(v: View) -> bool:
    """Minute buckets can read hardware power per minute instead of every 5 s reading."""
    return v.resolution >= 60


def history_start(c, now):
    """The same earliest timestamp for every tab on this server."""
    starts = [c.execute('SELECT min(at) FROM requests').fetchone()[0],
              c.execute('SELECT min(ts) FROM settings_log').fetchone()[0],
              c.execute('SELECT min(ts) FROM engine_meta').fetchone()[0]]
    suffixes = set(tiers.model_suffixes(c).values()) | {''}
    if state.servers.get(db.current_server(), {}).get('local', True):
        suffixes.add(db.SENSOR_SUFFIX)
        starts.append(c.execute('SELECT min(ts) FROM estimate').fetchone()[0])
        starts.append(c.execute('SELECT min(ts) FROM powercap').fetchone()[0])
    starts.extend(tiers.first_ts(c, m) for m in suffixes)
    return min((t for t in starts if t is not None and t < now), default=now - 3600)


def dashboard(params: dict, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    tab = params.get('tab') or 'Overview'
    if tab not in TABS:
        raise BadRequest('unknown tab')
    usage = tab in ('Overview', 'Tokens')
    period = number(params, 'period')
    all_time = period is None and params.get('all') == 'true'
    filters = parse_filters(params)
    saved = db.settings()
    labels = saved['historical_labels']
    trim = .05 if filters['mode'] == 'trimmed' else 0.0
    result = live_view(tab)
    identities = gpus.cached() if tab in ('Overview', 'Hardware') else []
    with db.connect() as c:
        result['version_periods'] = version_periods(c, labels)
        if period is not None:
            start, end = period_window(result['version_periods'], period, now)
        else:
            start, end = (history_start(c, now), now) if all_time else parse_window(params, now)
        resolution, table = tiers.pick(start, end, now, filters)
        buckets = Buckets(start, end, resolution)
        result.update(tab=tab, range={'start': start, 'end': end, 'bucket_s': buckets.width, 'resolution_s': resolution},
                      chart_limits=saved['chart_limits'], mode=filters['mode'])
        result['range'].update(all=all_time, custom=period is not None or 'start' in params or 'end' in params)
        model = Model(c, filters['model'], start, end)
        token_model = model if filters['model'] else None
        epochs, timeline, events = load_epochs(c, labels, token_model if tab == 'Tokens' else model)
        lookup = EpochLookup(timeline, epochs, labels, filters)
        chosen = setting_spans(c, filters['settings'], start, end)
        if usage:
            lookup_tokens = lookup
            if tab == 'Overview' and not token_model and model.others and filters['version']:
                lookup_tokens = EpochLookup([], load_epochs(c, labels)[0], labels, filters)
            result['tokens'] = token_usage(c, start, end, lookup_tokens, token_model, chosen, tab == 'Tokens')
            result['tokens']['model'] = filters['model']
            if tab == 'Tokens':
                result['token_prices'] = saved['token_prices']
        spans = lookup.selected_spans() if filters['version'] or filters['epoch'] else None
        if chosen is not None:
            spans = chosen if spans is None else intersect(spans, chosen)
        result.update(epochs=epochs, events=events,
                      versions=sorted({e['version'] for e in epochs} | {'unknown'}),
                      models={'available': model.available, 'selected': model.name,
                              'shared_pct': model.shared_pct(c, table, resolution, start, end)},
                      setting_options=settings_log.options(c))
        keys = engine_keys(c, tab, table, buckets.start, end, model.m)
        stats: dict = {}
        if keys:
            engine = EngineQuery(c, table, resolution, buckets.start, end, spans, filters, model.m)
            stats.update(engine.charts(buckets, keys))
            result['activity'] = engine.activity()
            if tab in ('Overview', 'Performance', 'Analysis'):
                result['concurrency'] = engine.concurrency()
            if tab == 'Analysis':
                result['by_version'] = engine.by_version(lookup)
        chart_keys = [k for k in keys if tab != 'Analysis']
        if tab in BUILDERS:
            view = View(c, params, now, start, end, filters, saved, trim, resolution, table, buckets, identities,
                        model, lookup, chosen, spans, stats)
            chart_keys += BUILDERS[tab](view, result)
    # 'running' is drawn as an overlay, not a chart of its own, except on Performance.
    result['charts'] = buckets.charts([k for k in chart_keys if k != 'running' or tab == 'Performance'], stats)
    if 'running' in keys:
        result['running'] = buckets.series('running')
    return result


def now_view(tab: str) -> dict:
    """Cheap live snapshot for the refresh after each stream event, between full dashboard loads."""
    result = live_view(tab)
    with db.connect() as c:
        result['estimate_latest'] = latest_estimate(c, time.time(), gpus.cached())
    return result
