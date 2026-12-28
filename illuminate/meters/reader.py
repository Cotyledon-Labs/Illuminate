"""The loop that asks the chosen network meter every second, and the check of its energy counter."""
from __future__ import annotations

import logging
import sqlite3
import threading
import time

from . import METER_ID, create
from .base import MeterError
from .. import db, state

log = logging.getLogger(__name__)

INTERVAL_S = 1
RETRY_S = 5
REFUSED_RETRY_S = 60  # a device can lock its login after many wrong passwords
STALE_S = 10  # a reading older than this is not the current power
GAP_S = 30  # as for the energy of the readings (query/power.py)


class Reader:
    """Asks the meter in one thread (`tick`) and hands the hardware loop what came since its last look (`take`)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.meter = None
        self.taken = 0.0  # when the hardware loop last looked
        self.readings: list = []  # (time, Reading)
        self.retry_at = 0.0  # after an error, no request before this time

    def tick(self, settings: dict, clock=time.time) -> None:
        """Ask once, if a network meter is chosen. After an error, wait before the next request, unless the settings change."""
        config = settings['power_meter'] if settings['power_sensor'] == METER_ID else None
        if not config:
            with self.lock:
                self.meter, self.readings = None, []
            state.status['meter_error'] = None
            return
        if self.meter is None or self.meter.config != config:
            with self.lock:
                self.meter, self.readings = create(config), []
            self.retry_at = 0.0
        if clock() < self.retry_at:
            return
        try:
            reading = self.meter.read()
        except MeterError as e:
            state.status['meter_error'] = str(e)
            self.retry_at = clock() + (REFUSED_RETRY_S if e.refused else RETRY_S)
            return
        with self.lock:
            self.readings = [*self.readings[-STALE_S:], (clock(), reading)]
        state.status['meter_error'] = None

    def take(self, now: float) -> dict | None:
        """The mean power since the last call, and the newest energy counter with its time. None without a recent reading.
        `meter` changes with the settings, so that two devices are never compared with each other."""
        with self.lock:
            fresh = [r for r in self.readings if max(self.taken, now - STALE_S) < r[0] <= now]
            self.taken = now
            if not fresh:
                return None
            return {'ts': fresh[-1][0], 'watts': sum(r.watts for _, r in fresh) / len(fresh), 'kwh': fresh[-1][1].kwh,
                    'meter': self.meter}


class EnergyCheck:
    """Compares the meter's energy counter with the energy of its power readings and of the modeled estimate.

    All three cover the same seconds, so nothing is added across a gap, a counter reset or a change of meter. The
    amounts add up in one row per minute. Only new time is compared: stored readings never change."""

    def __init__(self):
        self.last: dict | None = None

    def add(self, c, reading: dict | None, estimate: float | None) -> None:
        last, self.last = self.last, {**reading, 'estimate': estimate} if reading and reading['kwh'] is not None else None
        if not last or not self.last or not self._follows(last, self.last):
            return
        seconds = self.last['ts'] - last['ts']
        known = estimate is not None and last['estimate'] is not None
        # Adding NULL gives NULL: a minute that lacks an estimate at some time has none.
        c.execute('INSERT INTO meter_checks VALUES (?,?,?,?,?) ON CONFLICT(ts) DO UPDATE SET '
                  + ', '.join(f'{k}={k}+excluded.{k}' for k in ('seconds', 'counter_kwh', 'measured_kwh', 'estimated_kwh')),
                  (last['ts'] // 60 * 60, seconds, self.last['kwh'] - last['kwh'], self.last['watts'] * seconds / 3600000,
                   (estimate + last['estimate']) / 2 * seconds / 3600000 if known else None))

    @staticmethod
    def _follows(a: dict, b: dict) -> bool:
        return a['meter'] is b['meter'] and 0 < b['ts'] - a['ts'] <= GAP_S and b['kwh'] >= a['kwh']


READER = Reader()


def collect_forever(reader: Reader | None = None) -> None:
    reader = reader or READER
    while True:
        started = time.monotonic()
        try:
            reader.tick(db.settings())
        except sqlite3.Error as e:
            log.warning('power meter: %s', e)
        except Exception as e:  # a reply of an unknown shape must not stop the thread
            state.status['meter_error'] = f'{type(e).__name__}: {e}'
            log.exception('power meter failed')
        time.sleep(max(.1, INTERVAL_S - (time.monotonic() - started)))
