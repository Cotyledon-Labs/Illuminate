"""Board sensors from the BMC through `ipmitool sensor list`."""
from __future__ import annotations

import subprocess

from ..stats import is_number


def parse_sensors(output: str) -> dict:
    result = {}
    for line in output.splitlines():
        fields = [x.strip() for x in line.split('|')]
        if len(fields) < 4 or not fields[0]:
            continue
        try:
            value = float(fields[1])
        except ValueError:
            value = None
        result[fields[0]] = {'value': value if is_number(value) else None, 'unit': fields[2], 'status': fields[3]}
    return result


def read_sensors() -> dict:
    result = subprocess.run(['ipmitool', 'sensor', 'list'], capture_output=True, text=True, timeout=15, check=False)
    if result.returncode:
        raise ValueError((result.stderr or '').strip()[:300] or 'ipmitool exited with an error')
    sensors = parse_sensors(result.stdout)
    if not sensors:
        raise ValueError('ipmitool returned no sensors')
    return sensors
