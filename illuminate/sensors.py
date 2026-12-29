"""GPU sensors once per second: one reading of every GPU, stored in the engine tier tables
with the suffix db.SENSOR_SUFFIX (see tiers.py for the tiers).

A column is `<metric>_<GPU ID>`, for example `power_b767692a3e2d8901`. The ID is the card's own
(hardware/gpus.py). A card without one has its PCI address there, with `:` and `.` turned into `_`:
`power_0000_2f_00_0`. Metrics are listed in hardware/gpusensors.py.
"""
from __future__ import annotations

import logging
import math
import re
import sqlite3
import time

from . import db, state, tiers
from .hardware import gpus, gpusensors

log = logging.getLogger(__name__)

HELD_MAX = 600  # seconds held for another try while the database cannot be written
PRUNE_EVERY_S = 600
COLUMN = re.compile(r'(?P<metric>[a-z]+)_(?:(?P<address>[0-9a-f]{4}_[0-9a-f]{2}_[0-9a-f]{2}_[0-7])|(?P<id>[0-9a-f]{16}|[0-9a-f]{32}))\Z')


def column(metric: str, gpu_id: str) -> str:
    return f'{metric}_{gpu_id.replace(":", "_").replace(".", "_")}'


def parse_column(name: str) -> tuple[str, str] | None:
    """(metric, GPU ID) of a sensor column, or None for any other name."""
    match = COLUMN.fullmatch(name)
    if not match:
        return None
    if match['id']:
        return match['metric'], match['id']
    bus = match['address'].split('_')
    return match['metric'], f'{bus[0]}:{bus[1]}:{bus[2]}.{bus[3]}'


def reading(cards: dict, ids: dict) -> dict:
    """One row of columns from gpusensors.read(). `ids` is gpus.ids()."""
    return {column(metric, ids.get(address, address)): value for address, values in cards.items() for metric, value in values.items()}


class Sampler:
    def __init__(self, sys_root: str = '/sys'):
        self.reader = gpusensors.Reader(sys_root)
        self.pruned = 0.0
        self.db = db.Kept()
        self.held = tiers.Held(self.db, db.SENSOR_SUFFIX)

    def sample(self, now: float) -> int:
        """Take the cards' readings as the second that holds `now`, and write the held seconds when it is time.
        Returns the number of columns read."""
        row = reading(self.reader.read(now), gpus.ids())
        state.status['sensors_error'] = self.reader.error
        if row:
            with self.held.lock:
                self.held.add([(now, row)])
                del self.held.readings[:-HELD_MAX]
        if self.held.due(now):
            self.held.write(math.floor(now) + 1, now)  # each second has one reading
        if now - self.pruned >= PRUNE_EVERY_S:
            with self.db.connect() as c:
                tiers.prune(c, now, db.SENSOR_SUFFIX)
            self.pruned = now
        return len(row)


def collect_forever(sampler: Sampler | None = None):
    """Read just after each whole second, so every second gets one reading."""
    sampler = sampler or Sampler()
    state.held[(None, 'sensors')] = sampler.held
    while True:
        now = time.time()
        try:
            sampler.sample(now)
        except (OSError, sqlite3.Error, ValueError) as e:
            state.status['sensors_error'] = str(e)
            log.warning('GPU sensor collector: %s', e)
        except Exception as e:  # unexpected sensor data must not stop the thread
            state.status['sensors_error'] = f'{type(e).__name__}: {e}'
            log.exception('GPU sensor collector failed')
        time.sleep(max(.05, math.floor(time.time()) + 1.02 - time.time()))
