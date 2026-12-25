"""Activity proxies (0..1) for components that have no power sensor: RAM, NVMe, network, fans."""
from __future__ import annotations

import glob
import os
import re

from . import read_text

MAX_INTERVAL_S = 30
NETWORK_DRIVERS = ('ixgbe', 'i40e')


def memory_occupancy(text: str):
    """Fraction of RAM in use from /proc/meminfo text, or None."""
    try:
        values = {}
        for line in text.splitlines():
            if line.startswith(('MemTotal:', 'MemAvailable:')):
                key, rest = line.split(':', 1)
                values[key] = int(rest.split()[0])
        total, available = values['MemTotal'], values['MemAvailable']
    except (ValueError, KeyError, IndexError):
        return None
    if total <= 0 or not 0 <= available <= total:
        return None
    return 1 - available / total


def component_activity(previous: dict, now: float, sys_root: str = '/sys', meminfo: str = '/proc/meminfo'):
    """Returns (activity, counters). Pass `counters` back as `previous` on the next call."""
    activity: dict = {}
    current: dict = {}
    try:
        usage = memory_occupancy(read_text(meminfo))
        if usage is not None:
            activity['ram'] = usage
    except OSError:
        pass

    for path in glob.glob(os.path.join(sys_root, 'block/nvme*n*/stat')):
        try:
            busy_ms = int(read_text(path).split()[9])
        except (OSError, ValueError, IndexError):
            continue
        key = os.path.realpath(path)
        current[key] = (now, busy_ms)
        if key in previous:
            ts, old = previous[key]
            elapsed = now - ts
            if 0 < elapsed <= MAX_INTERVAL_S and busy_ms >= old:
                activity['nvme'] = max(activity.get('nvme', 0), min(1, (busy_ms - old) / (1000 * elapsed)))

    for path in glob.glob(os.path.join(sys_root, 'class/net/*')):
        try:
            if os.path.basename(os.path.realpath(path + '/device/driver')) not in NETWORK_DRIVERS:
                continue
            speed = int(read_text(path + '/speed'))
            rx = int(read_text(path + '/statistics/rx_bytes'))
            tx = int(read_text(path + '/statistics/tx_bytes'))
        except (OSError, ValueError):
            continue
        key = os.path.realpath(path)
        current[key] = (now, rx, tx)
        if key in previous and speed > 0:
            ts, old_rx, old_tx = previous[key]
            elapsed = now - ts
            if 0 < elapsed <= MAX_INTERVAL_S and rx >= old_rx and tx >= old_tx:
                bits = max(rx - old_rx, tx - old_tx) * 8
                activity['network'] = max(activity.get('network', 0), min(1, bits / (speed * 1000000 * elapsed)))

    duties = []
    for path in glob.glob(os.path.join(sys_root, 'class/hwmon/hwmon*/pwm[0-9]*')):
        if not re.search(r'/pwm\d+$', path):
            continue
        try:
            if read_text(os.path.join(os.path.dirname(path), 'name')) == 'amdgpu':
                continue
            duty = int(read_text(path))
        except (OSError, ValueError):
            continue
        if 0 <= duty <= 255:
            duties.append(duty / 255)
    if duties:
        activity['fans'] = sum(duties) / len(duties)
    return activity, current
