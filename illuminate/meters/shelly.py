"""Shelly plugs and relays of generation 2 and later (Plus, Pro, Gen3, Gen4).

`Switch.GetStatus` reports `apower` in watts and `aenergy.total` in watt-hours. With a password set, the device asks
for digest access with SHA-256, and the user is always `admin`.
Source: https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/Switch and .../General/Authentication
"""
from __future__ import annotations

from .http import HttpMeter


class ShellyMeter(HttpMeter):
    type = 'shelly'
    label = 'Shelly plug (Gen2 or later)'
    default_path = '/rpc/Switch.GetStatus?id=0'
    defaults = {'auth': 'none', 'user': 'admin', 'power_path': ['apower'], 'power_unit': 'W',
                'energy_path': ['aenergy', 'total'], 'energy_unit': 'Wh'}
