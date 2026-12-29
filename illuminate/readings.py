"""The hardware readings: the CPU power per RAPL domain, the power estimate with its GPUs and components,
and the BMC sensors. Each value has a column. These tables are in history.db with the other host tables.

`estimate` and `estimate_gpus` are kept without limit, `components` for COMPONENTS_KEPT_S.
"""
from __future__ import annotations

COMPONENTS_KEPT_S = 30 * 86400
PARTS = ('ram', 'nvme', 'network', 'fans')  # the modeled components, each with an activity proxy from 0 to 1

# `gpu_sources` and `powercap_domains` hold each name once, so that the 5-second rows hold a small number.
# `bmc` gets two columns per sensor, v<n> (value) and s<n> (status), where n is the sensor's row in `bmc_sensors`.
SCHEMA = f'''
CREATE TABLE IF NOT EXISTS powercap_domains(id INTEGER PRIMARY KEY, name TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS powercap(ts REAL, domain INTEGER, watts REAL, PRIMARY KEY(ts, domain)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS estimate(ts REAL PRIMARY KEY, cpu_w REAL, board_w REAL, other_w REAL,
    gpu_count INTEGER, efficiency_pct REAL, dc_w REAL, ac_w REAL);
CREATE TABLE IF NOT EXISTS gpu_sources(id INTEGER PRIMARY KEY, device TEXT, measurement TEXT, UNIQUE(device, measurement));
CREATE TABLE IF NOT EXISTS estimate_gpus(ts REAL, position INTEGER, source INTEGER, watts REAL,
    PRIMARY KEY(ts, position)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS components(ts REAL PRIMARY KEY, meter INTEGER, board REAL,
    {', '.join(f'{p} REAL' for p in PARTS)}, {', '.join(f'{p}_activity REAL' for p in PARTS)},
    adjustment_w REAL, issues TEXT);
-- One row per minute: a network meter's own energy counter against its readings; see meters/reader.py.
-- estimated_kwh is no longer written.
CREATE TABLE IF NOT EXISTS meter_checks(ts REAL PRIMARY KEY, seconds REAL, counter_kwh REAL, measured_kwh REAL,
    estimated_kwh REAL);
CREATE TABLE IF NOT EXISTS bmc_sensors(n INTEGER PRIMARY KEY, name TEXT UNIQUE, unit TEXT);
CREATE TABLE IF NOT EXISTS bmc(ts REAL PRIMARY KEY);
'''

_ESTIMATE = ('ts', 'cpu_w', 'board_w', 'other_w', 'gpu_count', 'efficiency_pct', 'dc_w', 'ac_w')
_COMPONENT = ('meter', 'board', *PARTS, *(f'{p}_activity' for p in PARTS), 'adjustment_w', 'issues')


def _insert(c, table: str, names, values) -> int:
    return c.execute(f'INSERT OR IGNORE INTO {table}({", ".join(names)}) VALUES ({",".join("?" * len(names))})',
                     values).rowcount


def _of(names: str) -> str:
    return f'domain IN (SELECT id FROM powercap_domains WHERE name {names})'


# Chart series -> the `powercap` rows that it sums. The CPU package is one domain per socket.
CPU_SERIES = {'cpu_package_w': _of("LIKE 'package-%'"), 'cpu_core_w': _of("='core'")}


def write_powercap(c, ts: float, domains) -> None:
    """The watts of each RAPL domain at one time. A second write at the same time is ignored."""
    for domain in domains:
        c.execute('INSERT OR IGNORE INTO powercap_domains(name) VALUES (?)', (domain['name'],))
        c.execute('INSERT OR IGNORE INTO powercap SELECT ?, id, ? FROM powercap_domains WHERE name=?',
                  (ts, domain['watts'], domain['name']))


def write_estimate(c, ts, cpu_w, gpus, board_w, other_w, gpu_count, efficiency_pct, dc_w, ac_w, components) -> None:
    """One 5-second estimate. A second write at the same time is ignored."""
    if not _insert(c, 'estimate', _ESTIMATE, (ts, cpu_w, board_w, other_w, gpu_count, efficiency_pct, dc_w, ac_w)):
        return
    for position, gpu in enumerate(gpus):
        key = (gpu['device'], gpu.get('measurement'))
        where = 'SELECT id FROM gpu_sources WHERE device=? AND measurement IS ?'
        found = c.execute(where, key).fetchone()
        if not found:
            c.execute('INSERT INTO gpu_sources(device, measurement) VALUES (?,?)', key)
            found = c.execute(where, key).fetchone()
        c.execute('INSERT INTO estimate_gpus VALUES (?,?,?,?)', (ts, position, found[0], gpu.get('watts')))
    if components is not None:
        activity = components.get('activity') or {}
        _insert(c, 'components', ('ts', *_COMPONENT), (
            ts, components.get('source') == 'meter', components.get('board'), *(components.get(p) for p in PARTS),
            *(activity.get(p) for p in PARTS), components.get('adjustment_w'),
            '\n'.join(components.get('issues') or []) or None))


def _components(values: dict):
    issues = values['issues'].split('\n') if values['issues'] else []
    if values['meter']:
        return {'source': 'meter', 'issues': issues}
    activity = {p: values[f'{p}_activity'] for p in PARTS if values[f'{p}_activity'] is not None}
    # A part without an activity reading used its fallback watts: that is what `missing` lists.
    return {'board': values['board'], 'missing': [p for p in PARTS if p not in activity],
            **{p: values[p] for p in PARTS}, 'activity': activity, 'adjustment_w': values['adjustment_w'],
            'issues': issues}


def estimates(c, tail: str, args=()) -> list:
    """The estimate records that `tail` selects (WHERE, ORDER BY and LIMIT on `estimate e`)."""
    columns = ', '.join([*(f'e.{n}' for n in _ESTIMATE), 'd.ts', *(f'd.{n}' for n in _COMPONENT)])
    result = []
    for row in c.execute(f'SELECT {columns} FROM estimate e LEFT JOIN components d ON e.ts = d.ts {tail}',
                         args).fetchall():
        head, found, rest = row[:len(_ESTIMATE)], row[len(_ESTIMATE)], row[len(_ESTIMATE) + 1:]
        record = dict(zip(_ESTIMATE, head))
        record['gpus'] = [{'device': device, 'watts': watts, 'measurement': measurement}
                          for device, watts, measurement in c.execute(
                              'SELECT s.device, g.watts, s.measurement FROM estimate_gpus g '
                              'JOIN gpu_sources s ON s.id = g.source WHERE g.ts=? ORDER BY g.position', (record['ts'],))]
        record['components'] = None if found is None else _components(dict(zip(_COMPONENT, rest)))
        result.append(record)
    return result


def prune(c, now: float) -> None:
    c.execute('DELETE FROM components WHERE ts<?', (now - COMPONENTS_KEPT_S,))


def write_bmc(c, ts: float, sensors: dict) -> None:
    known = {name: (n, unit) for n, name, unit in c.execute('SELECT n, name, unit FROM bmc_sensors')}
    names, values = ['ts'], [ts]
    for name, sensor in sensors.items():
        if name not in known:
            n = c.execute('INSERT INTO bmc_sensors(name, unit) VALUES (?,?)', (name, sensor['unit'])).lastrowid
            c.execute(f'ALTER TABLE bmc ADD COLUMN v{n} REAL')
            c.execute(f'ALTER TABLE bmc ADD COLUMN s{n} TEXT')
        else:
            n, unit = known[name]
            if unit != sensor['unit']:
                c.execute('UPDATE bmc_sensors SET unit=? WHERE n=?', (sensor['unit'], n))
        names += [f'v{n}', f's{n}']
        values += [sensor['value'], sensor['status']]
    _insert(c, 'bmc', names, values)


def latest_bmc(c, end: float) -> dict:
    cursor = c.execute('SELECT * FROM bmc WHERE ts<=? ORDER BY ts DESC LIMIT 1', (end,))
    row = cursor.fetchone()
    if not row:
        return {'ts': None, 'sensors': {}}
    values = dict(zip([d[0] for d in cursor.description], row))
    return {'ts': values['ts'], 'sensors': {
        name: {'value': values[f'v{n}'], 'unit': unit, 'status': values[f's{n}']}
        for n, name, unit in c.execute('SELECT n, name, unit FROM bmc_sensors ORDER BY n').fetchall()
        if values[f's{n}'] is not None}}
