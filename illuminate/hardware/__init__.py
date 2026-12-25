"""Readers for local hardware: GPUs, hwmon sensors, RAPL powercap, IPMI and component activity."""
from __future__ import annotations

import re

PCI_ADDRESS = re.compile(r'[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]')


def read_text(path: str) -> str:
    with open(path) as f:
        return f.read().strip()


def normalize_pci(address) -> str | None:
    """Lower-case domain:bus:device.function with a 4-digit domain, or None.

    Accepts the 8-digit domain form that NVIDIA tools report ("00000000:03:00.0").
    """
    if not isinstance(address, str):
        return None
    value = address.strip().lower()
    domain, sep, rest = value.partition(':')
    if sep and len(domain) == 8 and domain.startswith('0000'):
        value = domain[4:] + ':' + rest
    return value if PCI_ADDRESS.fullmatch(value) else None
