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

    def tick(self, settings: dict, clock=time.time) -> float:
        """Ask once, if a network meter is chosen. Returns the seconds until the next call."""
        config = settings['power_meter'] if settings['power_sensor'] == METER_ID else None
        if not config:
            with self.lock:
                self.meter, self.readings = None, []
            state.status['meter_error'] = None
            return INTERVAL_S
        if self.meter is None or self.meter.config != config:
            with self.lock:
                self.meter, self.readings = create(config), []
        try:
            reading = self.meter.read()
        except MeterError as e:
            state.status['meter_error'] = str(e)
            return REFUSED_RETRY_S if e.refused else RETRY_S
        with self.lock:
            self.readings = [*self.readings[-STALE_S:], (clock(), reading)]
        state.status['meter_error'] = None
        return INTERVAL_S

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

    All three cover the same seconds, so a gap, a counter reset or another meter starts a new comparison. A row holds
    about a minute. Only new time is compared: stored readings never change."""

    def __init__(self):
        self.last: dict | None = None
        self.row: list | None = None  # start, seconds, counter, measured, estimated (kWh; None once a tick had no estimate)

    def add(self, c, reading: dict | None, estimate: float | None) -> None:
        last, self.last = self.last, {**reading, 'estimate': estimate} if reading and reading['kwh'] is not None else None
        if not last or not self.last or not self._follows(last, self.last):
            self.flush(c)
            return
        seconds = self.last['ts'] - last['ts']
        if self.row and int(self.row[0] // 60) != int(last['ts'] // 60):
            self.flush(c)
        row = self.row = self.row or [last['ts'], 0, 0, 0, 0]
        row[1] += seconds
        row[2] += self.last['kwh'] - last['kwh']
        row[3] += self.last['watts'] * seconds / 3600000
        known = row[4] is not None and estimate is not None and last['estimate'] is not None
        row[4] = row[4] + (estimate + last['estimate']) / 2 * seconds / 3600000 if known else None

    @staticmethod
    def _follows(a: dict, b: dict) -> bool:
        return a['meter'] is b['meter'] and 0 < b['ts'] - a['ts'] <= GAP_S and b['kwh'] >= a['kwh']

    def flush(self, c) -> None:
        if self.row:
            c.execute('INSERT OR REPLACE INTO meter_checks VALUES (?,?,?,?,?)', self.row)
            self.row = None


READER = Reader()


def collect_forever(reader: Reader | None = None) -> None:
    reader = reader or READER
    while True:
        started = time.monotonic()
        try:
            wait = reader.tick(db.settings())
        except sqlite3.Error as e:
            log.warning('power meter: %s', e)
            wait = RETRY_S
        except Exception as e:  # a reply of an unknown shape must not stop the thread
            state.status['meter_error'] = f'{type(e).__name__}: {e}'
            log.exception('power meter failed')
            wait = RETRY_S
        time.sleep(max(.1, wait - (time.monotonic() - started)))
