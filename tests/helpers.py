"""Shared test fixtures: a fresh database per test and a fake /sys tree."""
import json
import math
import os
import tempfile
import unittest

from illuminate import db, readings, state, tiers


class Stop(Exception):
    """Raised from a patched time.sleep to end a collector loop after one pass."""


class DbTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        db.init(os.path.join(self._tmp.name, 'test.db'))
        state.status.clear()
        state.reset_views()

    def tearDown(self):
        self._tmp.cleanup()

    def sql(self, statement, *args):
        with db.connect() as c:
            return c.execute(statement, args).fetchall()

    def insert(self, table, *rows):
        with db.connect() as c:
            c.executemany(f'INSERT INTO {table} VALUES ({",".join("?" * len(rows[0]))})', rows)

    def add_estimates(self, *rows):
        """Power estimates as (ts, cpu_w, gpus, board_w, other_w, gpu_count, efficiency_pct, dc_w, ac_w[, components])."""
        with db.connect() as c:
            for row in rows:
                readings.write_estimate(c, row[0], row[1], row[2] or [], *row[3:9], row[9] if len(row) > 9 else None)

    def add_cpu_power(self, *rows):
        """CPU power readings as (ts, domain name, watts)."""
        with db.connect() as c:
            for ts, name, watts in rows:
                readings.write_powercap(c, ts, [{'name': name, 'watts': watts}])

    def add_requests(self, *rows):
        """Finished requests (epoch, id, at, JSON of their number fields), stored like the collector does."""
        with db.connect() as c:
            c.executemany(f'INSERT INTO requests(epoch, id, at, {", ".join(db.REQUEST_NUMBERS)}) '
                          f'VALUES (?,?,?{",?" * len(db.REQUEST_NUMBERS)})',
                          [(*row[:3], *(json.loads(row[3]).get(k) for k in db.REQUEST_NUMBERS)) for row in rows])

    def sample(self, ts, **values):
        """One engine reading, stored as its own 1-second row (and in the coarser tiers)."""
        with db.connect() as c:
            tiers.write(c, [(ts, values)], complete_before=math.floor(ts) + 1)


class FakeSys:
    """Builds a minimal sysfs tree under a temporary directory."""

    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name

    def cleanup(self):
        self._tmp.cleanup()

    def write(self, path, value):
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'w') as f:
            f.write(str(value))
        return full

    def link(self, path, target):
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        os.makedirs(os.path.join(self.root, target), exist_ok=True)
        os.symlink(os.path.join(self.root, target), full)
        return full

    def pci_device(self, address, driver, **ids):
        base = f'bus/pci/devices/{address}'
        self.link(base + '/driver', f'bus/pci/drivers/{driver}')
        for key, value in ids.items():
            self.write(f'{base}/{key}', value)
        return os.path.join(self.root, base)

    def hwmon(self, n, name, device=None, **files):
        base = f'class/hwmon/hwmon{n}'
        self.write(base + '/name', name)
        if device:
            self.link(base + '/device', device)
        for key, value in files.items():
            self.write(f'{base}/{key}', value)

    def rapl(self, part, name, energy, maximum=65532610987):
        base = f'class/powercap/{part}'
        self.write(base + '/name', name)
        self.write(base + '/energy_uj', energy)
        self.write(base + '/max_energy_range_uj', maximum)
        return os.path.join(self.root, base)
