"""CPU power from RAPL energy counters in /sys/class/powercap."""
from __future__ import annotations

import glob
import os
import re

from . import read_text
from ..stats import is_number

MAX_INTERVAL_S = 30


def read_powercap(sys_root: str = '/sys') -> tuple[list[dict], list[str]]:
    """Package and core energy counters. Returns (readings, errors)."""
    base = os.path.join(sys_root, 'class/powercap')
    rows, seen, errors = [], set(), []
    for path in sorted(set(glob.glob(base + '/intel-rapl:*') + glob.glob(base + '/amd-rapl:*'))):
        physical = os.path.realpath(path)
        if physical in seen:
            continue
        seen.add(physical)
        try:
            name = read_text(os.path.join(path, 'name'))
            if name != 'core' and not re.fullmatch(r'package-\d+', name):
                continue
            rows.append({'name': name, 'path': physical,
                         'energy_uj': int(read_text(os.path.join(path, 'energy_uj'))),
                         'max_uj': int(read_text(os.path.join(path, 'max_energy_range_uj')))})
        except (OSError, ValueError) as e:
            errors.append(str(e))
    return rows, errors


def energy_power_watts(previous, current, maximum, seconds):
    """Average watts between two counter reads, or None across a wrap or a long gap."""
    if not all(is_number(x) for x in (previous, current, maximum, seconds)):
        return None
    if maximum <= 0 or not 0 <= previous <= current < maximum or not 0 < seconds <= MAX_INTERVAL_S:
        return None
    return (current - previous) / 1000000 / seconds


class Tracker:
    """Turns successive counter reads into watts per domain."""

    def __init__(self):
        self.previous: dict = {}

    def update(self, readings, now) -> list[dict]:
        result = []
        for item in readings:
            before = self.previous.get(item['path'])
            watts = None
            if before and before['max_uj'] == item['max_uj']:
                watts = energy_power_watts(before['energy_uj'], item['energy_uj'], item['max_uj'], now - before['ts'])
            self.previous[item['path']] = {**item, 'ts': now}
            result.append({**item, 'watts': watts})
        return result


def cpu_package_watts(domains) -> float | None:
    """Sum of every CPU package (both sockets on a dual-socket board), or None if any is unknown."""
    packages = [d['watts'] for d in domains if d['name'].startswith('package-')]
    if not packages or any(w is None for w in packages):
        return None
    return sum(packages)
