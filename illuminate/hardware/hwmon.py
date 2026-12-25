"""hwmon power sensors (GPU board power and any user-selected whole-system sensor)."""
from __future__ import annotations

import glob
import json
import os
import re

from . import normalize_pci, read_text
from ..stats import is_number


def power_sensors(sys_root: str = '/sys') -> list[dict]:
    pattern = os.path.join(sys_root, 'class/hwmon/hwmon*/power*_')
    result = []
    for path in sorted(set(glob.glob(pattern + 'input') + glob.glob(pattern + 'average'))):
        try:
            root = os.path.dirname(path)
            stem = re.sub(r'_(input|average)$', '', os.path.basename(path))
            measurement = 'average' if path.endswith('_average') else 'input'
            driver = read_text(os.path.join(root, 'name'))
            label_path = os.path.join(root, stem + '_label')
            label = read_text(label_path) if os.path.exists(label_path) else stem
            device_link = os.path.join(root, 'device')
            # The id format matches v2.4.x so a saved sensor selection keeps working.
            device = (os.path.realpath(device_link) if os.path.exists(device_link)
                      else os.path.dirname(os.path.dirname(os.path.realpath(root))))
            identity = json.dumps([device, driver, stem, label] + (['average'] if measurement == 'average' else []),
                                  separators=(',', ':'))
            result.append({'id': identity, 'path': path, 'device': device, 'driver': driver, 'label': label,
                           'measurement': measurement, 'watts': int(read_text(path)) / 1000000})
        except (OSError, ValueError):
            pass
    return result


def gpu_power_readings(sensors) -> list[dict]:
    """One board-power reading per amdgpu device; `average` wins over `input`.

    `device` is the PCI address when the sensor's device path ends in one.
    """
    devices: dict = {}
    for sensor in sensors:
        watts, device = sensor.get('watts'), sensor.get('device')
        label = str(sensor.get('label', '')).lower()
        if sensor.get('driver') != 'amdgpu' or not device or label not in ('ppt', 'power1'):
            continue
        if not is_number(watts) or watts < 0:
            continue
        existing = devices.get(device)
        if existing is None or (sensor.get('measurement') == 'average' and existing['measurement'] != 'average'):
            devices[device] = {'device': device, 'watts': watts, 'measurement': sensor.get('measurement')}
    readings = []
    for path, reading in sorted(devices.items()):
        readings.append({**reading, 'device': normalize_pci(os.path.basename(path)) or path})
    return readings
