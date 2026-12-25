"""GPU board power for AMD, Intel and NVIDIA cards, one reading per card.

AMD (amdgpu) reports watts through hwmon (see hwmon.gpu_power_readings). Intel discrete cards
(i915, xe) report an energy counter through hwmon, so watts come from the change between two
reads. NVIDIA's driver has no hwmon power sensor, so `nvidia-smi` reports it.
"""
from __future__ import annotations

import glob
import os
import subprocess

from . import normalize_pci, read_text
from . import gpus, hwmon
from ..stats import is_number

NVIDIA_QUERY = ['nvidia-smi', '--query-gpu=pci.bus_id,power.draw', '--format=csv,noheader,nounits']


def intel_energy(sys_root: str = '/sys') -> dict:
    """{PCI address: energy counter in µJ} for Intel GPUs. Integrated GPUs have no such counter."""
    counters = {}
    for root in sorted(glob.glob(os.path.join(sys_root, 'class/hwmon/hwmon*'))):
        try:
            if read_text(os.path.join(root, 'name')) not in gpus.INTEL_DRIVERS:
                continue
            address = normalize_pci(os.path.basename(os.path.realpath(os.path.join(root, 'device'))))
            if address:
                counters[address] = int(read_text(os.path.join(root, 'energy1_input')))
        except (OSError, ValueError):
            pass
    return counters


def parse_nvidia_smi(output: str) -> list[dict]:
    readings = []
    for line in output.splitlines():
        bus, _, watts = line.partition(',')
        address = normalize_pci(bus)
        try:
            value = float(watts)
        except ValueError:
            continue  # "[N/A]" when the card does not report power
        if address and is_number(value) and value >= 0:
            readings.append({'device': address, 'watts': value, 'measurement': 'nvidia-smi'})
    return readings


def nvidia_power(sys_root: str = '/sys') -> tuple[list, str | None]:
    """(readings, error). Runs nvidia-smi only when the NVIDIA driver is loaded."""
    if not os.path.isdir(os.path.join(sys_root, 'bus/pci/drivers/nvidia')):
        return [], None
    try:
        out = subprocess.run(NVIDIA_QUERY, capture_output=True, text=True, timeout=3, check=True).stdout
    except (OSError, subprocess.SubprocessError) as e:
        return [], f'NVIDIA GPU power unavailable: {e}'
    return parse_nvidia_smi(out), None


class GpuPower:
    """Reads every GPU's board power; keeps the previous Intel counters to turn them into watts."""

    def __init__(self, sys_root: str = '/sys'):
        self.sys_root = sys_root
        self.previous: dict = {}  # PCI address -> (time, µJ)

    def read(self, now: float, sensors: list) -> tuple[list, list]:
        """(readings sorted by PCI address, error messages)."""
        readings = hwmon.gpu_power_readings(sensors)
        for address, energy in intel_energy(self.sys_root).items():
            before = self.previous.get(address)
            self.previous[address] = (now, energy)
            # A counter that went backwards (wrapped or reset) gives no reading this time.
            if before and now > before[0] and energy >= before[1]:
                readings.append({'device': address, 'watts': (energy - before[1]) / 1e6 / (now - before[0]),
                                 'measurement': 'energy counter'})
        nvidia, error = nvidia_power(self.sys_root)
        readings += nvidia
        return sorted(readings, key=lambda r: r['device']), [error] if error else []
