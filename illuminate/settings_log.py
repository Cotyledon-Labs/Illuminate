"""Settings log: one row in `settings_log` each time a setting that can change engine speed or power
changes, and the text of each version of the engine's configuration and template files.

Each reading is a flat {dotted key: value} map from one source. The log stores the first value of
each key, then only changes. A key that a source stops reporting is logged as NULL. Values are JSON.
"""
from __future__ import annotations

import difflib
import json
import logging
import math
import urllib.parse
import urllib.request

from . import db
from .hardware import gpus, tuning
from .host.configs import server_config
from .host.process import build_values, env_values, find_process
from .host.redact import digest

log = logging.getLogger(__name__)

INTERVAL_S = 30
DIFF_CONTEXT = 3  # unchanged lines shown around each change
MAX_DIFF_LINES = 20000  # difflib can take seconds on two large, very different files


def record(c, ts: float, source: str, values: dict) -> None:
    """Log the keys of `values` that changed since this source's last reading. An empty reading means
    the source could not be read, so it changes nothing."""
    if not values:
        return
    previous = {key: value for key, value, _ in c.execute(
        'SELECT key, value, MAX(ts) FROM settings_log WHERE source=? GROUP BY key', (source,))}
    encoded = {key: json.dumps(value, sort_keys=True) for key, value in values.items()}
    gone = {key: None for key, value in previous.items() if key not in encoded and value is not None}
    c.executemany('INSERT OR REPLACE INTO settings_log VALUES (?,?,?,?)',
                  [(ts, source, key, value) for key, value in {**encoded, **gone}.items()
                   if previous.get(key, ...) != value])


def record_values(ts: float, source: str, values: dict) -> None:
    with db.connect() as c:
        record(c, ts, source, values)


def record_file(c, ts: float, path: str, text: str) -> None:
    """Keep the text of `path` when it differs from the version kept last."""
    sha = digest(text)
    last = c.execute('SELECT sha256 FROM config_files WHERE path=? ORDER BY ts DESC LIMIT 1', (path,)).fetchone()
    if not last or last[0] != sha:
        c.execute('INSERT OR REPLACE INTO config_files VALUES (?,?,?,?)', (path, ts, sha, text))


def _row(r) -> dict:
    return {'ts': r[0], 'source': r[1], 'key': r[2], 'value': None if r[3] is None else json.loads(r[3])}


def current() -> dict:
    """The newest value of every key that is still reported."""
    with db.connect() as c:
        rows = c.execute('SELECT key, value, MAX(ts) FROM settings_log GROUP BY key').fetchall()
    return {key: json.loads(value) for key, value, _ in rows if value is not None}


def history(c, start: float, end: float, limit: int, offset: int, hidden: tuple | list = (),
            newest_first: bool = False) -> dict:
    """The values in effect at `start` (one row per key) and the changes from `start` to `end`, paged.
    Keys in `hidden` are left out of both. With `newest_first`, the changes are paged from the end."""
    skip = f' AND key NOT IN ({",".join("?" * len(hidden))})' if hidden else ''
    in_effect = c.execute(f'SELECT MAX(ts), source, key, value FROM settings_log WHERE ts<?{skip} GROUP BY key '
                          'ORDER BY key', (start, *hidden)).fetchall()
    order = 'DESC' if newest_first else 'ASC'
    rows = c.execute(f'SELECT ts, source, key, value FROM settings_log WHERE ts>=? AND ts<=?{skip} ORDER BY ts {order}, key '
                     'LIMIT ? OFFSET ?', (start, end, *hidden, limit + 1, offset)).fetchall()
    return {'start': start, 'end': end, 'offset': offset, 'next_offset': offset + limit if len(rows) > limit else None,
            'in_effect': [_row(r) for r in in_effect], 'rows': [_row(r) for r in rows[:limit]]}


# Changes that the user types have the source `user`. They can use only keys that Illuminate does not log itself,
# so that a typed value never stands in for a read one.
_OWN = 'SELECT 1 FROM settings_log WHERE key=? AND source{}\'user\' LIMIT 1'


def user_keys(c) -> list:
    """The keys that only the user logs: the suggestions for a new change."""
    return [key for key, in c.execute("SELECT key FROM settings_log GROUP BY key HAVING min(source='user')=1 ORDER BY key")]


def _refuse_read_key(c, key: str) -> None:
    if c.execute(_OWN.format('<>'), (key,)).fetchone():
        raise ValueError(f'Illuminate logs {key} itself. Use another key.')


def _free_time(c, key: str, ts: float) -> float:
    """A key has one row per time: a second change at the same time goes a millisecond later."""
    while c.execute('SELECT 1 FROM settings_log WHERE key=? AND ts=?', (key, ts)).fetchone():
        ts += .001
    return ts


def add_change(c, ts: float, key: str, value: str) -> None:
    """Log a change that the user typed."""
    _refuse_read_key(c, key)
    c.execute('INSERT INTO settings_log VALUES (?,?,?,?)', (_free_time(c, key, ts), 'user', key, json.dumps(value)))


def delete_change(c, row: tuple) -> None:
    """Delete the user's change at `row` (ts, key)."""
    if not c.execute("DELETE FROM settings_log WHERE ts=? AND key=? AND source='user'", row).rowcount:
        raise ValueError('That change is not there any more. Reload the page.')


def edit_change(c, row: tuple, ts: float, key: str, value: str) -> None:
    """Replace the user's change at `row` (ts, key). A key name that no change of the user has yet renames all
    their changes under the old name. The name of another of their keys moves only this change to it."""
    old = row[1]
    rename = False
    if key != old:
        _refuse_read_key(c, key)
        rename = not c.execute(_OWN.format('='), (key,)).fetchone()
    delete_change(c, row)  # first, so that the new time can be the old one
    if rename:
        c.execute("UPDATE settings_log SET key=? WHERE key=? AND source='user'", (key, old))
    c.execute('INSERT INTO settings_log VALUES (?,?,?,?)', (_free_time(c, key, ts), 'user', key, json.dumps(value)))


def rows_of(c, keys, start: float, end: float, limit: int) -> list:
    """The changes of `keys` from `start` to `end`, at most `limit` of the newest for each. A key without one
    gives its last change before `start`, so that each key has a row to unhide it from."""
    rows = []
    for key in keys:
        query = 'SELECT ts, source, key, value FROM settings_log WHERE key=? AND ts<=? {} ORDER BY ts DESC LIMIT ?'
        found = c.execute(query.format('AND ts>=?'), (key, end, start, limit)).fetchall()
        rows += found or c.execute(query.format(''), (key, end, 1)).fetchall()
    return [_row(r) for r in sorted(rows, key=lambda r: (r[0], r[2]))]


def _changes(c, key: str, start: float, end: float) -> list:
    """(ts, value) of `key`: the row in effect at `start`, then each change up to `end`."""
    return c.execute('SELECT ts, value FROM (SELECT ts, value FROM settings_log WHERE key=? AND ts<? '
                     'ORDER BY ts DESC LIMIT 1) UNION ALL SELECT ts, value FROM settings_log WHERE key=? '
                     'AND ts>=? AND ts<=? ORDER BY ts', (key, start, key, start, end)).fetchall()


def spans(c, key: str, value: str | None, start: float, end: float) -> list[tuple[float, float]]:
    """[from, to) spans in which `key` had `value` (stored JSON text; None: not reported), that reach into
    [start, end]. A span ends at the next change of the key; the last one has no end. Before the first row
    of the key, its value is unknown, so no span covers that time."""
    rows = _changes(c, key, start, end)
    if not rows:
        return []
    # The next change after `end` ends the last span.
    after = c.execute('SELECT min(ts) FROM settings_log WHERE key=? AND ts>?', (key, end)).fetchone()[0]
    ends = [ts for ts, _ in rows[1:]] + [math.inf if after is None else after]
    return [(ts, following) for (ts, v), following in zip(rows, ends) if v == value]


def values_in(c, key: str, start: float, end: float) -> list:
    """The values (JSON text or None) that `key` had in [start, end], in the order first seen."""
    return list(dict.fromkeys(v for _, v in _changes(c, key, start, end)))


def changed_keys(c, start: float, end: float) -> list:
    """The keys that had two or more values in [start, end], sorted."""
    keys = c.execute('SELECT DISTINCT key FROM settings_log WHERE ts>=? AND ts<=? ORDER BY key', (start, end)).fetchall()
    return [key for key, in keys if len(values_in(c, key, start, end)) > 1]


MAX_OPTIONS = 50  # values per key in the filter choices; a key that holds a changing number has many


def options(c) -> dict:
    """{key: sorted values} of the MAX_OPTIONS values of each key seen last, for the settings filter choices."""
    result: dict = {}
    for key, value, _ in c.execute('SELECT key, value, max(ts) AS t FROM settings_log WHERE value IS NOT NULL '
                                   'GROUP BY key, value ORDER BY key, t DESC'):
        values = result.setdefault(key, [])
        if len(values) < MAX_OPTIONS:
            values.append(value)
    return {key: sorted(values) for key, values in result.items()}


def file_versions(c) -> list[dict]:
    """Every kept version of every file, newest first, without the text."""
    return [{'path': p, 'ts': ts, 'sha256': sha}
            for p, ts, sha in c.execute('SELECT path, ts, sha256 FROM config_files ORDER BY ts DESC, path')]


def file_diff(c, path: str, before: float | None, after: float) -> dict:
    """Unified diff of two kept versions of `path`. With no `before`, the version before `after`."""
    def text_at(ts):
        row = c.execute('SELECT ts, text FROM config_files WHERE path=? AND ts=?', (path, ts)).fetchone()
        if row is None:
            raise ValueError(f'no version of {path} at {ts}')
        return row
    new_ts, new = text_at(after)
    if before is None:
        row = c.execute('SELECT ts, text FROM config_files WHERE path=? AND ts<? ORDER BY ts DESC LIMIT 1',
                        (path, after)).fetchone()
        old_ts, old = row if row else (None, '')
    else:
        old_ts, old = text_at(before)
    result = {'path': path, 'before': old_ts, 'after': new_ts, 'lines': []}
    a, b = old.splitlines(), new.splitlines()
    if len(a) + len(b) > MAX_DIFF_LINES:
        return {**result, 'note': f'Too large to compare: {len(a) + len(b)} lines.'}
    lines = list(difflib.unified_diff(a, b, lineterm='', n=DIFF_CONTEXT))
    return {**result, 'lines': lines[2:]}  # [2:] drops the ---/+++ header


def host_readers(errors: list) -> tuple:
    """The GPU and CPU settings: they belong to the host, so every server's log has them."""
    def gpu():
        values, problems = tuning.gpu_settings(ids=gpus.ids())
        errors.extend(problems)  # each GPU problem already names its card
        return values

    return ('gpu', gpu), ('cpu', tuning.cpu_settings)


def store(readers: tuple, errors: list, files: list, now: float) -> None:
    readings = {}
    for source, read in readers:
        try:
            readings[source] = read()
        except (OSError, ValueError, AttributeError, TypeError) as e:  # bad sysfs files or engine replies
            errors.append(f'{source}: {e}')
    with db.connect() as c:
        for source, values in readings.items():
            record(c, now, source, values)
        for path, text in files:
            record_file(c, now, path, text)


def collect_server(server, entry, now: float, proc_root: str = '/proc') -> list:
    """Log the settings of a server other than Radiance that the host can read: its command line, container,
    environment and configuration file, and the GPU and CPU settings. Run it inside `db.use` of the server.
    Returns the problems, as text."""
    errors, files = [], []
    process = None
    try:
        port = urllib.parse.urlparse(entry.url).port
        process = find_process(server.match_process, port, proc_root)
    except (OSError, ValueError) as e:
        errors.append(f'build: {e}')

    def config():
        values, kept, problems = server_config(
            proc_root, process, server.config_option, server.config_kind, entry.options.get('config_file'),
            server.companions)
        files.extend(kept)
        errors.extend(f'config: {p}' for p in problems)
        return values

    readers = (('build', lambda: build_values(proc_root, process)),
               ('env', lambda: env_values(proc_root, process, server.env_prefixes)),
               ('config', config), *host_readers(errors))
    store(readers, errors, files, now)
    return errors


