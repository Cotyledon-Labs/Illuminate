"""SQLite storage: schema, connections and settings."""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
import sqlite3

from . import readings
from .stats import is_number

# `epoch` (the engine start) and request `id` are INT columns: SQLite keeps a value that reads as a number as a
# number and any other text ('0-12', '<start>@<model>', 'unknown') as text. Readers turn both back into text.
# INT, not INTEGER: an INTEGER PRIMARY KEY would refuse the text.
# What belongs to one server: its requests, run metadata, settings log and engine samples (MODEL_TABLES).
# Every server has its own file with these tables. The Radiance server's are in history.db with the host tables.
SERVER_SCHEMA = '''
CREATE TABLE IF NOT EXISTS requests(epoch INT, id INT, at REAL,
    ttft REAL, tps REAL, pf REAL, ctx REAL, out REAL, prompt REAL, cached REAL, model TEXT, PRIMARY KEY(epoch, id, at));
-- With epoch, the default model's request count (query.Model) reads only the index.
CREATE INDEX IF NOT EXISTS req_at_epoch ON requests(at, epoch);
CREATE TABLE IF NOT EXISTS markers(ts REAL PRIMARY KEY, note TEXT);
CREATE TABLE IF NOT EXISTS observations(epoch INT, id INT, ts REAL, start REAL, PRIMARY KEY(epoch, id, ts));
-- Seconds a running request waited in the queue (radiance collector wait_s); one row per request.
CREATE TABLE IF NOT EXISTS request_waits(epoch INT, id INT, ts REAL, wait_s REAL,
    PRIMARY KEY(epoch, id, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS config(epoch INT PRIMARY KEY, ts REAL, version TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS config_sources(epoch INT PRIMARY KEY, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS engine_meta(ts REAL PRIMARY KEY, epoch INT, version TEXT,
    steps_decode REAL, steps_mixed REAL, steps_prefill REAL, steps_held REAL);
CREATE INDEX IF NOT EXISTS engine_meta_epoch_version ON engine_meta(epoch, version, ts);
-- The table suffix of each model's engine_*, mix_* and hist_* tables; see tiers.model_suffix.
CREATE TABLE IF NOT EXISTS models(model TEXT PRIMARY KEY, suffix TEXT NOT NULL UNIQUE);
-- One row per change of a setting that can affect speed or power; see settings_log.py. value is JSON, NULL
-- when the source stopped reporting the key.
CREATE TABLE IF NOT EXISTS settings_log(ts REAL, source TEXT NOT NULL, key TEXT, value TEXT,
    PRIMARY KEY(key, ts)) WITHOUT ROWID;
-- Each kept version of the engine configuration and the files it names (settings_log.record_file).
CREATE TABLE IF NOT EXISTS config_files(path TEXT, ts REAL, sha256 TEXT, text TEXT, PRIMARY KEY(path, ts)) WITHOUT ROWID;
'''

# What belongs to the host, whatever the servers: settings and hardware power. Only history.db has these tables.
# A server's file attaches history.db, so a query that names one of them finds it there (see connect()).
HOST_SCHEMA = '''
CREATE TABLE IF NOT EXISTS power_readings(ts REAL PRIMARY KEY, sensor TEXT, watts REAL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
-- Hardware power series per minute, 10 minutes and hour; see tiers.HW_SERIES. Energy in joules.
CREATE TABLE IF NOT EXISTS hw_1m(key TEXT, ts INTEGER, n INTEGER, total REAL, low REAL, high REAL, energy REAL,
    covered REAL, PRIMARY KEY(key, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hw_10m(key TEXT, ts INTEGER, n INTEGER, total REAL, low REAL, high REAL, energy REAL,
    covered REAL, PRIMARY KEY(key, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hw_1h(key TEXT, ts INTEGER, n INTEGER, total REAL, low REAL, high REAL, energy REAL,
    covered REAL, PRIMARY KEY(key, ts)) WITHOUT ROWID;
''' + readings.SCHEMA

# Each model's engine sample tables, as (name, CREATE statement with {} for name + suffix). The first model's
# have no suffix and are made by init(); tiers.model_suffix makes another model's.
_ENGINE = 'CREATE TABLE IF NOT EXISTS {}(ts INTEGER PRIMARY KEY, n INTEGER, n_active INTEGER, n_idle INTEGER)'
_MIX = ('CREATE TABLE IF NOT EXISTS {}(ts INTEGER, running INTEGER, workload INTEGER, n INTEGER, decode REAL, '
        'decode_max REAL, prefill REAL, prefill_max REAL, PRIMARY KEY(ts, running, workload)) WITHOUT ROWID')
_HIST = 'CREATE TABLE IF NOT EXISTS {}(ts INTEGER, key TEXT, bins BLOB, PRIMARY KEY(key, ts)) WITHOUT ROWID'
MODEL_TABLES = (
    # Engine samples at five resolutions (tiers.TIERS); tiers.py adds one set of columns per engine field.
    *((f'engine_{w}', _ENGINE) for w in ('1s', '5s', '1m', '10m', '1h')),
    # Decode and prefill throughput per (row, exact running count, workload); see tiers.summarize_mix.
    *((f'mix_{w}', _MIX) for w in ('1s', '5s', '1m', '10m', '1h')),
    # Per-second throughput histograms per hour and day; see tiers.hist_refresh.
    ('hist_1h', _HIST), ('hist_1d', _HIST),
)

# GPU sensor rows (sensors.py) use the five engine tier tables with this suffix: the first five MODEL_TABLES.
# They have no mix or histogram tables.
SENSOR_SUFFIX = '_gpu'

# Radiance identifies the model in the epoch. The other collectors store it separately when known.
REQUEST_STATS = ('ttft', 'tps', 'pf', 'ctx', 'out')  # the ones the statistics table covers
REQUEST_NUMBERS = REQUEST_STATS + ('prompt', 'cached')

# Finished-request fields kept from the engine's history.
FIELDS = ('at', 'ctx', 'id', 'out', 'pf', 'prompt', 'tps', 'ttft', 'cached')
NO_EPOCH = ('unknown', 'None', '')

SETTING_DEFAULTS = {
    'power_sensor': '',
    # The network meter that `power_sensor` can choose (meters/). Holds its password, so settings.public() leaves that out.
    'power_meter': None,
    'cents_per_kwh': None,
    'historical_labels': {},
    'token_prices': {},
    'estimate_board_w': 20,
    'estimate_other_w': 12.5,
    'estimate_efficiency_pct': 90,
    'estimate_efficiency_mode': 'rm1000x_115v',
    # Empty means "scale each chart to its data". Keys: decode, prefillRate -> [min, max].
    'chart_limits': {},
    # Settings log keys that the Analysis tab's changes list leaves out (noise such as cpu.c2_disabled).
    'hidden_setting_keys': [],
    # How many of the newest requests the Requests tab's scatter and first-token histogram use (REQUEST_PLOT_CHOICES).
    'request_plot_max': 5000,
}

_path: str | None = None


class _ClosingConnection(sqlite3.Connection):
    """`with connect() as c:` commits or rolls back, then closes the connection."""

    def __exit__(self, kind, value, traceback):
        try:
            return super().__exit__(kind, value, traceback)
        finally:
            self.close()


def _upgrade_requests(c) -> None:
    # Older rows have no cache split or separate model name. Leave both unknown.
    columns = {r[1] for r in c.execute('PRAGMA table_info(requests)')}
    if 'cached' not in columns:
        c.execute('ALTER TABLE requests ADD COLUMN cached REAL')
    if 'model' not in columns:
        c.execute('ALTER TABLE requests ADD COLUMN model TEXT')


def init(path: str) -> None:
    global _path
    _path = path
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with connect() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript(SERVER_SCHEMA + HOST_SCHEMA)
        _upgrade_requests(c)
        for table, sql in MODEL_TABLES:
            c.execute(sql.format(table))
        for table, sql in MODEL_TABLES[:5]:
            c.execute(sql.format(table + SENSOR_SUFFIX))
        c.execute('INSERT OR IGNORE INTO settings VALUES (?,?)',
                  ('_fingerprint_key', json.dumps(os.urandom(32).hex())))


def init_server(path: str) -> None:
    """Create the tables of a server that keeps its own file. The host tables stay in history.db."""
    with sqlite3.connect(path, timeout=30) as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript(SERVER_SCHEMA)
        _upgrade_requests(c)
        for table, sql in MODEL_TABLES:
            c.execute(sql.format(table))
    c.close()


# The server that the current thread works for: (id, database path). Without one, history.db.
_scope: contextvars.ContextVar = contextvars.ContextVar('server_scope', default=None)


@contextlib.contextmanager
def use(server_id: str, path: str):
    """Inside the block, connect() opens this server's file and current_server() names it."""
    token = _scope.set((server_id, path))
    try:
        yield
    finally:
        _scope.reset(token)


def current_server() -> str:
    scope = _scope.get()
    return scope[0] if scope else ''


def current_path() -> str | None:
    scope = _scope.get()
    return scope[1] if scope else _path


def connect(factory=_ClosingConnection) -> sqlite3.Connection:
    """The database of the current server. A server with its own file attaches history.db as `host`, so the
    host tables (settings, hardware power) resolve there: a name that its own file lacks is found in `host`."""
    if _path is None:
        raise RuntimeError('db.init() has not been called')
    path = current_path()
    c = sqlite3.connect(path, timeout=30, factory=factory)
    if path != _path:
        c.execute('ATTACH DATABASE ? AS host', (_path,))
    return c


class Kept:
    """The connection of one collector thread, open from one write to the next: SQLite reads the whole schema on
    each new connection. `with kept.connect() as c:` commits, or rolls back and closes, so the next use starts clean."""

    def __init__(self):
        self._connection: sqlite3.Connection | None = None

    @contextlib.contextmanager
    def connect(self):
        if self._connection is None:
            self._connection = connect(sqlite3.Connection)
        try:
            with self._connection as c:
                yield c
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None


def request_numbers(row: dict) -> tuple:
    numbers = {k: row[k] if is_number(row.get(k)) else None for k in REQUEST_NUMBERS}
    cached, prompt = numbers['cached'], numbers['prompt']
    if cached is not None and (prompt is None or not 0 <= cached <= prompt):
        numbers['cached'] = None
    return tuple(numbers.values())


def insert_requests(c, rows, model: str | None = None) -> None:
    """Store finished requests, each (epoch, id, at, *REQUEST_NUMBERS). A repeat is ignored."""
    c.executemany(f'INSERT OR IGNORE INTO requests(epoch, id, at, {", ".join(REQUEST_NUMBERS)}, model) '
                  f'VALUES (?,?,?{",?" * len(REQUEST_NUMBERS)},?)', ((*row, model) for row in rows))


def fingerprint_key() -> bytes:
    with connect() as c:
        row = c.execute("SELECT value FROM settings WHERE key='_fingerprint_key'").fetchone()
    return bytes.fromhex(json.loads(row[0]))


def settings() -> dict:
    """All user settings, with defaults filled in."""
    with connect() as c:
        stored = dict(c.execute('SELECT key, value FROM settings'))
    result = {}
    for key, default in SETTING_DEFAULTS.items():
        result[key] = json.loads(stored[key]) if key in stored else default
    return result


def setting(key: str):
    return settings()[key]


def save_settings(values: dict) -> None:
    with connect() as c:
        if 'token_prices' in values:
            # Other tabs can price different models from older snapshots.
            c.execute('BEGIN IMMEDIATE')
            row = c.execute("SELECT value FROM settings WHERE key='token_prices'").fetchone()
            prices = json.loads(row[0]) if row else {}
            prices.update(values['token_prices'])
            values = dict(values, token_prices=prices)
        c.executemany('INSERT OR REPLACE INTO settings VALUES (?,?)',
                      [(k, json.dumps(v)) for k, v in values.items()])
